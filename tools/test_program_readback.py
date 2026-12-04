#!/usr/bin/env python3
"""Reverse actual firmware status/list formats without touching hardware."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from signals_app.model import PROTOCOLS,default_document,presets,validate
from signals_app.readback import document_from_device
from signals_app.device import Device
from program import WAVE_PROTOCOLS,wave_settings


def firmware_reply(source):
    protocol,_,instructions=validate(source);config=source['config']
    mode='wave' if protocol in WAVE_PROTOCOLS else 'i2c' if protocol=='i2c-scope' else protocol
    state={'mode':mode,'output':'running','program':'running','program_pc':'2',
           'program_steps':str(len(instructions)),'next_data':source.get('data',''),
           'frame_bytes':str(len(bytes.fromhex(source.get('data','')))),'counter':'off'}
    if mode=='wave':
        rate,option=wave_settings(protocol,config)
        state.update(protocol=protocol,rate=str(rate),option=str(option))
    elif mode in ('uart','modbus'):state.update(baud=str(config['baud']),bits='8',parity='N',stop='1')
    elif mode=='spi':state.update(hz=str(config['hz']),spi_mode=str(config['mode']))
    elif mode=='i2c':
        state.update(hz=str(config.get('hz',100000)),address=f"0x{config.get('address',80):02x}",
                     internal_pullups='on' if config.get('internal_pullups') else 'off',
                     backend='pio-address-scope' if protocol=='i2c-scope' else 'hardware-i2c',
                     scope_hz=str(config.get('scope_hz',0)))
    if source.get('counter'):
        state.update({key:str(value) for key,value in source['counter'].items()});state['counter']='on'
    listing='signals program list\n'+'\n'.join(f'{i} {text}' for i,text in enumerate(instructions))
    listing+=f'\nprogram_steps={len(instructions)}signals> '
    return state,listing


class ReadbackTests(unittest.TestCase):
    def assert_roundtrip(self,source):
        state,listing=firmware_reply(source)
        result=document_from_device(state,listing)
        self.assertEqual(validate(result),validate(source))
        return result

    def test_all_defaults_and_examples(self):
        for source in ([default_document(p) for p in PROTOCOLS]+
                       [json.loads(path.read_text()) for path in presets()]):
            with self.subTest(protocol=source['protocol']):self.assert_roundtrip(source)

    def test_wave_alternate_options(self):
        cases=[('smbus',{'transaction':'byte'},'10ff'),('smbus',{'transaction':'block'},'1002aabb'),
               ('jtag',{'mode':'raw','bits':0},'00010203'),('jtag',{'mode':'dr','bits':9},'ff01'),
               ('swd',{'mode':'read','line_reset':False,'swj_switch':True,'internal_pullups':True},'03'),
               ('swd',{'mode':'reset'},'00'),('microwire',{'address_bits':9,'word_bits':8},'01000155'),
               ('crsf',{'channels':False,'address':238},'161122'),('i2s',{'bits':24},'000001000002'),
               ('i2s',{'bits':32},'0000000100000002')]
        for protocol,config,data in cases:
            source=default_document(protocol);source['config'].update(config)
            source['data']=data;source.pop('counter',None);source['steps']=[{'op':'send'}]
            with self.subTest(protocol=protocol,config=config):self.assert_roundtrip(source)
        for protocol in WAVE_PROTOCOLS:
            source=default_document(protocol);source.pop('counter',None);source['steps']=[{'op':'send'}]
            for key,value in source['config'].items():
                if type(value) is bool and not key.startswith('ignore_'):
                    flipped=copy.deepcopy(source);flipped['config'][key]=not value
                    with self.subTest(protocol=protocol,key=key):self.assert_roundtrip(flipped)

    def test_current_payload_and_signed_counter(self):
        source=default_document('uart');source['counter'].update(width=4,step=-2147483648,order='be')
        state,listing=firmware_reply(source);state['next_data']='12345678'
        result=document_from_device(state,listing)
        self.assertEqual(result['data'],'12345678')
        self.assertEqual(result['counter'],source['counter'])
        self.assertNotIn('program_pc',result)

    def test_full_table_and_data_instruction(self):
        source=default_document('uart');source['data']='aa'*256;source.pop('counter',None)
        source['steps']=[{'op':'data','hex':'55'*256} for _ in range(62)]
        source['steps'] += [{'op':'send'},{'op':'jump','target':0,'count':65535}]
        self.assert_roundtrip(source)

    def test_corrupt_or_unrepresentable_readback(self):
        source=default_document('uart');state,listing=firmware_reply(source)
        bad=[(dict(state,mode='none'),listing),(state,'program_steps=0'),
             (dict(state,program_steps='0'),'program_steps=0'),
             (dict(state,parity='E'),listing),(dict(state,bits='7'),listing),
             (dict(state,frame_bytes='255'),listing),(dict(state,next_data='xx'),listing),
             (dict(state,order='bad'),listing),(state,listing.replace('0 send','1 send')),
             (state,listing.replace('0 send','0 bad')),(state,listing.replace('0 send','0 send extra')),
             (state,listing.replace('0 send\n',''))]
        missing=dict(state);missing.pop('baud');bad.append((missing,listing))
        wave,wave_listing=firmware_reply(default_document('swd'))
        bad.extend([(dict(wave,option='3'),wave_listing),(dict(wave,option='4096'),wave_listing)])
        for status,table in bad:
            with self.subTest(status=status,table=table):
                with self.assertRaises(ValueError):document_from_device(status,table)

    def test_device_reads_only_and_does_not_stop_output(self):
        state,listing=firmware_reply(default_document('i2c-write'));dev=Device()
        with patch.object(dev,'shell',return_value=listing) as shell,patch.object(dev,'status',return_value=state):
            source,result=dev.read_program()
        shell.assert_called_once_with('signals program list','program_steps=')
        self.assertEqual(result,state);self.assertEqual(source['protocol'],'i2c-write')


if __name__=='__main__':unittest.main()
