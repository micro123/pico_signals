"""Reconstruct an editable document from the firmware's read-only queries."""
import re

from .model import WAVE_PROTOCOLS, parse_status, validate
from program import wave_settings


def instructions_from_listing(reply, expected):
    count=int(parse_status(reply)['program_steps'])
    if count!=expected or not 0<=count<=64:
        raise ValueError('板端指令数量不一致，请重新读取')
    steps=[]
    for line in reply.replace('signals>','').splitlines():
        if not re.match(r'^\s*\d',line):continue
        fields=line.split()
        if len(fields)<2 or fields[0]!=str(len(steps)):
            raise ValueError('板端指令索引不连续')
        op=fields[1];args=fields[2:];row={'op':op}
        if op in ('send','step') and not args:pass
        elif op=='wait' and len(args)==1:row['ms']=int(args[0])
        elif op=='jump' and len(args)==2:row.update(target=int(args[0]),count=int(args[1]))
        elif op=='data' and len(args)==1:row['hex']=args[0]
        else:raise ValueError('无法识别板端指令：'+line)
        steps.append(row)
    if len(steps)!=count:raise ValueError('板端指令表不完整，请重新读取')
    if not steps:raise ValueError('板端指令表为空，尚无可读取的发送流程')
    return steps


def wave_config(protocol, rate, option):
    if protocol=='pwm':config={'hz':rate,'duty_permille':option}
    elif protocol in ('stepdir','encoder'):config={'hz':rate,'direction':option}
    elif protocol=='i2s':config={'sample_rate':rate,'bits':option}
    elif protocol in ('manchester','dmanchester'):config={'bitrate':rate,'polarity':option}
    elif protocol in ('nec','rc5'):config={'carrier_hz':rate,'modulated':bool(option)}
    elif protocol=='ws2812':config={'reset_us':option}
    elif protocol in ('i2c-write','smbus'):
        config={'hz':rate,'address':option&127,'internal_pullups':bool(option&256)}
        if protocol=='smbus':config['transaction']=('byte','word','block')[option>>9]
    elif protocol=='onewire':config={'reset':bool(option&1),'internal_pullups':bool(option&2)}
    elif protocol=='can':config={'bitrate':rate,'extended':bool(option)}
    elif protocol=='lin':config={'baud':rate,'enhanced_checksum':bool(option)}
    elif protocol=='dmx':config={'channels':option}
    elif protocol=='dshot':config={'bitrate':rate,'telemetry':bool(option)}
    elif protocol=='sent':config={'tick_us':rate,'pause_ticks':option}
    elif protocol=='ps2':config={'hz':rate,'internal_pullups':bool(option)}
    elif protocol=='microwire':config={'hz':rate,'address_bits':option&15,'word_bits':16 if option&256 else 8}
    elif protocol=='sbus':config={'inverted':bool(option)}
    elif protocol=='crsf':config={'address':option&255,'channels':bool(option&256)}
    elif protocol=='hdlc':config={'bitrate':rate,'encoding':('nrz','nrzi')[option]}
    elif protocol=='jtag':config={'hz':rate,'mode':('raw','ir','dr')[option&3],'bits':option>>8}
    elif protocol=='swd':
        config={'hz':rate,'mode':('write','read','reset')[option&3],
                'internal_pullups':bool(option&256),'line_reset':bool(option&512),'swj_switch':bool(option&1024)}
    else:raise ValueError('未知板端协议：'+protocol)
    if wave_settings(protocol,config)!=(rate,option):
        raise ValueError('板端协议参数无法无损转换到当前编辑器')
    return config


def document_from_device(state, listing):
    """Use the current payload, never guess an original counter seed or PC."""
    try:
        mode=state['mode'];protocol=state.get('protocol',mode)
        if mode=='none' or state.get('output')=='idle':
            raise ValueError('板端未配置输出协议')
        if mode=='wave':
            if protocol not in WAVE_PROTOCOLS:raise ValueError('未知板端协议：'+protocol)
            config=wave_config(protocol,int(state['rate']),int(state['option']))
        elif mode in ('uart','modbus'):
            protocol=mode;config={'baud':int(state['baud'])}
            if mode=='uart' and (state['bits'],state['parity'],state['stop'])!=('8','N','1'):
                raise ValueError('当前编辑器仅支持 UART 8N1，不能无损载入板端格式')
        elif mode=='spi':protocol=mode;config={'hz':int(state['hz']),'mode':int(state['spi_mode'])}
        elif mode=='i2c':
            protocol='i2c-scope' if state['backend']=='pio-address-scope' else 'i2c'
            config={'hz':int(state['hz']),'address':int(state['address'],16),
                    'internal_pullups':state['internal_pullups']=='on'}
            if protocol=='i2c-scope':config['scope_hz']=int(state['scope_hz'])
        else:raise ValueError('未知板端模式：'+mode)
        source={'protocol':protocol,'config':config,
                'steps':instructions_from_listing(listing,int(state['program_steps']))}
        if protocol!='i2c-scope':
            source['data']=state['next_data']
            if len(bytes.fromhex(source['data']))!=int(state['frame_bytes']):
                raise ValueError('板端载荷长度不一致，请重新读取')
            if state['counter']=='on':
                source['counter']={key:int(state[key]) for key in ('offset','width','step')}
                source['counter']['order']=state['order']
            elif state['counter']!='off':raise ValueError('无法识别板端计数器状态')
        validate(source)
        return source
    except (KeyError,IndexError,TypeError) as error:
        raise ValueError('板端回读字段缺失或不受当前编辑器支持：'+str(error)) from error
