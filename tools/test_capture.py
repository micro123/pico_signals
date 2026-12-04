"""Exercise actual C codec plus host capture integrity and file boundaries."""
import ctypes
import json
from pathlib import Path
import random
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import Mock
import zlib
from capture import Record, fetch, start_command, fields, RATES

ROOT=Path(__file__).resolve().parents[1]

class CaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory(prefix='signals-codec-')
        library=Path(cls.temp.name)/'codec.so'
        subprocess.run(['cc','-shared','-fPIC','-Wall','-Wextra','-Werror',str(ROOT/'firmware/src/capture_codec.c'),'-o',str(library)],check=True)
        cls.lib=ctypes.CDLL(str(library))
        cls.lib.capture_pack.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p,ctypes.POINTER(ctypes.c_bool)]
        cls.lib.capture_pack.restype=ctypes.c_size_t
    @classmethod
    def tearDownClass(cls): cls.temp.cleanup()
    def record(self, raw):
        source=ctypes.create_string_buffer(raw)
        dest=ctypes.create_string_buffer(len(raw))
        encoded=ctypes.c_bool()
        length=self.lib.capture_pack(source,len(raw),dest,ctypes.byref(encoded))
        return Record({'capture':'done','capture_id':'1','capture_samples':str(len(raw)),
            'capture_clock':'150000000','capture_div256':'12800','capture_cycles':'3',
            'capture_bytes':str(length),'capture_codec':'rle8' if encoded.value else 'raw8',
            'capture_crc':str(zlib.crc32(raw))},dest.raw[:length])
    def test_codec_all_patterns(self):
        rng=random.Random(18)
        patterns=[bytes(4),bytes(65536),bytes([255])*65536,bytes(range(256))*256,
                  bytes(rng.randrange(256) for _ in range(65536)),b'\x00'*32+b'\xff'*32,
                  b'\x55'*65535+b'\xaa',bytes([0,0,0,1])*16384]
        for raw in patterns:
            with self.subTest(size=len(raw),pattern=raw[:8]):
                record=self.record(raw)
                self.assertLessEqual(len(record.data),len(raw))
                self.assertEqual(record.unpack(),raw)
                for sample in (0,len(raw)//2,len(raw)-1): self.assertEqual(record.value(sample),raw[sample])
    def test_compression_and_fallback(self):
        record=self.record(bytes(65536))
        self.assertEqual(record.codec,'rle8'); self.assertEqual(len(record.data),6)
        self.assertEqual(self.record(bytes(range(256))*256).codec,'raw8')
    def test_file_roundtrip(self):
        record=self.record(bytes(65536))
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'test.sigcap'; record.save(path)
            result=Record.load(path)
            self.assertEqual(result.data,record.data)
            self.assertEqual(result.period,1e-6)
            self.assertEqual(result.unpack(),record.unpack())
    def test_corrupt_data(self):
        good=self.record(bytes(65536))
        for data in [b'\0\0\0',good.data[:-1],good.data[:-3],b'\0\xff\xff'*2]:
            with self.subTest(data=data):
                with self.assertRaises(ValueError): Record(good.metadata,data)
        meta=dict(good.metadata); meta['capture_crc']='1'
        with self.assertRaises(ValueError): Record(meta,good.data)
    def test_all_rate_presets(self):
        for rate in RATES: self.assertIn(str(rate),start_command(rate,4))
    def test_numeric_field_names(self):
        self.assertEqual(fields('capture_div256=12800 wifi_ipv4=nonesignals> '),{'capture_div256':'12800','wifi_ipv4':'none'})
    def test_invalid_parameters(self):
        start_command(1000,4); start_command(10000000,65536,'falling',7,60000,'up')
        for rate,samples in [(0,4),(1234567,4),(10000001,4),(True,4),(1000,3),(1000,65540),(1000,5)]:
            with self.assertRaises(ValueError): start_command(rate,samples)
        with self.assertRaises(ValueError): start_command(1000,4,'rising',8)
        with self.assertRaises(ValueError): start_command(1000,4,pull='bad')
    def test_fetch_checks_identity_and_crc(self):
        record=self.record(bytes(65536)); client=Mock()
        client.request.return_value={'id':1,'off':0,'data':record.data}
        self.assertEqual(fetch(client,record.metadata).unpack(),record.unpack())
        client.request.return_value={'id':2,'off':0,'data':record.data}
        with self.assertRaises(ValueError): fetch(client,record.metadata)

if __name__=='__main__': unittest.main()
