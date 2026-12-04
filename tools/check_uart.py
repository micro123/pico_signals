#!/usr/bin/env python3
"""Exercise GP0 UART commands on a connected Signals board (drives GP0).

Checks device responses and counters only; an external receiver or logic
analyser is required to verify bytes and timing at the pin.
"""

import argparse
import hashlib
from pathlib import Path
import re
import time

from update import Client, SMPError, UdpTransport, connect
from wifi_setup import command


def field(reply, name):
    match = re.search(r"(?:^|\s)" + re.escape(name) + r"=([^\s]+)", reply)
    if match is None:
        raise AssertionError(f"Missing {name}: {reply}")
    return match.group(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port")
    parser.add_argument("--host", help="Also exercise Wi-Fi image-write exclusion")
    parser.add_argument("--image", type=Path, help="Signed image for partial-upload gate check")
    args = parser.parse_args()
    if args.image and not args.host:
        parser.error("--image requires --host")
    client = connect(argparse.Namespace(port=args.port, host=None))
    udp = Client(UdpTransport(args.host)) if args.host else None

    def shell(text, contains=None):
        reply = command(client.transport.dev, text)
        print(reply, flush=True)
        if contains is not None:
            assert contains in reply, (text, reply)
        return reply

    try:
        shell("")
        shell("signals uart stop")
        shell("signals uart release", "output=idle")
        shell("signals uart send", "rejected")
        for invalid in ["0 8 N 1", "1000001 8 N 1", "115200 6 N 1",
                        "115200 8 X 1", "115200 8 N 3", "-1 8 N 1",
                        "115200x 8 N 1"]:
            shell("signals uart config " + invalid, "Expected:")
        for invalid in ["0", "gg", "00" * 257]:
            shell("signals uart data " + invalid, "Expected")
        shell("signals uart config 115200 8 N 1", "baud=115200")
        shell("signals uart data 0055aaff", "frame_bytes=4")
        before = shell("signals uart status")
        shell("signals uart send", "accepted=send")
        time.sleep(0.1)
        after = shell("signals uart status", "output=configured")
        assert int(field(after, "frames_sent")) == int(field(before, "frames_sent")) + 1
        assert int(field(after, "bytes_sent")) == int(field(before, "bytes_sent")) + 4
        shell("signals uart loop 100", "accepted=loop")
        shell("signals uart config 9600 8 N 1", "rejected")
        shell("signals uart data aa", "rejected")
        shell("signals uart send", "rejected")
        for group, identifier, payload in [(1, 1, {"off": 0}), (1, 5, {}),
                                            (1, 0, {"confirm": True}), (0, 5, {})]:
            try:
                client.request(group, identifier, payload, write=True)
            except SMPError as error:
                assert error.result.get("rc") == 10, error.result
            else:
                raise AssertionError("USB write/reset accepted while UART was running")
        print("USB upload, erase, confirm and reset rejected while sending", flush=True)
        if udp:
            for group, identifier, payload in [(1, 5, {}), (0, 5, {}), (1, 0, {"confirm": True})]:
                try:
                    udp.request(group, identifier, payload, write=True)
                except SMPError as error:
                    assert error.result.get("rc") == 10, error.result  # MGMT_ERR_EBUSY
                else:
                    raise AssertionError("Image write/reset accepted while UART was running")
            print("Wi-Fi erase, confirm and reset rejected while sending", flush=True)
        shell("signals uart stop", "output=configured")
        stopped = shell("signals uart status")
        time.sleep(0.15)
        assert field(shell("signals uart status"), "frames_sent") == field(stopped, "frames_sent")
        shell("signals uart loop -1", "Expected")
        shell("signals uart loop 60001", "Expected")
        # Exercise the maximum frame and slowest supported format, including
        # the stop path while bytes are still draining from the hardware FIFO.
        shell("signals uart config 1200 8 E 2", "baud=1200")
        shell("signals uart data " + "55" * 256, "frame_bytes=256")
        before = shell("signals uart status")
        shell("signals uart loop 60000", "accepted=loop")
        started = time.monotonic()
        after = shell("signals uart stop", "output=configured")
        assert time.monotonic() - started < 4
        assert int(field(after, "bytes_sent")) - int(field(before, "bytes_sent")) == 256
        shell("signals uart config 9600 7 O 2", "bits=7 parity=O stop=2")
        shell("signals uart data ff", "frame_bytes=1")
        shell("signals uart send", "rejected")
        shell("signals uart data 7f", "frame_bytes=1")
        shell("signals uart send", "accepted=send")
        time.sleep(0.1)
        shell("signals uart status", "output=configured")
        if args.image:
            data = args.image.read_bytes()
            udp.request(1, 1, {"off": 0, "data": data[:1024], "len": len(data),
                               "sha": hashlib.sha256(data).digest(), "image": 0}, write=True)
            shell("signals uart status", "output=updating")
            shell("signals uart send", "rejected")
            shell("signals uart config 115200 8 N 1", "rejected")
            shell("signals uart data aa", "rejected")
            print("Waiting for partial upload inactivity timeout", flush=True)
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline:
                time.sleep(1)
                if "output=configured" in shell("signals uart status"):
                    break
            else:
                raise AssertionError("Interrupted upload gate did not expire")
        shell("signals uart config 115200 8 N 1")
        shell("signals uart data 55aa")
        shell("signals uart loop 100", "accepted=loop")
        client.transport.close()
        time.sleep(0.3)
        client = connect(argparse.Namespace(port=args.port, host=None))
        shell("")
        shell("signals uart status", "output=configured")
        shell("signals uart release", "output=idle")
        print("PASS: command validation, send/loop/stop, slow-frame drain, disconnect stop, USB exclusion" +
              (", Wi-Fi exclusion and upload timeout" if args.image else ""), flush=True)
        print("Pin bytes, baud rate, idle level and high impedance require external measurement")
    finally:
        try:
            command(client.transport.dev, "signals uart stop")
            command(client.transport.dev, "signals uart release")
        finally:
            client.transport.close()
            if udp:
                udp.transport.close()


if __name__ == "__main__":
    main()
