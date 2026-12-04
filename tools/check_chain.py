#!/usr/bin/env python3
"""Hardware acceptance for I2C-write DMA chaining; restores current output."""
import argparse
import copy
import json
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from signals_app.device import Device
from check_pipeline import measure,completed,wait_capture

SAVED=Path('local/chain-before.json')


def start(dev,source,chain=True):
    dev.deploy(source,False)
    dev.shell('signals wave chain '+('on' if chain else 'off'),'wave_chain=')
    dev.shell('signals program run','accepted=program')
    return dev.status()


def decode_increment(rec):
    raw=rec.unpack();bits=[v&1 for v in raw]
    edges=[i for i in range(1,len(bits)) if bits[i]!=bits[i-1]];starts=[]
    for n,pos in enumerate(edges[:-5]):
        offsets=[(edges[n+j]-pos)*rec.period*1e6 for j in range(1,6)]
        if not bits[pos] and all(abs(a-b)<4 for a,b in zip(offsets,(10,30,50,70,175))):starts.append(pos)
    values=[]
    for pos in starts:
        if pos*rec.period+910e-6>=len(bits)*rec.period:continue
        data=[]
        for byte in range(5):
            value=0
            for bit in range(8):
                index=pos+round((25+(byte*9+bit)*20)*1e-6/rec.period)
                value=(value<<1)|bits[index]
            data.append(value)
        assert data[0]==0xa0 and data[3:]==[0xaa,0xff],data
        values.append(data[1]|data[2]<<8)
    assert len(values)>20 and all((b-a)&65535==1 for a,b in zip(values,values[1:])),values
    print('PASS sampled I2C bodies:',len(values),'consecutive LE +1 values; address 0x50, AA FF preserved',flush=True)


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('action',choices=('snapshot','verify','soak','restore'))
    ap.add_argument('--port',default='/dev/ttyACM1');args=ap.parse_args()
    d=Device();info,state=d.open(args.port)
    try:
        if args.action=='snapshot':
            source,state=d.read_program();SAVED.write_text(json.dumps({'document':source,'state':state},indent=2)+'\n')
            print('Saved current program/state; version',info['version'],flush=True)
            measure(d,'chain-before');return
        saved=json.loads(SAVED.read_text())
        if args.action=='restore':
            d.capture_stop();d.stop();d.deploy(saved['document'],saved['state']['output']=='running');return
        assert info['version'].startswith('0.15.0'),info
        try:
            source={'protocol':'i2c-write','config':{'hz':50000,'address':80,'internal_pullups':True},
                    'data':'0000aaff','counter':{'offset':0,'width':2,'order':'le','step':1},
                    'steps':[{'op':'send'},{'op':'step'},{'op':'jump','target':0,'count':0}]}
            if args.action=='soak':
                first=start(d,source)
                d.capture_stream_start(20000,'immediate',0,5000,'none')
                until=time.monotonic()+30;checks=0;next_status=time.monotonic()
                while time.monotonic()<until:
                    result=d.capture_stream_poll()
                    assert not result['done'] and not result['error'],result
                    if time.monotonic()>=next_status:
                        state=d.status();checks+=1;next_status=time.monotonic()+1
                        assert state['output']=='running' and state['error']=='0' and state['wave_chain_underruns']=='0',state
                    if result['record'] is None:time.sleep(.002)
                d.capture_stop()
                while not d.stream.done:result=d.capture_stream_poll()
                state=d.status()
                assert state['output']=='running' and state['error']=='0' and state['wave_chain_underruns']=='0',state
                print('PASS 30s chain/20kS capture/status soak:',checks,'status reads,',
                      d.stream.total,'samples,',int(state['frames_sent'])-int(first['frames_sent']),
                      'frames; zero output underruns or capture errors;',result['lost'],
                      'host missing samples in',result['gap_count'],'reported gaps',flush=True)
                return
            start(d,source,False);off=measure(d,'chain-off');d.stop()
            start(d,source,True);on=measure(d,'chain-on')
            state=d.status();assert state['output']=='running' and state['error']=='0',state
            assert int(state['wave_chain_links'])>10 and state['wave_chain_underruns']=='0',state
            assert statistics.median(on)<1000 and statistics.median(on)<statistics.median(off), (off,on)
            from capture import Record
            decode_increment(Record.load('build/capture/pipeline-chain-on.sigcap'))
            for step,order,seed in [(1,'le','ffffaaff'),(-1,'be','0000aaff')]:
                source['data']=seed;source['counter'].update(step=step,order=order)
                for sends in (1,2,3,10,101):
                    source['steps']=[{'op':'send'},{'op':'step'},{'op':'jump','target':0,'count':sends-1}] if sends>1 else [{'op':'send'},{'op':'step'}]
                    d.stop();before=d.status();start(d,source);end=completed(d)
                    assert int(end['frames_sent'])-int(before['frames_sent'])==sends,end
                    assert end['program_executed']==str(sends*3 if sends>1 else 2),end
                    value=(int.from_bytes(bytes.fromhex(seed)[:2], 'little' if order=='le' else 'big')+sends*step)&65535
                    assert bytes.fromhex(end['next_data'])[:2]==value.to_bytes(2,'little' if order=='le' else 'big'),end
                    print('PASS finite frames',sends,'counter',step,order,flush=True)
            source.pop('counter');source['data']='0000aaff'
            source['steps']=[{'op':'data','hex':'1234aaff'},{'op':'send'},
                             {'op':'data','hex':'5678aaff'},{'op':'send'}]
            before=d.status();start(d,source);end=completed(d)
            assert int(end['frames_sent'])-int(before['frames_sent'])==2 and end['next_data']=='5678aaff',end
            source['steps']=[{'op':'send'},{'op':'wait','ms':500},{'op':'jump','target':0,'count':4}]
            start(d,source);began=time.monotonic();end=completed(d)
            assert time.monotonic()-began>.3 and end['program_executed']=='15',end
            # Stop drains the published peer; no frames may appear after reply.
            source['steps']=[{'op':'send'},{'op':'jump','target':0,'count':0}]
            for _ in range(3):
                start(d,source);began=time.monotonic();end=d.stop()
                assert end['program']=='stopped' and end['error']=='0' and time.monotonic()-began<2,end
                after=d.status();assert after['frames_sent']==end['frames_sent'],after
            # Finite positive-WAIT path and all existing protocols still use
            # their original stop behavior. Stress the shortest I2C frames.
            for rate,data in [(2000,'00'),(100000,'00'),(100000,'00'*256)]:
                source['config']['hz']=rate;source['data']=data
                source['steps']=[{'op':'send'},{'op':'jump','target':0,'count':9}]
                before=d.status();start(d,source);end=completed(d)
                assert int(end['frames_sent'])-int(before['frames_sent'])==10 and end['error']=='0',end
                print('PASS rate',rate,'bytes',len(data)//2,'10 finite frames',flush=True)
            print('PASS DMA chain: on/off timing, sampled payload sequence, finite counts, signs, DATA, WAIT, stop drain, rates',flush=True)
        finally:
            d.capture_stop();d.stop();d.deploy(saved['document'],saved['state']['output']=='running')
            Path('build/chain-final-state.json').write_text(json.dumps(d.status(),indent=2)+'\n')
            print('Restored original program and running state',flush=True)
    finally:d.close()


if __name__=='__main__':main()
