#!/usr/bin/env python3
"""Upload and verify MCUboot images over USB CDC or Wi-Fi SMP/UDP."""

import argparse
import base64
import binascii
import hashlib
import json
from pathlib import Path
import socket
import struct
import time

import cbor2
import serial
from serial.tools import list_ports


HEADER = struct.Struct(">BBHHBB")
START = b"\x06\x09"
CONTINUE = b"\x04\x14"


class SMPError(RuntimeError):
    def __init__(self, result):
        self.result = result
        super().__init__("SMP command failed: " + repr(result))


def serial_frames(packet):
    crc = binascii.crc_hqx(packet, 0)
    body = struct.pack(">H", len(packet) + 2) + packet + struct.pack(">H", crc)
    return b"".join(
        (START if offset == 0 else CONTINUE) + base64.b64encode(body[offset:offset + 93]) + b"\n"
        for offset in range(0, len(body), 93)
    )


class SerialTransport:
    def __init__(self, port):
        self.port = port
        self.dev = serial.Serial(port, 115200, timeout=0.1, write_timeout=5, exclusive=True)
        try:
            self.dev.dtr = True
            time.sleep(0.3)
        except OSError:
            self.dev.close()
            raise

    def close(self):
        self.dev.close()

    def exchange(self, packet, timeout=8):
        self.dev.write(serial_frames(packet))
        deadline = time.monotonic() + timeout
        body = bytearray()
        pending_line = bytearray()
        expected = None
        while time.monotonic() < deadline:
            pending_line.extend(self.dev.read_until(b"\n", size=4096))
            if len(pending_line) > 4096:
                raise ValueError("Oversized serial response line")
            if not pending_line.endswith(b"\n"):
                continue
            line = bytes(pending_line).rstrip(b"\r\n")
            pending_line.clear()
            start = line.find(START)
            continuation = line.find(CONTINUE)
            if start >= 0:
                fragment = base64.b64decode(line[start + 2:], validate=True)
                if len(fragment) < 2:
                    raise ValueError("Truncated serial packet length")
                expected = int.from_bytes(fragment[:2], "big")
                if expected > 4096:
                    raise ValueError("Oversized serial response packet")
                body = bytearray(fragment[2:])
            elif continuation >= 0 and expected is not None:
                body.extend(base64.b64decode(line[continuation + 2:], validate=True))
            else:
                continue
            if expected is not None and len(body) >= expected:
                if len(body) != expected or expected < 10:
                    raise ValueError("Invalid serial response length")
                if binascii.crc_hqx(body, 0) != 0:
                    raise ValueError("Invalid serial response CRC")
                return bytes(body[:-2])
        raise TimeoutError("No SMP response from " + self.port)


class UdpTransport:
    def __init__(self, host):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect((host, 1337))

    def close(self):
        self.sock.close()

    def exchange(self, packet, timeout=8):
        self.sock.settimeout(timeout)
        self.sock.send(packet)
        return self.sock.recv(4096)


class Client:
    def __init__(self, transport):
        self.transport = transport
        self.sequence = 0

    def request(self, group, command, payload=None, write=False):
        data = cbor2.dumps({} if payload is None else payload)
        operation = 2 if write else 0
        sequence = self.sequence
        self.sequence = (sequence + 1) % 256
        packet = HEADER.pack(operation | 8, 0, len(data), group, sequence, command) + data
        reply = self.transport.exchange(packet)
        if len(reply) < HEADER.size:
            raise ValueError("Truncated SMP header")
        op, flags, length, response_group, response_seq, response_id = HEADER.unpack_from(reply)
        if (op & 7, response_group, response_seq, response_id) != (
            operation + 1, group, sequence, command
        ) or length != len(reply) - HEADER.size or flags != 0:
            raise ValueError("Unexpected SMP response header")
        result = cbor2.loads(reply[HEADER.size:])
        if result.get("rc", 0) != 0 or result.get("err", {}).get("rc", 0) != 0:
            raise SMPError(result)
        return result

    def images(self):
        return self.request(1, 0).get("images", [])

    def upload_chunk_size(self):
        try:
            parameters = self.request(0, 6)
            buffer_size = parameters["buf_size"]
        except SMPError as error:
            if error.result.get("rc") != 8:  # MGMT_ERR_ENOTSUP on firmware <= 0.2.2
                raise
            buffer_size = 1024
        if not isinstance(buffer_size, int) or buffer_size < 256:
            raise ValueError("Invalid MCUmgr buffer size: " + repr(buffer_size))
        limit = 1024 if isinstance(self.transport, UdpTransport) else 2048
        return min(limit, buffer_size - 128)

    def upload(self, data, chunk_size=None):
        maximum = self.upload_chunk_size()
        if chunk_size is None:
            chunk_size = maximum
        if not 1 <= chunk_size <= maximum:
            raise ValueError(f"Chunk size must be between 1 and {maximum}")
        offset = 0
        next_report = 0
        digest = hashlib.sha256(data).digest()
        started = time.monotonic()
        requests = 0
        retries = 0
        print(f"Upload chunk size: {chunk_size} bytes", flush=True)
        while offset < len(data):
            request = {"off": offset, "data": data[offset:offset + chunk_size]}
            if offset == 0:
                request.update({"len": len(data), "sha": digest, "image": 0})
            for attempt in range(3):
                try:
                    requests += 1
                    result = self.request(1, 1, request, write=True)
                    break
                except (TimeoutError, socket.timeout):
                    if attempt == 2:
                        raise
                    retries += 1
            new_offset = result.get("off")
            if not isinstance(new_offset, int) or not offset < new_offset <= len(data):
                raise ValueError("Upload did not advance: " + repr(result))
            offset = new_offset
            if offset >= next_report or offset == len(data):
                print(f"Uploaded {offset}/{len(data)} bytes ({offset * 100 // len(data)}%)", flush=True)
                next_report = offset + 32768
        elapsed = time.monotonic() - started
        print(f"Upload completed in {elapsed:.2f} s; {len(data) / 1024 / elapsed:.1f} KiB/s; "
              f"{requests} requests, {retries} retries", flush=True)


def image_identity(data):
    if len(data) < 32:
        raise ValueError("Image is too small")
    magic, _, header_size, protected_size, size, _, major, minor, patch, build, _ = struct.unpack_from(
        "<IIHHIIBBHII", data
    )
    end = header_size + size + protected_size
    if magic != 0x96F3B83D or header_size < 32 or end >= len(data):
        raise ValueError("Expected a signed MCUboot .bin image")
    version = f"{major}.{minor}.{patch}" + (f".{build}" if build != 0 else "")
    return hashlib.sha256(data[:end]).digest(), version


def connect(args):
    if args.host:
        return Client(UdpTransport(args.host))
    port = args.port
    if port is None:
        ports = [p.device for p in list_ports.comports() if p.product == "Signals development"]
        if len(ports) != 1:
            raise RuntimeError("Specify --port; expected exactly one Signals device, found " + str(ports))
        port = ports[0]
    return Client(SerialTransport(port))


def json_value(value):
    if isinstance(value, bytes):
        return value.hex()
    raise TypeError(type(value).__name__)


def wait_for_image(args, digest):
    deadline = time.monotonic() + 90
    last_error = None
    while time.monotonic() < deadline:
        client = None
        try:
            client = connect(args)
            images = client.images()
            if any(image.get("active") and image.get("hash") == digest for image in images):
                return client, images
        except (OSError, serial.SerialException, TimeoutError, RuntimeError, ValueError) as error:
            last_error = error
        if client is not None:
            client.transport.close()
        time.sleep(0.5)
    raise TimeoutError(f"Expected image did not boot: {last_error}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--port", help="USB CDC port; auto-detected when omitted")
    target.add_argument("--host", help="Wi-Fi IPv4 address, UDP port 1337")
    parser.add_argument("--test-only", action="store_true", help="Do not confirm a test update")
    parser.add_argument("--chunk-size", type=int, help="Override the negotiated upload data chunk size")
    parser.add_argument("command", choices=["list", "confirm", "reset", "upload", "update"])
    parser.add_argument("image", type=Path, nargs="?")
    args = parser.parse_args()
    if args.command in {"upload", "update"} and args.image is None:
        parser.error("An image path is required")
    data = args.image.read_bytes() if args.image is not None else None
    identity = image_identity(data) if data is not None else None
    client = connect(args)
    try:
        if args.command == "list":
            print(json.dumps(client.images(), default=json_value, indent=2))
        elif args.command == "confirm":
            print(json.dumps(client.request(1, 0, {"confirm": True}, write=True),
                             default=json_value, indent=2))
        elif args.command == "reset":
            print(client.request(0, 5, write=True))
        else:
            digest, version = identity
            if args.command == "update":
                active = next((image for image in client.images() if image.get("active")), None)
                if active is None or not active.get("confirmed"):
                    raise RuntimeError("Confirm the current working image before starting an update")
                if active.get("hash") == digest:
                    print(f"Image {version} is already active and confirmed; no update needed")
                    return
            print(f"Uploading signed image {version}; image hash {digest.hex()}", flush=True)
            client.upload(data, args.chunk_size)
            images = client.images()
            secondary = next((image for image in images if image.get("slot") == 1), None)
            if secondary is None or secondary.get("hash") != digest:
                raise RuntimeError("Uploaded slot hash does not match the local image")
            print("Secondary slot hash verified", flush=True)
            if args.command == "update":
                restart_started = time.monotonic()
                client.request(1, 0, {"hash": digest, "confirm": False}, write=True)
                print("Requesting reboot; waiting for MCUboot image swap and device reconnect", flush=True)
                client.request(0, 5, write=True)
                client.transport.close()
                client, images = wait_for_image(args, digest)
                active = next(image for image in images if image.get("active"))
                if active.get("version") != version:
                    raise RuntimeError("Booted version does not match the signed image")
                print(f"Booted expected image {version}", flush=True)
                print(f"Reboot and reconnect: {time.monotonic() - restart_started:.2f} s", flush=True)
                if not args.test_only:
                    client.request(1, 0, {"hash": digest, "confirm": True}, write=True)
                    active = next(image for image in client.images() if image.get("active"))
                    if not active.get("confirmed") or active.get("hash") != digest:
                        raise RuntimeError("Image confirmation did not persist")
                    print("New image confirmed", flush=True)
                else:
                    print("Test image left unconfirmed; next reboot should revert", flush=True)
    finally:
        client.transport.close()


if __name__ == "__main__":
    main()
