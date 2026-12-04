#!/usr/bin/env python3
"""Exercise all no-response output protocols on a real board (drives GP0..GP3).

Checks reported state, completion, counters and CRC; no physical waveform
or external-device compatibility acceptance is implied.
"""

import argparse
import json
from pathlib import Path
import time

from program import compile_flow
from probe_i2c import fields
from update import SMPError, connect
from wifi_setup import command


def crc(data):
    value=0xffff
    for byte in data:
        value^=byte
        for _ in range(8):value=(value>>1)^(0xa001 if value&1 else 0)
    return value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    args=parser.parse_args();args.host=None
    client=connect(args)
    root=Path(__file__).resolve().parent.parent

    def shell(text,expected=None):
        reply=command(client.transport.dev,text)
        print(reply,flush=True)
        assert expected is None or expected in reply,(text,reply)
        return fields(reply)

    def finished(protocol):
        before=shell('signals status')
        shell(f'signals {protocol} send','accepted=send')
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            after=shell('signals status')
            if after['output']=='configured':
                assert after['error']=='0',after
                assert int(after['frames_sent'])==int(before['frames_sent'])+1,after
                return after
            time.sleep(.02)
        raise AssertionError('Output did not finish')

    def reconnect():
        nonlocal client
        client.transport.close();time.sleep(.6)
        client=connect(args);shell('')

    try:
        shell('')
        shell('signals info','wave_protocols=')
        names=['pwm','stepdir','encoder','i2s','manchester','dmanchester','nec','rc5','ws2812','modbus',
               'i2c-write','onewire','can','lin','dmx','dshot',
               'sent','ps2','microwire','smbus','sbus','crsf','hdlc','jtag','swd']
        for name in names:
            doc=json.loads((root/f'examples/{name}-loop.json').read_text())
            _,configs,instructions=compile_flow(doc)
            owner='modbus' if name=='modbus' else 'wave'
            shell('signals mode '+owner)
            for text in configs:shell(text,'output=configured' if ' config ' in text else None)
            state=shell('signals status','backend=pio-'+('modbus' if name=='modbus' else 'wave'))
            if owner=='wave':
                assert state['wave_sm']=='0' and state['wave_dma']=='0',state
            if name in ('i2c-write','onewire','can','ps2','microwire','smbus','crsf','jtag','swd'):
                assert state['response']=='ignored',state
                assert int(state['open_drain_mask'])=={'i2c-write':3,'onewire':1,'ps2':3,'smbus':3}.get(name,0)
            state=finished(owner)
            if owner=='wave':
                assert int(state['wave_words'])>0 and int(state['wave_cycles'])>0,state
            # A single SEND advances the counter. Restore the initial body
            # and rule before checking a bounded program such as SENT 0..15.
            for text in configs:
                if ' config ' not in text:shell(text)
            shell('signals program clear')
            for instruction in instructions:shell('signals program add '+instruction)
            shell('signals program check','program_check=ok')
            shell('signals program run','accepted=program')
            first=shell('signals program status','program=running')
            for text in ['signals program clear','signals wave config pwm 1000 500',
                         f'signals {owner} data 00']:
                shell(text,'rejected')
            for group,identifier in [(1,5),(0,5)]:
                try:client.request(group,identifier,{},write=True)
                except SMPError as error:assert error.result.get('rc')==10,error.result
                else:raise AssertionError('Management write/reset allowed during output')
            reconnect()
            after=shell('signals program status','output=running')
            assert after['error']=='0' and int(after['frames_sent'])>int(first['frames_sent']),after
            stopped=shell('signals program stop','program=stopped')
            time.sleep(.1)
            assert shell('signals status')['frames_sent']==stopped['frames_sent']
        # Pulse counts can mutate explicitly. Test both signs and the range
        # failure path so corrupted/mutated payloads stop instead of hanging.
        shell('signals mode wave')
        shell('signals wave config pwm 1000 500')
        shell('signals wave data 01000000')
        shell('signals counter set 0 4 le 1')
        finished('wave')
        shell('signals counter status','next_data=02000000')
        shell('signals counter set 0 4 le -1')
        finished('wave')
        shell('signals counter status','next_data=01000000')
        finished('wave')
        shell('signals wave send','rejected') # Next pulse count is zero.
        # Long one-second transaction stop must remain bounded.
        shell('signals wave data 01000000')
        shell('signals wave config pwm 1 500')
        shell('signals wave data 01000000')
        shell('signals wave loop 60000')
        started=time.monotonic();shell('signals wave stop','output=configured')
        assert time.monotonic()-started<2
        # Parameter and layout rejection.
        for invalid in ['pwm 0 500','pwm 100001 500','pwm 1000 0','stepdir 1000 2',
                        'encoder 1000 2','i2s 48000 20','manchester 99 0','nec 29999 1',
                        'rc5 36000 2','ws2812 800000 299','unknown 1000 0',
                        'i2c-write 100001 336','i2c-write 5000 128','i2c-write 5000 7',
                        'onewire 14285 4','can 1000001 0','can 500000 2','lin 20001 1',
                        'dmx 250000 513','dmx 249999 512','dshot 200000 0','dshot 600000 2',
                        'sent 2 0','sent 3 11','ps2 9999 1','microwire 100000 261',
                        'smbus 5000 1872','sbus 100000 2','crsf 420001 456',
                        'hdlc 99 0','jtag 100000 3','jtag 100000 256','swd 100000 3']:
            shell('signals wave config '+invalid,'Expected:')
        for name,rate,opt,data in [('pwm',1000,500,'00'),('encoder',1000,0,'0100000000000000'),
                                   ('i2s',48000,24,'00000000'),('rc5',36000,0,'0000'),
                                   ('ws2812',800000,300,'00'),('can',500000,0,'00000800'),
                                   ('can',500000,1,'20000000'),('can',500000,0,'0001'),
                                   ('lin',19200,1,'3e00'),('dmx',250000,1,'000000'),
                                   ('dshot',600000,0,'0800'),('dshot',600000,0,'00'),
                                   ('i2c-write',2000,336,'00'*221),('sent',3,0,'0010'),
                                   ('microwire',100000,262,'0100400000'),
                                   ('smbus',5000,848,'1000'),('sbus',100000,1,'0000'),
                                   ('crsf',420000,456,'0000'),('hdlc',100,0,'00'*256),
                                   ('jtag',100000,1025,'10'),('swd',100000,768,'0800000000')]:
            shell(f'signals wave config {name} {rate} {opt}')
            shell('signals wave data '+data,'rejected')
        # Runtime field overflow stops after the last valid transaction.
        shell('signals wave config pwm 1000 500')
        shell('signals wave data 01000000')
        shell('signals counter set 0 4 le -1')
        shell('signals wave loop 0','accepted=loop')
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            d=shell('signals status')
            if d['output']=='configured':break
            time.sleep(.02)
        else:raise AssertionError('Invalid mutated pulse count did not stop')
        assert d['error']!='0',d
        # CRC must be regenerated after mutation, not incremented as payload.
        shell('signals mode modbus')
        shell('signals modbus config 19200')
        shell('signals modbus data 010600010000')
        before=shell('signals modbus frame')
        shell('signals counter set 4 2 be 1')
        finished('modbus')
        after=shell('signals modbus frame')
        assert before['next_wire']!=after['next_wire']
        packet=bytes.fromhex(after['next_wire']);value=crc(packet[:-2])
        assert packet[-2:]==value.to_bytes(2,'little') and packet[:-2].hex()=='010600010001',after
        shell('signals modbus data 01030000000a')
        shell('signals modbus frame','next_wire=01030000000ac5cd')
        for data in ['00','f803','0100','01'*255]:shell('signals modbus data '+data,'rejected')
        # Rate/format endpoints and maximum supported finite buffers. Device
        # counters prove only completion, not physical timing at those rates.
        cases=[('pwm',100000,10,(20).to_bytes(4,'little')),
               ('pwm',100000,990,(20).to_bytes(4,'little')),
               ('pwm',4096,500,(4096).to_bytes(4,'little')),
               ('stepdir',100000,1,(20).to_bytes(4,'little')),
               ('encoder',4096,1,(4096).to_bytes(4,'little')*2),
               ('encoder',100000,0,(20).to_bytes(4,'little')+(5).to_bytes(4,'little')),
               ('i2s',48000,16,bytes(256)),('i2s',48000,24,bytes(252)),
               ('i2s',48000,32,bytes(256)),('i2s',8000,32,bytes(256)),
               ('manchester',1000000,1,bytes(range(256))),
               ('manchester',100,0,b'\x55'),('dmanchester',1000000,1,bytes(range(256))),
               ('nec',60000,1,b'\xff\xff'),('rc5',30000,1,bytes.fromhex('3fff')),
               ('ws2812',800000,1000,bytes(range(255))),
               ('i2c-write',2000,0x150,bytes(220)),
               ('i2c-write',100000,0x177,bytes(range(256))),
               ('onewire',14285,3,bytes(256)),('onewire',14285,2,b'\x55\xaa'),
               ('can',10000,0,bytes.fromhex('000007ff')+b'\xff'*8),
               ('can',1000000,1,bytes.fromhex('1fffffff')+bytes(8)),
               ('can',500000,0,bytes(4)),
               ('lin',1000,0,b'\x12'+b'\xff'*8),('lin',20000,1,b'\x3c'+bytes(8)),
               ('lin',19200,1,b'\x12'),('dmx',250000,512,bytes(range(256))),
               ('dmx',250000,1,b'\x00\xff'),
               ('dshot',150000,0,b'\x07\xff'),('dshot',300000,1,b'\x00\x30'),
               ('dshot',600000,1,b'\x04\x16'),
               ('sent',90,768,bytes([15])*7),('sent',3,0,b'\x00\x00'),
               ('ps2',10000,1,bytes(range(256))),('ps2',16700,1,b'\x55\xaa'),
               ('microwire',10000,9,bytes.fromhex('0101ffff')),
               ('microwire',1000000,265,bytes.fromhex('0201ff')),
               ('microwire',100000,262,bytes.fromhex('000030')),
               ('smbus',2000,0x550,b'\x10\x20'+bytes(range(32))),
               ('smbus',100000,0x150,bytes.fromhex('1055')),
               ('sbus',100000,0,b'\xff\x07'*16+b'\x0f'),
               ('crsf',420000,0xc8,b'\x14'+bytes(60)),
               ('hdlc',100,1,b'\xff'),('hdlc',1000000,1,b'\xff'*256),
               ('jtag',1000,1025,b'\x0a'),('jtag',1000000,2,bytes(256)),
               ('jtag',100000,0,bytes([0,1,2,3])*64),
               ('swd',1000,0x702,b'\x00'),('swd',1000000,0x301,b'\x07'),
               ('swd',100000,0x100,bytes.fromhex('07ffffffff'))]
        shell('signals mode wave')
        for name,rate,opt,data in cases:
            shell(f'signals wave config {name} {rate} {opt}')
            shell('signals wave data '+data.hex())
            finished('wave')
        shell('signals mode modbus')
        shell('signals modbus config 1200')
        shell('signals modbus data '+(b'\x01\x03'+bytes(252)).hex())
        finished('modbus')
        print('PASS: all twenty-four PIO waveform protocols + Modbus RTU, single/repeat/program, '
              'USB-independent execution, stop, bounds, resource reclaim, mutation and CRC')
        print('Physical timing, edges and external protocol decoders remain unverified')
    finally:
        try:
            command(client.transport.dev,'signals mode none')
            command(client.transport.dev,'signals standalone off')
        finally:client.transport.close()


if __name__=='__main__':main()
