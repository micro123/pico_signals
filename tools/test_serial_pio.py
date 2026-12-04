"""Run the production UART/SPI PIO words in a native instruction model.

Checks bit order, mode edges, framing and calculated cycles. Physical clocks,
DMA contention, GPIO delay and external receivers require separate checks.
"""

import ctypes
import errno
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class SerialPioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parent.parent
        cls.temp = tempfile.TemporaryDirectory(prefix='signals-serial-pio-')
        lib = Path(cls.temp.name) / 'program.so'
        subprocess.run([shutil.which('cc'), '-std=c11', '-Wall', '-Wextra', '-Werror',
                        '-shared', '-fPIC', str(root / 'firmware/src/serial_pio_program.c'),
                        '-o', str(lib)], check=True, capture_output=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.serial_pio_uart_word.argtypes = [ctypes.c_uint8, ctypes.c_uint,
                                                ctypes.c_char, ctypes.c_uint]
        cls.lib.serial_pio_uart_word.restype = ctypes.c_uint32
        cls.lib.serial_pio_uart_program.argtypes = [ctypes.c_uint, ctypes.c_char,
                                                    ctypes.c_uint, ctypes.c_uint,
                                                    ctypes.POINTER(ctypes.c_uint16)]

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_spi_all_modes_and_full_frame_edges(self):
        for mode in range(4):
            for data in [bytes([0]), bytes.fromhex('0055aaff'), bytes(range(256))]:
                with self.subTest(mode=mode, size=len(data)):
                    code = (ctypes.c_uint16 * 8)()
                    self.assertEqual(self.lib.serial_pio_spi_program(mode, 2, code), 8)
                    idle = mode >> 1
                    cpha = mode & 1
                    pc, x, cycle, cs, clk, mosi = 0, len(data)*8-1, 0, 1, idle, 0
                    osr, shifted, cursor = 0, 8, 0
                    bits, sample_times, rises, transitions = [], [], [], []
                    selected, deselected = None, None
                    while True:
                        self.assertLess(cycle, len(data)*80+100)
                        insn = code[pc]
                        side = (insn >> 12) & 1
                        if clk != side:
                            self.assertEqual(cs, 0, 'SCK must be idle outside CS')
                            transitions.append((cycle,clk,side))
                            rises.append(cycle)
                        clk = side
                        op = insn & 0xe0ff
                        next_pc = pc + 1
                        if op == 0x80a0:
                            osr = data[cursor] << 24
                            cursor += 1
                            shifted = 0
                        elif op == 0xe000:
                            cs = 0
                            selected = cycle
                        elif op == 0x6001:
                            if shifted == 8:
                                osr = data[cursor] << 24
                                cursor += 1
                                shifted = 0
                            mosi = osr >> 31
                            osr = (osr << 1) & 0xffffffff
                            shifted += 1
                        elif op == 0x4001:
                            self.assertEqual(cs, 0)
                            expected_edge = (idle ^ 1, idle) if cpha else (idle, idle ^ 1)
                            self.assertEqual(transitions[-1], (cycle, *expected_edge))
                            bits.append(mosi)
                            sample_times.append(cycle)
                        elif op == 0x0042:
                            if x != 0:
                                next_pc = 2
                            x = (x-1) & 0xffffffff
                        elif op == 0xa042:
                            pass
                        elif op == 0xe001:
                            self.assertEqual(clk, idle)
                            cs = 1
                            deselected = cycle
                        elif op == 0xc022:
                            break
                        else:
                            self.fail(f'Unsupported opcode {insn:04x}')
                        cycle += 1 + ((insn >> 8) & 15)
                        pc = next_pc
                    decoded = bytes(sum(bits[i+j] << (7-j) for j in range(8))
                                    for i in range(0,len(bits),8))
                    self.assertEqual(decoded, data)
                    self.assertEqual(len(transitions),len(data)*16)
                    self.assertEqual([b-a for a,b in zip(sample_times,sample_times[1:])],
                                     [5]*(len(bits)-1))
                    self.assertGreaterEqual(transitions[0][0]-selected,2)
                    self.assertGreaterEqual(deselected-transitions[-1][0],2)
                    self.assertEqual(cursor,len(data))
                    self.assertEqual(clk,idle)
                    self.assertEqual(cs,1)

    def test_uart_all_formats_packed_bits_and_full_stop_duration(self):
        for bits in [7,8]:
            for parity in ['N','E','O']:
                for stop in [1,2]:
                    code = (ctypes.c_uint16 * 8)()
                    total = 1+bits+(parity!='N')+stop
                    self.assertEqual(self.lib.serial_pio_uart_program(bits,parity.encode(),stop,1,code),6)
                    self.assertEqual(code[1],0xe020|total-1)
                    for byte in range(1<<bits):
                        word = self.lib.serial_pio_uart_word(byte,bits,parity.encode(),stop)
                        framed = [(word>>i)&1 for i in range(total)]
                        self.assertEqual(framed[0],0)
                        self.assertEqual(sum(framed[i+1]<<i for i in range(bits)),byte)
                        if parity!='N':
                            self.assertEqual(sum(framed[1:1+bits+1])%2, int(parity=='O'))
                        self.assertEqual(framed[-stop:],[1]*stop)
                    data = bytes([0,(1<<bits)-1,0x55])
                    pc,x,y,osr,cycle,cursor = 0,0,len(data)-1,0,0,0
                    events=[]
                    while True:
                        insn=code[pc]; next_pc=pc+1
                        op=insn&0xe0ff
                        if op==0x80a0:
                            osr=self.lib.serial_pio_uart_word(data[cursor],bits,parity.encode(),stop)
                            cursor+=1
                        elif insn&0xffe0==0xe020:
                            x=insn&31
                        elif op==0x6001:
                            events.append((cycle,osr&1));osr>>=1
                        elif op==0x0042:
                            if x:next_pc=2
                            x=(x-1)&0xffffffff
                        elif op==0x0080:
                            if y:next_pc=0
                            y=(y-1)&0xffffffff
                        elif op==0xc021:break
                        else:self.fail(f'Unexpected {insn:04x}')
                        cycle+=1+((insn>>8)&31);pc=next_pc
                    for i in range(3):
                        frame=events[i*total:(i+1)*total]
                        self.assertEqual([b[0]-a[0] for a,b in zip(frame,frame[1:])],[8]*(total-1))
                        self.assertEqual([v for _,v in frame][-stop:],[1]*stop)
                    self.assertGreaterEqual(cycle-events[-1][0],8)
                    self.assertEqual(cursor,3)

    def test_invalid_program_formats(self):
        code=(ctypes.c_uint16*8)()
        for mode,sm in [(4,0),(0,4)]:
            self.assertEqual(self.lib.serial_pio_spi_program(mode,sm,code),-errno.EINVAL)
        for bits,parity,stop,sm in [(6,b'N',1,0),(8,b'X',1,0),(8,b'N',0,0),(8,b'N',3,0),(8,b'N',1,4)]:
            self.assertEqual(self.lib.serial_pio_uart_program(bits,parity,stop,sm,code),-errno.EINVAL)


if __name__=='__main__':unittest.main()
