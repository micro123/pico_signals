"""Actual C sample-domain trigger and rotation plus host pretrigger contract."""
import ctypes
import errno
from pathlib import Path
import subprocess
import tempfile
import unittest
from capture import start_command,pretrigger_points

ROOT=Path(__file__).resolve().parents[1]
class Scope(ctypes.Structure):
 _fields_=[('samples',ctypes.c_uint32),('pre',ctypes.c_uint32),('next',ctypes.c_uint32),
           ('position',ctypes.c_uint64),('limit',ctypes.c_uint64),('trigger',ctypes.c_uint64),
           ('mask',ctypes.c_uint8),('previous',ctypes.c_uint8),('rising',ctypes.c_bool),
           ('have_previous',ctypes.c_bool),('triggered',ctypes.c_bool)]
class ScopeTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.temp=tempfile.TemporaryDirectory();lib=Path(cls.temp.name)/'scope.so'
  subprocess.run(['cc','-shared','-fPIC','-Wall','-Wextra','-Werror',str(ROOT/'firmware/src/capture_scope.c'),'-o',str(lib)],check=True)
  cls.lib=ctypes.CDLL(str(lib));cls.lib.capture_scope_init.argtypes=[ctypes.POINTER(Scope),ctypes.c_uint32,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_bool,ctypes.c_uint64]
  cls.lib.capture_scope_scan.argtypes=[ctypes.POINTER(Scope),ctypes.c_void_p,ctypes.c_size_t]
  cls.lib.capture_rotate.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_size_t]
 @classmethod
 def tearDownClass(cls):cls.temp.cleanup()
 def scan(self,scope,data):
  source=ctypes.create_string_buffer(data);return self.lib.capture_scope_scan(ctypes.byref(scope),source,len(data))
 def test_ratios_round_to_four_points(self):
  for samples in (40,100,2048,16384,65536):
   for ratio in (10,50):
    s=Scope();self.assertEqual(self.lib.capture_scope_init(ctypes.byref(s),samples,ratio,0,True,1000),0)
    self.assertEqual(s.pre,pretrigger_points(samples,ratio));self.assertEqual(s.pre%4,0)
  self.assertEqual(pretrigger_points(65536,10),6552)
  self.assertEqual(pretrigger_points(65536,50),32768)
 def test_prefill_ignores_early_edges_then_triggers(self):
  for rising in (True,False):
   s=Scope();self.lib.capture_scope_init(ctypes.byref(s),65536,50,7,rising,10000)
   pos=32768+19
   values=bytearray([0 if rising else 128]*(pos+100))
   values[20:40]=bytes([128 if rising else 0])*20
   values[pos:]=bytes([128 if rising else 0])*(len(values)-pos)
   # Toggle all other input bits, which must not affect the trigger channel.
   values=bytes(v|(i&127) for i,v in enumerate(values))
   for off in range(0,len(values),2048):self.assertEqual(self.scan(s,values[off:off+2048]),0)
   self.assertTrue(s.triggered);self.assertEqual(s.trigger,pos)
 def test_edge_exactly_at_dma_boundary(self):
  s=Scope();self.lib.capture_scope_init(ctypes.byref(s),4096,50,0,True,10000)
  self.scan(s,bytes(2048));self.scan(s,bytes(2048));self.scan(s,bytes([1])*2048)
  self.assertTrue(s.triggered);self.assertEqual(s.trigger,4096)
 def test_timeout_is_sample_domain_after_prefill(self):
  for edge,expected in [(139,0),(140,-errno.ETIMEDOUT)]:
   s=Scope();self.lib.capture_scope_init(ctypes.byref(s),80,50,0,True,100)
   result=self.scan(s,bytes(edge)+bytes([1])*100)
   self.assertEqual(result,expected)
   self.assertEqual(s.triggered,not expected)
 def test_invalid_configuration(self):
  for samples,percent,ch,wait in [(4,50,0,1),(8,10,0,1),(100,20,0,1),(65540,50,0,1),(100,50,8,1),(100,50,0,0)]:
   s=Scope();self.assertEqual(self.lib.capture_scope_init(ctypes.byref(s),samples,percent,ch,True,wait),-errno.EINVAL)
 def test_rotation_preserves_exact_wrapped_window(self):
  raw=bytes((i*17+i//256)%256 for i in range(131072))
  for first in (0,1,2,2047,65536,131071):
   source=ctypes.create_string_buffer(raw);self.lib.capture_rotate(source,len(raw),first)
   self.assertEqual(source.raw[:len(raw)],raw[first:]+raw[:first])
 def test_host_command_and_validation(self):
  self.assertEqual(start_command(1000000,65536,'rising',0,5000,'down',50),'signals capture scope 1000000 65536 50 rising 0 5000 down')
  for args in [(1000,4,'rising',0,100,'none',50),(1000,65536,'immediate',0,100,'none',10),(1000,65536,'rising',0,100,'none',20),(2000000,65536,'rising',0,100,'none',50)]:
   with self.assertRaises(ValueError):start_command(*args)
if __name__=='__main__':unittest.main()
