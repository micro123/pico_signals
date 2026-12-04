#!/usr/bin/env python3
"""Physical overwrite/resume/gap journal acceptance, always bounded and restored."""
import sys,time
from pathlib import Path
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'desktop')]
from signals_app.device import Device
from capture import Record
from check_capture import restore

def main():
 d=Device();info,_=d.open('/dev/ttyACM1');print('version',info['version'],flush=True)
 path=Path('build/capture/overwrite-hardware.sigstream');path.unlink(missing_ok=True)
 try:
  d.deploy({'protocol':'pwm','config':{'hz':1000,'duty_permille':500},'data':'e8030000','steps':[{'op':'send'},{'op':'jump','target':0,'count':0}]})
  d.capture_stream_start(20000,'immediate',0,5000,'down',path)
  for pause in (15,8):
   time.sleep(pause)
   s=d.status();assert s['capture']=='sampling' and s['capture_error']=='0',s
   assert int(s['capture_overwritten_blocks'])>0
   result=d.capture_stream_poll();assert result['gap'] and result['lost']>0 and not result['done'],result
   print('after pause',pause,'produced',s['capture_produced'],'overwritten',s['capture_overwritten_blocks'],'gap',result['gap'],'duration_ms',result['gap']['samples']*result['record'].period*1000,flush=True)
   assert result['record'].mask.count(0)>0
   assert all(v in (0,1) for v,m in zip(result['record'].unpack(),result['record'].mask) if m)
  d.capture_stop();deadline=time.monotonic()+15
  while not d.stream.done:
   assert time.monotonic()<deadline
   result=d.capture_stream_poll()
  rec=Record.load(path)
  assert rec.metadata['capture_file_state']=='stopped' and rec.metadata['capture_file_error']=='0'
  assert int(rec.metadata['capture_received'])+int(rec.metadata['capture_lost'])==int(rec.metadata['capture_total'])
  assert int(rec.metadata['capture_gap_count'])>=2
  print('PASS overwrite keeps sampling, resume reports gaps, manual stop drains; file stats', {k:rec.metadata[k] for k in ('capture_total','capture_received','capture_lost','capture_gap_count')},flush=True)
 finally:d.capture_stop();d.stop();restore(d);d.close()
if __name__=='__main__':main()
