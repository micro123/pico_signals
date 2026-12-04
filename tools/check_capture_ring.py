#!/usr/bin/env python3
"""Physical GP0 -> GP10 stream checks, boundaries, overflow and finite regression."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from signals_app.device import Device
from capture import STREAM_RATES, Record
from update import Client
from check_capture import restore

ROOT=Path(__file__).resolve().parents[1]
def check_wave(raw,rate,hz=1000):
    # Only GP0 -> GP10 is wired for this test. Other input levels are not
    # looped back and do not establish whether CH0 captured the PWM correctly.
    raw=bytes(value&1 for value in raw)
    assert set(raw)<={0,1} and len(set(raw))==2,set(raw)
    edges=[i for i in range(1,len(raw)) if raw[i]!=raw[i-1]]
    expected=rate/(hz*2)
    assert len(edges)>4,len(edges)
    # The generator emits 1000-cycle frames and has a CPU rearm pause
    # once per second. Distinguish those source pauses from DMA block boundaries.
    gaps=[(a,b) for a,b in zip(edges,edges[1:]) if abs(b-a-expected)>1.1]
    assert all(expected < b-a < rate*.03 for a,b in gaps),(rate,gaps[:20])
    assert len(gaps)<=len(raw)/rate+2,(rate,gaps)
    for boundary in range(2048,len(raw),2048):
        before=[edge for edge in edges if edge<boundary]
        after=[edge for edge in edges if edge>=boundary]
        if before and after and (before[-1],after[0]) not in gaps:
            assert abs(after[0]-before[-1]-expected)<=1.1,(boundary,before[-1],after[0])


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--port',default='/dev/ttyACM1');ap.add_argument('--seconds',type=float,default=5);args=ap.parse_args()
    d=Device();info,_=d.open(args.port);out=ROOT/'build/capture';out.mkdir(parents=True,exist_ok=True)
    def pwm(hz):d.deploy({'protocol':'pwm','config':{'hz':hz,'duty_permille':500},'data':min(hz,1000).to_bytes(4,'little').hex(),'steps':[{'op':'send'},{'op':'jump','target':0,'count':0}]})
    try:
        print('version',info['version'],flush=True)
        pwm(1000)
        for rate in STREAM_RATES:
            hz=100 if rate<10000 else 1000
            pwm(hz)
            path=out/f'ring-{rate}.sigstream';path.unlink(missing_ok=True)
            state=d.capture_stream_start(rate,'rising',0,2000,'down',path)
            raw=bytearray();times=[];end=time.monotonic()+args.seconds
            while time.monotonic()<end and not d.stream.done:
                start=time.monotonic();result=d.capture_stream_poll();times.append(time.monotonic()-start)
                if result['record']:raw.extend(result['record'].unpack()[-2048:])
                else:time.sleep(.002)
            d.capture_stop()
            while not d.stream.done:
                result=d.capture_stream_poll()
                if result['record']:raw.extend(result['record'].unpack()[-2048:])
            rec=Record.load(path);assert int(rec.metadata['capture_total'])==len(raw)
            check_wave(raw,rate,hz)
            print('rate',rate,'samples',len(raw),'error',result['error'],'mean_request_ms',round(statistics.mean(times)*1000,2),'max_ms',round(max(times)*1000,2),flush=True)
        # No host acknowledgements: capacity wraps, sampling continues.
        pwm(1000)
        state=d.capture_stream_start(20000,'immediate',0,5000,'down')
        time.sleep(7)
        state=d.status();assert state['capture']=='sampling' and state['capture_error']=='0',state
        result=d.capture_stream_poll()
        assert result['gap'] and result['lost']>0 and not result['done'],result
        check_wave(result['record'].unpack()[-2048:],20000)
        d.capture_stop()
        while not d.stream.done:result=d.capture_stream_poll()
        assert result['error']==0
        print('PASS full ring overwrites; host reports missing interval; sampling continues',flush=True)
        # Finite path reuses the same storage and still returns original records.
        d.capture_start(1000000,65536,'rising',0,2000,'down')
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            state=d.status()
            if state['capture']=='done':break
        assert state['capture']=='done',state
        rec=d.capture_read();check_wave(rec.unpack(),1000000)
        assert d.status()['output']=='running'
        print('PASS finite regression and output remained running',flush=True)
        # Continuous trigger timeout does not stop output; stream drains and finalizes.
        d.capture_stream_start(10000,'rising',7,100,'down');time.sleep(.2)
        result=d.capture_stream_poll();assert result['done'] and result['error']==-116,result
        assert d.status()['output']=='running'
        print('PASS trigger timeout releases DMA without stopping output',flush=True)
    finally:
        d.capture_stop();d.stop();restore(d);d.close()

if __name__=='__main__':main()
