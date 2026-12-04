#!/usr/bin/env python3
"""Physical GP0 -> GP10 loopback acceptance; restores saved pre-upgrade configuration."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from signals_app.device import Device
from capture import RATES, Record, fields
from update import SMPError
from serial.tools import list_ports

ROOT=Path(__file__).resolve().parents[1]

def restore(device):
    path=ROOT/'local/pre-capture-state.txt'
    if not path.exists(): return
    source=fields(path.read_text())
    # Saved state for this upgrade was a stopped I2C-write flow, not SENT.
    if source.get('protocol')!='i2c-write': return
    import re
    instructions=[]
    for op,args in re.findall(r'^\d+ (send|step|wait|jump|data)([^\n]*)',path.read_text(),re.M):
        values=args.split(); row={'op':op}
        if op=='wait': row['ms']=int(values[0])
        if op=='jump': row.update(target=int(values[0]),count=int(values[1]))
        if op=='data': row['hex']=values[0]
        instructions.append(row)
    option=int(source['option'])
    doc={'protocol':'i2c-write','config':{'hz':int(source['rate']),'address':option&127,
        'internal_pullups':bool(option&256),'ignore_ack':True},'data':source['next_data'],'steps':instructions}
    if source.get('counter')=='on':
        doc['counter']={key:int(source[key]) for key in ('offset','width','step')}
        doc['counter']['order']=source['order']
    device.deploy(doc,source.get('output')=='running')
    print('Restored prior I2C-write configuration, running='+str(source.get('output')=='running'),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    args=parser.parse_args()
    port=args.port or next(p.device for p in list_ports.comports() if p.product=='Signals development')
    dev=Device(lambda text:None)
    def wait():
        end=time.monotonic()+10
        while time.monotonic()<end:
            state=dev.status()
            if state.get('capture') not in ('armed','sampling'): return state
            time.sleep(.02)
        raise TimeoutError('Capture did not complete')
    def pwm(hz):
        dev.deploy({'protocol':'pwm','config':{'hz':hz,'duty_permille':500},
                    'data':min(hz,1000).to_bytes(4,'little').hex(),
                    'steps':[{'op':'send'},{'op':'jump','target':0,'count':0}]})
    dev.open(port)
    out=ROOT/'build/capture'; out.mkdir(parents=True,exist_ok=True)
    try:
        pwm(1000)
        # Every fixed preset, at least ~16 periods except near the maximum rate.
        for rate in RATES:
            samples=min(65536,max(64,(rate//1000*16+3)//4*4))
            before=dev.status()
            dev.capture_start(rate,samples,'rising',0,2000,'down')
            state=wait()
            print('Capture',rate,state['capture'],state['capture_error'],state['capture_bytes'],state['capture_codec'],flush=True)
            assert state['capture']=='done' and state['capture_error']=='0',state
            record=dev.capture_read(); raw=record.unpack()
            assert len(raw)==samples and set(value&254 for value in raw)=={0},set(raw)
            if rate>=10000:
                edges=[i for i in range(1,len(raw)) if (raw[i]^raw[i-1])&1]
                assert len(edges)>=8,edges
                distances=[b-a for a,b in zip(edges,edges[1:])]
                half=statistics.median(distances)
                expected=record.rate/2000
                assert abs(half-expected)<=max(1,expected*.015),(rate,half,expected)
                print('Loopback half-period',half,'samples; actual rate',record.rate,flush=True)
            record.save(out/f'loopback-{rate}.sigcap')
            assert Record.load(out/f'loopback-{rate}.sigcap').unpack()==raw
            after=dev.status()
            assert after['output']=='running' and after['error']=='0',after
            assert int(after['frames_sent'])>=int(before['frames_sent']),after
        try:
            dev.shell('signals capture start 1234567 64 immediate 0 5000 down')
        except RuntimeError as error: assert 'rejected:' in str(error)
        else: raise AssertionError('Firmware accepted an arbitrary rate')
        # Dense alternating data must never expand storage.
        pwm(100000)
        dev.capture_start(200000,65536,'immediate',0,1000,'down')
        state=wait(); record=dev.capture_read()
        assert state['capture']=='done',state
        assert record.codec=='raw8',(record.codec,len(record.data))
        record.save(out/'dense-raw.sigcap')
        print('Dense capture RAW fallback:',len(record.data),flush=True)
        # Stop output while capture is armed; acquisition must remain independent.
        dev.capture_start(1000000,65536,'rising',7,60000,'down')
        dev.stop()
        armed=dev.status()
        assert armed['capture']=='armed',armed
        from update import Client
        client=Client(dev.transport)
        for group,cmd in [(0,5),(1,5)]:
            try: client.request(group,cmd,{},write=True)
            except SMPError as exc: assert exc.result.get('rc')==10,exc.result
            else: raise AssertionError('Flash/reset allowed while capture active')
        dev.capture_stop(); assert dev.status()['capture']=='stopped'
        # Timeout and subsequent recovery, while output continues.
        pwm(1000)
        dev.capture_start(1000000,1024,'rising',7,100,'down')
        state=wait(); assert state['capture']=='error' and int(state['capture_error'])<0,state
        assert state['output']=='running'
        dev.capture_stop()
        dev.capture_start(1000000,4096,'falling',0,1000,'down')
        assert wait()['capture']=='done'
        # Result reading and stopping capture never stop the output.
        dev.capture_read()
        dev.capture_stop()
        assert dev.status()['output']=='running'
        print('PASS: rates, physical edge timing, CRC/archive, compression/fallback, independence, timeout/recovery, update gate',flush=True)
    finally:
        dev.capture_stop(); dev.stop()
        restore(dev)
        dev.close()

if __name__=='__main__':main()
