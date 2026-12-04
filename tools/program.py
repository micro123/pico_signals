#!/usr/bin/env python3
"""Download a JSON protocol flow to the MCU; no resident PC process is needed."""

import argparse
import json
from pathlib import Path

from update import connect
from wifi_setup import command

WAVE_PROTOCOLS = ('pwm', 'stepdir', 'encoder', 'i2s', 'manchester', 'dmanchester',
                  'nec', 'rc5', 'ws2812', 'i2c-write', 'onewire', 'can', 'lin', 'dmx', 'dshot',
                  'sent', 'ps2', 'microwire', 'smbus', 'sbus', 'crsf', 'hdlc', 'jtag', 'swd')


def flag(config, key, default=False):
    value = config.get(key, default)
    if type(value) is not bool:
        raise ValueError(key + ' must be a boolean')
    return value


def wave_settings(protocol, config):
    if protocol == 'pwm':
        return number(config.get('hz', 1000), 1, 100000), number(config.get('duty_permille', 500), 10, 990)
    if protocol in ('stepdir', 'encoder'):
        return number(config.get('hz', 1000), 1, 100000), number(config.get('direction', 0), 0, 1)
    if protocol == 'i2s':
        bits = number(config.get('bits', 16), 16, 32)
        if bits not in (16, 24, 32):
            raise ValueError('I2S bits must be 16, 24 or 32')
        return number(config.get('sample_rate', 48000), 8000, 48000), bits
    if protocol in ('manchester', 'dmanchester'):
        return number(config.get('bitrate', 10000), 100, 1000000), number(config.get('polarity', 0), 0, 1)
    if protocol in ('nec', 'rc5'):
        modulated = config.get('modulated', True)
        if type(modulated) is not bool:
            raise ValueError('modulated must be a boolean')
        return number(config.get('carrier_hz', 38000 if protocol == 'nec' else 36000), 30000, 60000), int(modulated)
    if protocol == 'ws2812':
        return 800000, number(config.get('reset_us', 300), 300, 1000)
    if protocol == 'i2c-write':
        if not flag(config, 'ignore_ack', True):
            raise ValueError('i2c-write is an ignore-ACK generator; use i2c for real ACK handling')
        address = number(config.get('address', 0x50), 8, 0x77)
        return number(config.get('hz', 5000), 2000, 100000), address | (int(flag(config, 'internal_pullups')) << 8)
    if protocol == 'onewire':
        if not flag(config, 'ignore_presence', True):
            raise ValueError('onewire only generates write slots; presence is not sampled')
        return 14285, int(flag(config, 'reset', True)) | (int(flag(config, 'internal_pullups')) << 1)
    if protocol == 'can':
        if not flag(config, 'ignore_ack', True):
            raise ValueError('can generates TXD only; ACK/arbitration are not sampled')
        return number(config.get('bitrate', 500000), 10000, 1000000), int(flag(config, 'extended'))
    if protocol == 'lin':
        return number(config.get('baud', 19200), 1000, 20000), int(flag(config, 'enhanced_checksum', True))
    if protocol == 'dmx':
        return 250000, number(config.get('channels', 512), 1, 512)
    if protocol == 'dshot':
        rate = number(config.get('bitrate', 600000), 150000, 600000)
        if rate not in (150000, 300000, 600000):
            raise ValueError('DShot bitrate must be 150000, 300000 or 600000')
        return rate, int(flag(config, 'telemetry'))
    if protocol == 'sent':
        pause = number(config.get('pause_ticks', 0), 0, 768)
        if pause and pause < 12:
            raise ValueError('SENT pause_ticks must be zero or 12..768')
        return number(config.get('tick_us', 3), 3, 90), pause
    if protocol == 'ps2':
        return number(config.get('hz', 12000), 10000, 16700), int(flag(config, 'internal_pullups'))
    if protocol == 'microwire':
        bits = number(config.get('word_bits', 16), 8, 16)
        if bits not in (8, 16):
            raise ValueError('Microwire word_bits must be 8 or 16')
        return number(config.get('hz', 100000), 10000, 1000000), (
            number(config.get('address_bits', 6), 6, 9) | (int(bits == 16) << 8))
    if protocol == 'smbus':
        if not flag(config, 'ignore_ack', True):
            raise ValueError('smbus generates writes with PEC, ignoring ACK')
        transaction = config.get('transaction', 'word')
        if transaction not in ('byte', 'word', 'block'):
            raise ValueError('SMBus transaction must be byte, word or block')
        option = number(config.get('address', 0x50), 8, 0x77)
        option |= int(flag(config, 'internal_pullups')) << 8
        option |= ('byte', 'word', 'block').index(transaction) << 9
        return number(config.get('hz', 5000), 2000, 100000), option
    if protocol == 'sbus':
        return 100000, int(flag(config, 'inverted', True))
    if protocol == 'crsf':
        return 420000, number(config.get('address', 0xc8), 0, 255) | (int(flag(config, 'channels', True)) << 8)
    if protocol == 'hdlc':
        encoding = config.get('encoding', 'nrz')
        if encoding not in ('nrz', 'nrzi'):
            raise ValueError('HDLC encoding must be nrz or nrzi')
        return number(config.get('bitrate', 100000), 100, 1000000), int(encoding == 'nrzi')
    if protocol == 'jtag':
        mode = config.get('mode', 'dr')
        if mode not in ('raw', 'ir', 'dr'):
            raise ValueError('JTAG mode must be raw, ir or dr')
        bits = number(config.get('bits', 0), 0, 2048)
        if mode == 'raw' and bits:
            raise ValueError('JTAG raw mode uses one TMS/TDI pair per byte')
        return number(config.get('hz', 100000), 1000, 1000000), ('raw', 'ir', 'dr').index(mode) | (bits << 8)
    if protocol == 'swd':
        mode = config.get('mode', 'write')
        if mode not in ('write', 'read', 'reset'):
            raise ValueError('SWD mode must be write, read or reset')
        if not flag(config, 'ignore_ack', True):
            raise ValueError('SWD only generates requests; ACK and read data are not sampled')
        option = ('write', 'read', 'reset').index(mode) | (int(flag(config, 'internal_pullups')) << 8)
        option |= int(flag(config, 'line_reset', True)) << 9
        option |= int(flag(config, 'swj_switch')) << 10
        return number(config.get('hz', 100000), 1000, 1000000), option
    raise ValueError('Unknown waveform protocol')


def check_wave_payload(protocol, config, data):
    """Mirror documented layout/range rules before touching the device."""
    rate, option = wave_settings(protocol, config)
    raw = bytes.fromhex(data)
    if protocol in ('pwm', 'stepdir', 'encoder'):
        if len(raw) != (8 if protocol == 'encoder' else 4):
            raise ValueError('PWM/STEP payload: LE32 count; encoder: LE32 cycles + LE32 cycles/revolution')
        count = int.from_bytes(raw[:4], 'little')
        if not 1 <= count <= min(4096, rate):
            raise ValueError('Pulse/cycle count must be 1..4096 and duration <=1 second')
        if protocol == 'encoder' and not 1 <= int.from_bytes(raw[4:], 'little') <= 4096:
            raise ValueError('Encoder cycles/revolution must be 1..4096')
    elif protocol == 'i2s' and len(raw) % (2 * (option // 8)):
        raise ValueError('I2S requires complete left/right sample pairs, big-endian')
    elif protocol in ('nec', 'rc5') and len(raw) != 2:
        raise ValueError('NEC requires address+command; RC5 requires a 14-bit big-endian frame')
    elif protocol == 'rc5' and raw[0] & 0xf0 != 0x30:
        raise ValueError('Basic RC5 requires two start bits: payload 3000..3fff')
    elif protocol == 'ws2812' and len(raw) % 3:
        raise ValueError('WS2812 requires complete GRB triplets')
    elif protocol in ('manchester', 'dmanchester') and len(raw) * 8 > rate:
        raise ValueError('Encoded payload must last <=1 second')
    elif protocol == 'can' and (not 4 <= len(raw) <= 12 or
                               int.from_bytes(raw[:4], 'big') > (0x1fffffff if option else 0x7ff)):
        raise ValueError('CAN requires BE32 identifier + 0..8 data bytes; ID must fit 11/29 bits')
    elif protocol == 'lin' and (len(raw) > 9 or raw[0] > 0x3d):
        raise ValueError('LIN requires ID 0..61 + optional 1..8 data bytes')
    elif protocol == 'dmx' and len(raw) > option + 1:
        raise ValueError('DMX requires start code + at most configured channels; unspecified channels become zero')
    elif protocol == 'dshot' and (len(raw) != 2 or int.from_bytes(raw, 'big') > 2047):
        raise ValueError('DShot requires BE16 command/value 0..2047, excluding telemetry and checksum')
    elif protocol == 'i2c-write' and (len(raw) + 1) * 9 + 4 > rate:
        raise ValueError('I2C write transaction must last <=1 second')
    elif protocol == 'sent' and (not 2 <= len(raw) <= 7 or max(raw) > 15):
        raise ValueError('SENT requires status nibble + 1..6 data nibbles, each in one byte 0..15')
    elif protocol == 'microwire':
        if len(raw) < 3 or raw[0] > 3:
            raise ValueError('Microwire requires opcode + BE16 address + optional word')
        address = int.from_bytes(raw[1:3], 'big');bits = option & 15
        writing = raw[0] == 1 or (raw[0] == 0 and address >> (bits-2) == 1)
        if address >= 1 << bits or len(raw) != 3 + ((2 if option & 256 else 1) if writing else 0):
            raise ValueError('Microwire address/word must fit the configured widths and operation')
    elif protocol == 'smbus':
        transaction = option >> 9
        if ((transaction == 0 and len(raw) != 2) or (transaction == 1 and len(raw) != 3) or
                (transaction == 2 and (not 3 <= len(raw) <= 34 or not 1 <= raw[1] <= 32 or raw[1] != len(raw)-2))):
            raise ValueError('SMBus body: command+byte, command+LE16 word, or command+count+1..32 bytes')
    elif protocol == 'sbus' or (protocol == 'crsf' and option & 256):
        if len(raw) != (33 if protocol == 'sbus' else 32):
            raise ValueError('Expected 16 LE16 channels, plus a flags byte for SBUS')
        if any(raw[i*2+1] > 7 for i in range(16)) or (protocol == 'sbus' and raw[32] > 15):
            raise ValueError('Channel values must be 0..2047 and SBUS flags 0..15')
    elif protocol == 'crsf' and len(raw) > 61:
        raise ValueError('Raw CRSF requires type+payload, 1..61 bytes, excluding address/length/CRC')
    elif protocol == 'hdlc' and ((len(raw)+2)*8*6+4)//5+18 > rate:
        raise ValueError('Worst-case stuffed HDLC transaction must last <=1 second')
    elif protocol == 'jtag':
        mode=option&3;bits=option>>8
        if mode == 0 and max(raw)>3:
            raise ValueError('JTAG raw pairs: bit0=TMS, bit1=TDI; each byte 0..3')
        if mode and bits and ((bits+7)//8 != len(raw) or (bits%8 and raw[-1] >= 1<<(bits%8))):
            raise ValueError('JTAG payload must fit bit count, LSB-first, with unused high bits zero')
        if (bits or (len(raw)*8 if mode else len(raw)))+14 > rate:
            raise ValueError('JTAG transaction must last <=1 second')
    elif protocol == 'swd' and (len(raw) != (5 if option&3 == 0 else 1) or raw[0] > (0 if option&3 == 2 else 7)):
        raise ValueError('SWD: descriptor 0..7 + LE32 value for write, descriptor for read, 00 for reset')


def number(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f'Expected integer {minimum}..{maximum}, got {value!r}')
    return value


def payload(value):
    data = bytes.fromhex(value)
    if not 1 <= len(data) <= 256:
        raise ValueError('Expected 1..256 payload bytes')
    return data.hex()


def compile_flow(source):
    """Validate the external document and produce canonical shell commands."""
    protocol = source['protocol']
    config = source.get('config', {})
    commands = []
    if protocol == 'uart':
        baud = number(config.get('baud', 115200), 1200, 1000000)
        commands.append(f'signals uart config {baud} 8 N 1')
    elif protocol == 'spi':
        hz = number(config.get('hz', 100000), 10000, 8000000)
        mode = number(config.get('mode', 0), 0, 3)
        commands.append(f'signals spi config {hz} {mode}')
    elif protocol in WAVE_PROTOCOLS:
        rate, option = wave_settings(protocol, config)
        commands.append(f'signals wave config {protocol} {rate} {option}')
    elif protocol == 'modbus':
        baud = number(config.get('baud', 19200), 1200, 115200)
        commands.append(f'signals modbus config {baud}')
    elif protocol in ('i2c', 'i2c-scope'):
        address = number(config.get('address', 0x50), 0x08, 0x77)
        hz = number(config.get('hz', 100000), 100000, 400000)
        if hz not in (100000, 400000):
            raise ValueError('Hardware I2C supports 100000 or 400000 Hz')
        commands.append(f'signals i2c config {hz} {address:02x}')
        internal_pullups = config.get('internal_pullups', False)
        if type(internal_pullups) is not bool:
            raise ValueError('internal_pullups must be a boolean')
        if internal_pullups:
            commands.append('signals i2c pullups on')
        if protocol == 'i2c-scope':
            scope_hz = number(config.get('scope_hz', 5000), 2000, 20000)
            # Existing scope command prepares the diagnostic backend and starts
            # it. Stop immediately, retaining the backend for program SEND.
            commands.extend([f'signals i2c scope {scope_hz} 10', 'signals i2c stop'])
    else:
        raise ValueError('Unknown protocol: ' + str(protocol))
    frame = None
    if protocol != 'i2c-scope':
        frame = payload(source['data'])
        if protocol in WAVE_PROTOCOLS:
            check_wave_payload(protocol, config, frame)
        elif protocol == 'modbus':
            raw = bytes.fromhex(frame)
            if not 2 <= len(raw) <= 254 or raw[0] > 247 or raw[1] == 0:
                raise ValueError('Modbus body: address 0..247 + nonzero function + PDU, 2..254 bytes, CRC excluded')
        commands.append(f"signals {'wave' if protocol in WAVE_PROTOCOLS else protocol} data {frame}")
    counter = source.get('counter')
    if counter is not None:
        if frame is None:
            raise ValueError('I2C address diagnostics do not modify a payload')
        offset = number(counter['offset'], 0, 255)
        width = number(counter['width'], 1, 4)
        step = number(counter['step'], -(1 << 31), (1 << 31) - 1)
        order = counter.get('order', 'le')
        if not step or order not in ('le', 'be') or offset + width > len(frame) // 2:
            raise ValueError('Counter must fit payload; order le/be, step nonzero')
        commands.append(f'signals counter set {offset} {width} {order} {step}')
    steps = source['steps']
    if not isinstance(steps, list) or not 1 <= len(steps) <= 64:
        raise ValueError('Expected 1..64 instructions')
    instructions = []
    for instruction in steps:
        op = instruction['op']
        if op == 'send':
            text = 'send'
        elif op == 'wait':
            text = f"wait {number(instruction['ms'], 0, 60000)}"
        elif op == 'step':
            if counter is None:
                raise ValueError('STEP requires a counter configuration')
            text = 'step'
        elif op == 'jump':
            target = number(instruction['target'], 0, len(steps) - 1)
            count = number(instruction['count'], 0, 65535)
            text = f'jump {target} {count}'
        elif op == 'data':
            data = payload(instruction['hex'])
            if frame is None or len(data) != len(frame):
                raise ValueError('DATA must match configured frame length')
            if protocol in WAVE_PROTOCOLS:
                check_wave_payload(protocol, config, data)
            elif protocol == 'modbus':
                raw = bytes.fromhex(data)
                if raw[0] > 247 or raw[1] == 0:
                    raise ValueError('Invalid Modbus address/function')
            text = 'data ' + data
        else:
            raise ValueError(f'Unknown instruction {op!r}')
        instructions.append(text)
    return protocol, commands, instructions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('action', choices=['load', 'run', 'status', 'stop'])
    parser.add_argument('file', nargs='?', type=Path)
    args = parser.parse_args()
    args.host = None
    compiled = None
    if args.action in ('load', 'run'):
        if args.file is None:
            parser.error('load/run requires a JSON file')
        # Validate the whole document before stopping or modifying the device.
        try:
            compiled = compile_flow(json.loads(args.file.read_text()))
        except (KeyError, TypeError, ValueError) as error:
            parser.error(str(error))
    client = connect(args)

    def shell(text, expected=None):
        reply = command(client.transport.dev, text)
        print(reply, flush=True)
        if expected is not None and expected not in reply:
            raise RuntimeError('Command rejected: ' + text)
        if any(word in reply for word in ('rejected:', 'Expected:', 'Unknown command', 'Subcommands:')):
            raise RuntimeError('Command rejected: ' + text)
        return reply

    try:
        shell('')
        shell('signals info', 'program_max=64')
        if compiled is None:
            shell('signals program ' + args.action)
            return
        protocol, configuration, instructions = compiled
        mode = 'wave' if protocol in WAVE_PROTOCOLS else 'i2c' if protocol == 'i2c-scope' else protocol
        shell('signals mode ' + mode)
        for text in configuration:
            shell(text)
        shell('signals program clear', 'program=empty')
        for index, text in enumerate(instructions):
            shell('signals program add ' + text, f'program_steps={index + 1}')
        listing = shell('signals program list')
        for index, text in enumerate(instructions):
            if f'{index} {text}' not in listing.splitlines():
                raise RuntimeError(f'Instruction {index} readback mismatch')
        shell('signals program check', 'program_check=ok')
        if args.action == 'run':
            shell('signals program run', 'accepted=program')
            print('MCU program started; closing control port and exiting', flush=True)
        else:
            print('Program downloaded and checked; not started', flush=True)
    except BaseException:
        if compiled is not None:
            command(client.transport.dev, 'signals program stop')
        raise
    finally:
        client.transport.close()


if __name__ == '__main__':
    main()
