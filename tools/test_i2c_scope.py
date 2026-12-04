"""Execute the production PIO command stream in a native bus model.

Checks instruction order, calculated cycles and sampled bits; no physical
frequency, rise time, DMA arbitration or real target acceptance is implied.
"""

import ctypes
import errno
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class ScopeSequenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which('cc')
        if compiler is None:
            raise RuntimeError('Native C compiler required')
        cls.directory = tempfile.TemporaryDirectory(prefix='signals-pio-')
        root = Path(__file__).resolve().parent.parent
        library = Path(cls.directory.name) / 'sequence.so'
        subprocess.run([compiler, '-std=c11', '-Wall', '-Wextra', '-Werror',
                        '-shared', '-fPIC', str(root / 'firmware/src/i2c_scope_sequence.c'),
                        '-o', str(library)], check=True, capture_output=True)
        cls.lib = ctypes.CDLL(str(library))
        cls.lib.i2c_scope_build.argtypes = [ctypes.c_uint8, ctypes.c_uint32,
                                          ctypes.POINTER(ctypes.c_uint32)]
        cls.lib.i2c_scope_result.argtypes = [ctypes.c_uint8, ctypes.c_uint32]

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def build(self, address=0x50, hz=5000):
        words = (ctypes.c_uint32 * 65)()
        words[64] = 0xdeadbeef
        size = self.lib.i2c_scope_build(address, hz, words)
        self.assertEqual(words[64], 0xdeadbeef)
        self.assertEqual(size, 56)
        return list(words[:size])

    def execute(self, words, ack=False, stretch=0, stuck=False):
        directions, outputs, elapsed, sampled = 4, 0, 0, 0
        starts, stops, rises, falls, samples, markers = [], [], [], [], [], []
        pushed = None

        def pins():
            return [(outputs >> p) & 1 if directions & (1 << p) else 1 for p in range(3)]

        for word in words:
            instruction = word & 0xffff
            before = pins()
            effect = elapsed + 2  # PULL, OUT EXEC, injected instruction.
            if instruction & 0xffe0 == 0xe000:
                outputs = instruction & 31
                self.assertEqual(outputs & 3, 0, 'SDA/SCL must never drive high')
            elif instruction & 0xffe0 == 0xe080:
                directions = instruction & 31
                self.assertTrue(directions & 4)
            elif instruction == 0x2081:
                self.assertFalse(directions & 2)
                if stuck:
                    return None
                elapsed += stretch
            elif instruction == 0x4001:
                self.assertEqual(pins()[1], 1)
                value = 0 if ack and len(rises) == 9 else pins()[0]
                sampled = (sampled << 1) | value
                samples.append(value)
            elif instruction == 0xa0c3:
                sampled = 0
            elif instruction == 0x8020:
                pushed = sampled
            else:
                self.fail(f'Unexpected PIO instruction {instruction:04x}')
            after = pins()
            if not before[2] and after[2]:
                markers.append(effect)
            if before[0] and not after[0] and after[1]:
                starts.append(effect)
            if not before[0] and after[0] and after[1]:
                stops.append(effect)
            if starts and not stops and not before[1] and after[1]:
                rises.append(effect)
            if starts and before[1] and not after[1]:
                falls.append(effect)
            elapsed += (word >> 16) + 5
        self.assertEqual(pins(), [1, 1, 0])
        self.assertEqual(len(starts), 1)
        self.assertEqual(len(stops), 1)
        self.assertEqual(len(markers), 1)
        self.assertEqual(starts[0] - markers[0], 4000)
        self.assertEqual(len(rises), 10)  # 8 data, ACK, STOP clock release.
        self.assertEqual(len(samples), 9)
        return pushed, rises, falls

    def test_address_bit_order_ack_nack_and_boundaries(self):
        for hz in [2000, 5000, 12345, 20000]:
            for address in [0x08, 0x50, 0x77]:
                for ack in [False, True]:
                    with self.subTest(hz=hz, address=address, ack=ack):
                        result, rises, falls = self.execute(self.build(address, hz), ack)
                        self.assertEqual(result, (address << 2) | int(not ack))
                        self.assertEqual(self.lib.i2c_scope_result(address, result),
                                         0 if ack else -errno.ENXIO)
                        half = (4000000 + hz) // (2 * hz)
                        self.assertEqual([b-a for a,b in zip(rises, rises[1:])], [2*half]*9)
                        self.assertEqual([falls[i+1]-rises[i] for i in range(9)], [half]*9)

    def test_clock_wait_and_corrupt_sample(self):
        words = self.build()
        self.assertIsNone(self.execute(words, stuck=True))
        sampled, rises, _ = self.execute(words, stretch=100)
        self.assertEqual(sampled, 0x141)
        self.assertTrue(all(b-a > 800 for a,b in zip(rises, rises[1:])))
        self.assertEqual(self.lib.i2c_scope_result(0x50, sampled ^ 4), -errno.EAGAIN)

    def test_invalid_requests(self):
        words = (ctypes.c_uint32 * 64)()
        for address, hz in [(7,5000),(0x78,5000),(0x50,1999),(0x50,20001),(0x50,0)]:
            self.assertEqual(self.lib.i2c_scope_build(address,hz,words), -errno.EINVAL)


if __name__ == '__main__':
    unittest.main()
