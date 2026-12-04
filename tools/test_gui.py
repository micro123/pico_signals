#!/usr/bin/env python3
"""Pure model and serial-session tests for the PyQt6 controller."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from signals_app.model import PROTOCOLS, SCHEMAS, default_document, presets, validate, simple_loop, single, parse_status, hexdump, describe_output
from signals_app.device import Device

class ModelTests(unittest.TestCase):
    def test_every_protocol_has_valid_default(self):
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                self.assertIn(protocol,SCHEMAS)
                self.assertEqual(validate(default_document(protocol))[0],protocol)
    def test_all_examples_compile(self):
        for path in presets():
            with self.subTest(example=path.name): validate(json.loads(path.read_text()))
    def test_status_prompt_without_newline(self):
        result=parse_status('output=running program=running\naccepted=program standalone=onsignals> ')
        self.assertEqual(result['standalone'],'on')
        self.assertEqual(result['output'],'running')
        self.assertEqual(parse_status('next_data=signals> ')['next_data'],'')
    def test_single_preserves_complex_draft(self):
        source=default_document('sent'); original=copy.deepcopy(source)
        result=single(source)
        self.assertEqual(result['steps'],[{'op':'send'}])
        self.assertEqual(source,original)
    def test_loop_signed_counter_and_bounds(self):
        source=default_document('uart'); source['counter']['step']=-1
        result=simple_loop(source,20)
        self.assertEqual(result['steps'],[{'op':'send'},{'op':'step'},{'op':'wait','ms':20},{'op':'jump','target':0,'count':0}])
        result['steps'][3]['target']=4
        with self.assertRaises(ValueError): validate(result)
    def test_live_payload_view(self):
        text=hexdump('0055aaff4142')
        self.assertIn('00 55 AA FF 41 42',text)
        self.assertIn('.U..AB',text)
        self.assertIn('Tick 3 µs',describe_output({'mode':'wave','protocol':'sent','rate':'3','option':'100'}))
    def test_malformed_documents(self):
        for source in [[],{}, {'protocol':'fake'}, {'protocol':'uart','config':None},
                       {'protocol':'uart','data':'GG','steps':[{'op':'send'}]},
                       {'protocol':'uart','data':'00','steps':[{'op':'step'}]}]:
            with self.subTest(source=source):
                with self.assertRaises(ValueError): validate(source)

class DeviceTests(unittest.TestCase):
    def test_status_uses_device_buffer(self):
        dev=Device()
        with patch.object(dev,'shell',side_effect=['output=running wifi_ipv4=none',
                'counter=on step=-1 next=0x000000ff next_data=ff0055aa']) as shell:
            result=dev.status()
        self.assertEqual(result['next_data'],'ff0055aa')
        self.assertEqual(result['step'],'-1')
        self.assertEqual(shell.call_args_list[-1].args[0],'signals program status')
    def test_bad_document_never_touches_device(self):
        dev=Device()
        with patch.object(dev,'shell') as shell:
            with self.assertRaises(ValueError): dev.deploy({'protocol':'bad'})
            shell.assert_not_called()
    def test_readback_mismatch_prevents_start_and_stops(self):
        dev=Device(); source=single(default_document('uart'))
        commands=[]
        def shell(text,*args,**kwargs):
            commands.append(text)
            return '0 wait 100' if text=='signals program list' else ''
        with patch.object(dev,'shell',side_effect=shell):
            with self.assertRaisesRegex(RuntimeError,'回读'): dev.deploy(source)
        self.assertNotIn('signals program run',commands)
        self.assertEqual(commands[-1],'signals program stop')
    def test_deploy_checks_readback_before_start(self):
        dev=Device(); source=single(default_document('uart')); commands=[]
        def shell(text,*args,**kwargs):
            commands.append(text)
            return '0 send\nprogram_steps=1' if text=='signals program list' else ''
        with patch.object(dev,'shell',side_effect=shell),patch.object(dev,'status',return_value={'output':'configured'}):
            dev.deploy(source)
        self.assertLess(commands.index('signals program list'),commands.index('signals program run'))
        self.assertLess(commands.index('signals program check'),commands.index('signals program run'))
    def test_open_only_queries_and_closes_on_identification_error(self):
        dev=Device()
        with patch('signals_app.device.SerialTransport') as transport,patch.object(dev,'shell',side_effect=['','firmware=other']):
            with self.assertRaises(RuntimeError): dev.open('/dev/mock')
            transport.return_value.close.assert_called_once()
        self.assertIsNone(dev.transport)

if __name__=='__main__': unittest.main()
