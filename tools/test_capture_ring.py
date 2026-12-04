"""DMA slot ownership, retry semantics, continuous integrity and interrupted files."""
import ctypes
import errno
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import Mock
import zlib
import cbor2
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from signals_app.device import Device
from capture import (BLOCK_SAMPLES, STREAM_MAGIC, StreamReader, StreamWriter,
                     Record, stream_command)

ROOT=Path(__file__).resolve().parents[1]
class Ring(ctypes.Structure):
    _fields_=[(name,ctypes.c_uint32) for name in ('produced','consumed','armed','overwritten')]

class RingOwnershipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        library=Path(cls.temp.name)/'ring.so'
        subprocess.run(['cc','-shared','-fPIC','-Wall','-Wextra','-Werror',str(ROOT/'firmware/src/capture_ring.c'),'-o',str(library)],check=True)
        cls.lib=ctypes.CDLL(str(library))
        cls.lib.capture_ring_init.argtypes=[ctypes.POINTER(Ring)]
        cls.lib.capture_ring_complete.argtypes=[ctypes.POINTER(Ring),ctypes.c_uint32,ctypes.POINTER(ctypes.c_uint32)]
        cls.lib.capture_ring_ack.argtypes=[ctypes.POINTER(Ring),ctypes.c_uint32]
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()
    def test_full_overwrites_oldest_without_stopping(self):
        ring=Ring();self.lib.capture_ring_init(ctypes.byref(ring));next_slot=ctypes.c_uint32()
        for seq in range(10000):
            self.assertEqual(self.lib.capture_ring_complete(ctypes.byref(ring),seq,ctypes.byref(next_slot)),0)
            self.assertEqual(next_slot.value,seq+2)
            self.assertEqual(ring.produced-ring.consumed,min(seq+1,62))
            self.assertLessEqual(ring.armed-ring.consumed,64)
        self.assertEqual((ring.produced,ring.consumed,ring.armed,ring.overwritten),(10000,9938,10002,9938))
        self.assertEqual(self.lib.capture_ring_ack(ctypes.byref(ring),0),0)
        self.assertEqual(self.lib.capture_ring_ack(ctypes.byref(ring),9939),0)
        self.assertEqual(ring.consumed,9939)
    def test_multiple_wraps_and_idempotent_ack(self):
        ring=Ring();self.lib.capture_ring_init(ctypes.byref(ring));next_slot=ctypes.c_uint32()
        for seq in range(10000):
            self.assertEqual(self.lib.capture_ring_complete(ctypes.byref(ring),seq,ctypes.byref(next_slot)),0)
            self.assertEqual(self.lib.capture_ring_ack(ctypes.byref(ring),seq+1),0)
            self.assertEqual(self.lib.capture_ring_ack(ctypes.byref(ring),seq+1),0)
            self.assertEqual(ring.armed-ring.consumed,2)
    def test_invalid_ack_and_completion_order(self):
        ring=Ring();self.lib.capture_ring_init(ctypes.byref(ring));next_slot=ctypes.c_uint32()
        self.assertEqual(self.lib.capture_ring_ack(ctypes.byref(ring),1),-errno.EINVAL)
        self.assertEqual(self.lib.capture_ring_complete(ctypes.byref(ring),1,ctypes.byref(next_slot)),-errno.EIO)
        self.assertEqual((ring.produced,ring.consumed,ring.armed),(0,0,2))


def reply(seq, raw=None, **overrides):
    if raw is None:raw=bytes(((i+seq*2048)//50)&1 for i in range(2048))
    data={'id':3,'seq':seq,'first':seq*2048,'data':raw,'codec':'raw8',
          'crc':zlib.crc32(raw),'clock':150000000,'div256':128000,'rate':100000,
          'state':'sampling','error':0,'queued':1 if raw else 0}
    data.update(overrides);return data

class StreamTests(unittest.TestCase):
    def test_fixed_stream_rates(self):
        for rate in (1000,2000,5000,10000,20000):stream_command(rate)
        for rate in (1234,50000,100000,200000,1000000):
            with self.assertRaises(ValueError):stream_command(rate)
    def test_checks_before_acknowledging(self):
        client=Mock();reader=StreamReader(client,3)
        for bad in [reply(0,id=4),reply(1),reply(0,first=1),reply(0,crc=0),reply(0,queued=0),reply(0,codec='bad')]:
            client.request.return_value=bad
            with self.assertRaises(ValueError):reader.poll()
            self.assertEqual(reader.sequence,0)
        client.request.return_value=reply(0);reader.poll()
        self.assertEqual(reader.sequence,1)
        client.request.assert_called_with(0x5343,1,{'id':3,'ack':0})
        client.request.return_value=reply(1,b'',state='stopped');result=reader.poll()
        client.request.assert_called_with(0x5343,1,{'id':3,'ack':1})
        self.assertTrue(result['done'])
    def test_rolling_memory_file_retains_full_history(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'record.sigstream';client=Mock();reader=StreamReader(client,3,StreamWriter(path))
            for seq in range(80):
                client.request.return_value=reply(seq);result=reader.poll()
                self.assertLessEqual(len(reader.raw),65536)
                self.assertEqual(int(result['record'].metadata['capture_first']),max(0,(seq+1)*2048-65536))
            client.request.return_value=reply(80,b'',state='stopped');reader.poll()
            record=Record.load(path)
            self.assertEqual(record.unpack(),reader.raw)
            self.assertEqual(record.metadata['capture_total'],'163840')
            self.assertEqual(record.metadata['capture_file_state'],'stopped')
            self.assertEqual(record.metadata['capture_first'],'98304')
            with self.assertRaises(FileExistsError):StreamWriter(path)
    def test_full_and_timeout_terminate_explicitly(self):
        for error in (-errno.ENOBUFS,-errno.ETIMEDOUT):
            client=Mock();reader=StreamReader(client,3)
            client.request.return_value=reply(0,b'',state='error',error=error)
            result=reader.poll();self.assertTrue(result['done']);self.assertEqual(result['error'],error)
    def test_timebase_changes_are_rejected(self):
        client=Mock();reader=StreamReader(client,3)
        client.request.return_value=reply(0);reader.poll()
        client.request.return_value=reply(1,div256=256)
        with self.assertRaises(ValueError):reader.poll()
        self.assertEqual(reader.sequence,1)
    def test_interrupted_file_keeps_valid_prefix(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'record.sigstream';client=Mock();writer=StreamWriter(path);reader=StreamReader(client,3,writer)
            client.request.return_value=reply(0);reader.poll();writer.file.write(b'\x40\x00');writer.file.close()
            record=Record.load(path)
            self.assertEqual(record.samples,2048);self.assertEqual(record.metadata['capture_file_state'],'interrupted')
            with path.open('ab') as out:out.write(b'\x00\x00'+b'bad'*30)
            with self.assertRaises((ValueError,cbor2.CBORDecodeError)):Record.load(path)
    def test_disk_failure_does_not_acknowledge_block(self):
        client=Mock();writer=Mock();writer.block.side_effect=OSError('disk full');reader=StreamReader(client,3,writer)
        client.request.return_value=reply(0)
        with self.assertRaises(OSError):reader.poll()
        self.assertEqual(reader.sequence,0)
    def test_overwrite_reports_gap_and_continues(self):
        client=Mock();reader=StreamReader(client,3)
        client.request.return_value=reply(0);reader.poll()
        client.request.return_value=reply(3,lost=2)
        result=reader.poll()
        self.assertEqual(result['gap'],{'first':2048,'samples':4096})
        self.assertEqual((result['samples'],result['received'],result['lost'],result['gap_count']),(8192,4096,4096,1))
        self.assertFalse(result['done']);self.assertEqual(result['error'],0)
        rec=result['record'];self.assertEqual(rec.value(2048),None);self.assertIsNotNone(rec.value(6144))
        self.assertEqual(rec.mask.count(0),4096)
        client.request.return_value=reply(4);reader.poll()
        client.request.assert_called_with(0x5343,1,{'id':3,'ack':4})
    def test_gap_file_roundtrip_and_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'gap.sigstream';client=Mock();reader=StreamReader(client,3,StreamWriter(path))
            for seq,lost in [(0,0),(2,1),(4,1)]:
                client.request.return_value=reply(seq,lost=lost);reader.poll()
            client.request.return_value=reply(5,b'',state='stopped');reader.poll()
            rec=Record.load(path)
            self.assertEqual((rec.metadata['capture_total'],rec.metadata['capture_received'],rec.metadata['capture_lost'],rec.metadata['capture_gap_count']),('10240','6144','4096','2'))
            self.assertEqual(rec.mask.count(0),4096);self.assertEqual(len(rec.metadata['capture_gaps']),2)
            snap=Path(temp)/'gap.sigcap';rec.save(snap);loaded=Record.load(snap)
            self.assertEqual(loaded.mask,rec.mask);self.assertEqual(loaded.value(2048),None)
    def test_long_gap_does_not_allocate_unbounded_history(self):
        client=Mock();reader=StreamReader(client,3)
        client.request.return_value=reply(1000000,lost=1000000);result=reader.poll()
        self.assertEqual(len(reader.raw),65536)
        self.assertEqual(result['lost'],2048000000)
        self.assertEqual(result['record'].mask.count(1),2048)
        self.assertEqual(result['record'].metadata['capture_first'],str(2048002048-65536))
    def test_undeclared_or_wrong_gap_rejected(self):
        client=Mock();reader=StreamReader(client,3)
        for bad in [reply(2),reply(2,lost=1),reply(2,lost=-1),reply(2,b'',lost=2),reply(0,lost=1)]:
            client.request.return_value=bad
            with self.assertRaises(ValueError):reader.poll()
            self.assertEqual(reader.sequence,0)
    def test_corrupt_gap_frame_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'gap.sigstream';client=Mock();writer=StreamWriter(path);reader=StreamReader(client,3,writer)
            client.request.return_value=reply(1,lost=1);reader.poll();reader.close('stopped')
            data=path.read_bytes();offset=len(STREAM_MAGIC);length=struct.unpack_from('<I',data,offset)[0]
            frame=cbor2.loads(data[offset+4:offset+4+length]);frame['gap']['samples']=4096
            changed=cbor2.dumps(frame);path.write_bytes(STREAM_MAGIC+struct.pack('<I',len(changed))+changed+data[offset+4+length:])
            with self.assertRaises(ValueError):Record.load(path)
    def test_legacy_continuous_files_still_load(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'old.sigstream';client=Mock();reader=StreamReader(client,3,StreamWriter(path))
            client.request.return_value=reply(0);reader.poll();reader.close('stopped')
            data=path.read_bytes();path.write_bytes(b'SIGSTRM\x01'+data[len(STREAM_MAGIC):])
            self.assertEqual(Record.load(path).samples,2048)
    def test_disconnect_failure_still_closes_port_and_file(self):
        device=Device();device.transport=Mock();transport=device.transport
        device.stream=Mock(done=False);stream=device.stream
        device.shell=Mock(side_effect=TimeoutError('unplugged'))
        with self.assertRaises(TimeoutError):device.close()
        transport.close.assert_called_once();stream.close.assert_called_once_with('disconnected')
        self.assertIsNone(device.transport);self.assertIsNone(device.stream)
    def test_no_new_finite_capture_before_draining_stream(self):
        device=Device();device.stream=Mock(done=False);device.capture_supported=True
        device.shell=Mock()
        with self.assertRaises(ValueError):device.capture_start(1000,4,'immediate',0,100,'none')
        device.shell.assert_not_called()

if __name__=='__main__':unittest.main()
