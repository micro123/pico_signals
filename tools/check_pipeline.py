#!/usr/bin/env python3
"""Snapshot/restore the board and verify double-buffer scheduling on hardware."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from signals_app.device import Device
from capture import Record

SAVED=Path('local/pipeline-before.json')


def wait_capture(dev):
    end=time.monotonic()+8
    while time.monotonic()<end:
        state=dev.status()
        if state.get('capture')=='done':return dev.capture_read()
        assert state.get('capture') not in ('error','stopped'),state
    raise TimeoutError('Capture did not finish')


def measure(dev,label):
    dev.capture_start(1000000,65536,'immediate',0,5000,'none')
    rec=wait_capture(dev);rec.save(Path('build/capture')/f'pipeline-{label}.sigcap')
    raw=rec.unpack();bits=[v&1 for v in raw]
    # Fixed 0x50+W address signature on GP0 -> GP10: SDA transitions after
    # START at 10,30,50,70,175 us for 50 kHz. This measures START repetition,
    # not an independent SCL/STOP timing measurement.
    edges=[i for i in range(1,len(bits)) if bits[i]!=bits[i-1]]
    starts=[]
    for n,pos in enumerate(edges[:-5]):
        if bits[pos]:continue
        offsets=[(edges[n+j]-pos)*rec.period*1e6 for j in range(1,6)]
        if all(abs(a-b)<4 for a,b in zip(offsets,(10,30,50,70,175))):starts.append(pos)
    intervals=[(b-a)*rec.period*1e6 for a,b in zip(starts,starts[1:])]
    print(label,'I2C START count',len(starts),'interval us',
          {'min':min(intervals),'median':statistics.median(intervals),'max':max(intervals)} if intervals else 'unavailable',flush=True)
    return intervals


def completed(dev,seconds=8):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        state=dev.status()
        if state['program']=='done':return state
        assert state['program']!='error',state
    raise TimeoutError('Program did not finish')


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('action',choices=('snapshot','verify','protocols','restore'))
    ap.add_argument('--port',default='/dev/ttyACM1');args=ap.parse_args()
    dev=Device();info,state=dev.open(args.port)
    try:
        if args.action=='snapshot':
            source,state=dev.read_program();SAVED.parent.mkdir(exist_ok=True)
            SAVED.write_text(json.dumps({'document':source,'state':state},indent=2)+'\n')
            print('Saved original program and state; firmware',info.get('version'),flush=True)
            if source['protocol']=='i2c-write' and source['config']['hz']==50000 and state['output']=='running':measure(dev,'before')
            return
        saved=json.loads(SAVED.read_text())
        if args.action in ('verify','protocols'):
            assert tuple(int(v) for v in info['version'].split('.')[:2])>=(0,14),info
            try:
                if args.action=='protocols':
                    from signals_app.model import WAVE_PROTOCOLS,default_document
                    for name in (*WAVE_PROTOCOLS,'uart','spi','modbus'):
                        source=default_document(name);source.pop('counter',None)
                        source['steps']=[{'op':'send'},{'op':'jump','target':0,'count':3}]
                        dev.stop();before=dev.status();dev.deploy(source);end=completed(dev)
                        assert int(end['frames_sent'])-int(before['frames_sent'])==4,end
                        assert end['error']=='0' and end['program_executed']=='8',end
                        print('PASS protocol',name,'4 frames, exact counts, error=0',flush=True)
                    return
                # Known 50 kHz I2C loop, with no user WAIT.
                source={'protocol':'i2c-write','config':{'hz':50000,'address':80,'internal_pullups':True},
                        'data':'0000aaff','counter':{'offset':0,'width':2,'order':'le','step':1},
                        'steps':[{'op':'send'},{'op':'step'},{'op':'jump','target':0,'count':0}]}
                dev.deploy(source);first=dev.status();intervals=measure(dev,'after');last=dev.status()
                assert last['output']=='running' and last['error']=='0',last
                assert int(last['wave_prefetch_hits'])>int(first['wave_prefetch_hits']),last
                assert intervals and statistics.median(intervals)<2000,intervals
                print('PASS live loop: prefetch hits increased; capture CRC passed; START interval below 2 ms',flush=True)
                # Exact finite counts, wrap, decrement, DATA and explicit WAIT.
                for step,order,seed in [(1,'le','ffffaaff'),(-1,'be','0000aaff')]:
                    source['data']=seed;source['counter'].update(step=step,order=order)
                    source['steps']=[{'op':'send'},{'op':'step'},{'op':'jump','target':0,'count':9}]
                    dev.stop();before=dev.status();dev.deploy(source);end=completed(dev)
                    assert int(end['frames_sent'])-int(before['frames_sent'])==10,end
                    assert end['program_executed']=='30',end
                    expected=((int.from_bytes(bytes.fromhex(seed)[:2],'little' if order=='le' else 'big')+10*step)&65535)
                    assert bytes.fromhex(end['next_data'])[:2]==expected.to_bytes(2,'little' if order=='le' else 'big'),end
                source.pop('counter');source['data']='0000aaff'
                source['steps']=[{'op':'data','hex':'1234aaff'},{'op':'send'},
                                 {'op':'data','hex':'5678aaff'},{'op':'send'}]
                before=dev.status();dev.deploy(source);end=completed(dev)
                assert int(end['frames_sent'])-int(before['frames_sent'])==2 and end['next_data']=='5678aaff',end
                source['steps']=[{'op':'send'},{'op':'wait','ms':500},{'op':'jump','target':0,'count':4}]
                dev.deploy(source);began=time.monotonic();end=completed(dev)
                assert time.monotonic()-began>.3,end
                for steps in ([{'op':'wait','ms':60000}],[{'op':'jump','target':0,'count':0}]):
                    source['steps']=steps;dev.deploy(source);began=time.monotonic();end=dev.stop()
                    assert end['program']=='stopped' and time.monotonic()-began<2,end
                # Preview of an invalid future payload must not prevent the
                # current valid SEND; STEP still commits before the later error.
                source={'protocol':'dshot','config':{'bitrate':600000,'telemetry':False},'data':'07ff',
                        'counter':{'offset':0,'width':2,'order':'be','step':1},
                        'steps':[{'op':'send'},{'op':'step'},{'op':'jump','target':0,'count':0}]}
                before=dev.status();dev.deploy(source)
                end=dev.status()
                assert end['program']=='error' and end['next_data']=='0800',end
                assert int(end['frames_sent'])-int(before['frames_sent'])==1,end
                print('PASS finite sends, LE increment/BE decrement, DATA, explicit WAIT, empty-loop stop, future-error ordering',flush=True)
            finally:
                dev.capture_stop();dev.stop()
                dev.deploy(saved['document'],saved['state']['output']=='running')
                print('Restored original configuration and running state',flush=True)
        else:dev.deploy(saved['document'],saved['state']['output']=='running')
        Path('build/pipeline-final-state.json').write_text(json.dumps(dev.status(),indent=2)+'\n')
    finally:dev.close()


if __name__=='__main__':main()
