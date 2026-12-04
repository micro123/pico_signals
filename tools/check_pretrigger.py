#!/usr/bin/env python3
"""Physical pretrigger windows, edge index, wraparound, timeout and stop."""
import sys,time
from pathlib import Path
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'desktop')]
from signals_app.device import Device
from capture import SCOPE_RATES,pretrigger_points
from check_capture import restore

def main():
 d=Device();info,_=d.open('/dev/ttyACM1');print('version',info['version'],flush=True)
 out=Path('build/capture');out.mkdir(exist_ok=True,parents=True)
 def pwm(hz,run=True):
  d.deploy({'protocol':'pwm','config':{'hz':hz,'duty_permille':500},'data':min(hz,1000).to_bytes(4,'little').hex(),'steps':[{'op':'send'},{'op':'jump','target':0,'count':0}]},run)
 def wait(seconds=12):
  end=time.monotonic()+seconds
  while time.monotonic()<end:
   state=d.status()
   if state['capture'] not in ('prefill','armed','sampling'):return state
   time.sleep(.01)
  raise TimeoutError('Scope acquisition did not end')
 def read(rate,samples,pre,edge,name):
  state=wait();assert state['capture']=='done' and state['capture_error']=='0',state
  rec=d.capture_read();index=pretrigger_points(samples,pre)
  assert rec.samples==samples and int(rec.metadata['capture_trigger_index'])==index,rec.metadata
  expected=1 if edge=='rising' else 0
  assert (rec.value(index-1)&1)==1-expected and (rec.value(index)&1)==expected,(rate,pre,edge,index,rec.unpack()[index-4:index+4])
  assert set(rec.unpack())<={0,1},set(rec.unpack())
  rec.save(out/f'{name}.sigcap');print('PASS',name,'rate',rate,'trigger_index',index,'bytes',len(rec.data),flush=True)
  return rec
 try:
  pwm(100)
  for rate in (() if '--tail' in sys.argv else SCOPE_RATES):
   if rate==10000:pwm(1000)
   d.capture_start(rate,4096,'rising',0,2000,'down',pre=50)
   read(rate,4096,50,'rising',f'scope-rate-{rate}')
  for pre in (() if '--tail' in sys.argv else (10,50)):
   for edge in ('rising','falling'):
    d.capture_start(1000000,65536,edge,0,2000,'down',pre=pre)
    read(1000000,65536,pre,edge,f'scope-{pre}-{edge}')
  d.capture_start(1000000,65536,'rising',0,2000,'down',pre=50)
  read(1000000,65536,50,'rising','scope-1MS-full-window')
  # No source edges during >1 physical ring revolution; history must survive.
  pwm(1000,False)
  d.capture_start(100000,65536,'rising',0,15000,'down',pre=50)
  time.sleep(1.7);s=d.status();assert s['capture']=='armed',s
  d.shell('signals program run','accepted=program')
  rec=read(100000,65536,50,'rising','scope-wrapped-history')
  assert set(rec.unpack()[:32768])=={0}
  print('PASS trigger after ring wrap retains real preceding low history',flush=True)
  d.capture_start(1000,128,'rising',7,100,'down',pre=50)
  s=wait(6);assert s['capture']=='error' and s['capture_error']=='-116',s
  assert d.status()['output']=='running'
  d.capture_start(1000,65536,'rising',7,5000,'down',pre=50);s=d.capture_stop()
  assert s['capture']=='stopped' and s['capture_sm']=='-1' and s['capture_dma2']=='-1',s
  print('PASS sample-domain timeout after prefill; manual stop releases both DMA channels',flush=True)
 finally:d.capture_stop();d.stop();restore(d);d.close()
if __name__=='__main__':main()
