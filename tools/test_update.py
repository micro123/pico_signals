import base64
import binascii
import struct
import unittest
from unittest.mock import Mock

import cbor2

import update


class FakeSerial:
    def __init__(self, lines):
        self.lines = iter(lines)
        self.written = b""

    def write(self, data):
        self.written += data

    def read_until(self, *_args, **_kwargs):
        return next(self.lines, b"")


class FakeTransport:
    def __init__(self, body, wrong_sequence=False):
        self.body = body
        self.wrong_sequence = wrong_sequence

    def exchange(self, packet):
        op, flags, _size, group, sequence, command = update.HEADER.unpack_from(packet)
        if self.wrong_sequence:
            sequence = (sequence + 1) % 256
        return update.HEADER.pack(op + 1, flags, len(self.body), group, sequence, command) + self.body


class UpdateTests(unittest.TestCase):
    def test_crc_known_vector(self):
        self.assertEqual(binascii.crc_hqx(b"123456789", 0), 0x31C3)

    def test_multiframe_serial_response_with_console_prompt(self):
        packet = update.HEADER.pack(9, 0, 512, 1, 7, 0) + bytes(range(256)) * 2
        frames = update.serial_frames(packet).splitlines(keepends=True)
        self.assertTrue(all(len(frame) <= 127 for frame in frames))
        transport = update.SerialTransport.__new__(update.SerialTransport)
        transport.port = "test"
        transport.dev = FakeSerial([b"signals> unrelated text\n"] + frames)
        self.assertEqual(transport.exchange(b"request"), packet)

    def test_serial_corruption_rejected(self):
        packet = update.HEADER.pack(9, 0, 0, 1, 0, 0)
        frame = update.serial_frames(packet)
        body = bytearray(base64.b64decode(frame[2:-1]))
        body[-1] ^= 1
        transport = update.SerialTransport.__new__(update.SerialTransport)
        transport.port = "test"
        transport.dev = FakeSerial([update.START + base64.b64encode(body) + b"\n"])
        with self.assertRaisesRegex(ValueError, "CRC"):
            transport.exchange(b"request")

    def test_usb_packet_boundary_does_not_terminate_serial_frame(self):
        packet = update.HEADER.pack(9, 0, 128, 1, 0, 0) + b"x" * 128
        fragments = []
        for frame in update.serial_frames(packet).splitlines(keepends=True):
            fragments.extend([frame[:64], frame[64:]])
        transport = update.SerialTransport.__new__(update.SerialTransport)
        transport.port = "test"
        transport.dev = FakeSerial(fragments)
        self.assertEqual(transport.exchange(b"request"), packet)

    def test_group_error_propagated(self):
        client = update.Client(FakeTransport(cbor2.dumps({"err": {"group": 1, "rc": 3}})))
        with self.assertRaisesRegex(RuntimeError, "SMP command failed"):
            client.images()

    def test_wrong_sequence_rejected(self):
        client = update.Client(FakeTransport(cbor2.dumps({"images": []}), wrong_sequence=True))
        with self.assertRaisesRegex(ValueError, "header"):
            client.images()

    def test_usb_chunk_size_negotiation_and_old_firmware(self):
        client = update.Client(None)
        client.request = Mock(return_value={"buf_size": 4096, "buf_count": 4})
        self.assertEqual(client.upload_chunk_size(), 2048)
        client.request.side_effect = update.SMPError({"rc": 8})
        self.assertEqual(client.upload_chunk_size(), 896)
        client.request.side_effect = update.SMPError({"rc": 2})
        with self.assertRaises(update.SMPError):
            client.upload_chunk_size()

    def test_invalid_device_buffer_size_rejected(self):
        client = update.Client(None)
        for size in [None, "4096", -1, 128]:
            client.request = Mock(return_value={"buf_size": size})
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "buffer size"):
                client.upload_chunk_size()

    def test_udp_chunks_fit_transport_mtu(self):
        client = update.Client(update.UdpTransport.__new__(update.UdpTransport))
        client.request = Mock(return_value={"buf_size": 4096})
        self.assertEqual(client.upload_chunk_size(), 1024)
        data = {"off": 0, "data": b"x" * 1024, "len": 524000,
                "sha": b"x" * 32, "image": 0}
        self.assertLessEqual(update.HEADER.size + len(cbor2.dumps(data)), 1280)

    def test_image_version_matches_zephyr_without_zero_build_suffix(self):
        header = struct.pack("<IIHHIIBBHII", 0x96F3B83D, 0, 32, 0, 4, 0, 0, 2, 1, 0, 0)
        _, version = update.image_identity(header + b"data" + b"tlv")
        self.assertEqual(version, "0.2.1")

    def test_unsigned_or_truncated_images_rejected(self):
        for data in [b"", b"\0" * 64]:
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                update.image_identity(data)


if __name__ == "__main__":
    unittest.main()
