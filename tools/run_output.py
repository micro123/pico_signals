#!/usr/bin/env python3
"""Run UART, SPI or a diagnostic I2C address pattern.

Normally USB stays open; Ctrl-C/SIGTERM stops and releases pins.
With --standalone, configure once and exit while the board continues output.
"""

import argparse
import json
import os
from pathlib import Path
import signal
import time

from update import connect
from wifi_setup import command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('protocol', choices=['uart', 'spi', 'i2c-scope'])
    parser.add_argument('--port')
    parser.add_argument('--standalone', action='store_true',
                        help='Leave the board running and exit; reset clears configuration')
    parser.add_argument('--data', default='0000aa55', help='Contiguous hex byte pairs')
    parser.add_argument('--gap-ms', type=int, default=100)
    parser.add_argument('--baud', type=int, default=115200, help='UART 8N1 baud rate')
    parser.add_argument('--hz', type=int, default=100000, help='SPI clock request')
    parser.add_argument('--spi-mode', type=int, choices=range(4), default=0)
    parser.add_argument('--address', type=lambda value: int(value, 16), default=0x50)
    parser.add_argument('--scope-hz', type=int, default=5000)
    parser.add_argument('--internal-pullups', action='store_true')
    parser.add_argument('--counter-step', type=int, help='Enable a signed step per successful frame')
    parser.add_argument('--counter-offset', type=int, default=0)
    parser.add_argument('--counter-width', type=int, default=2)
    parser.add_argument('--counter-order', choices=['le', 'be'], default='le')
    args = parser.parse_args()
    args.host = None
    # Validate command text before passing it to a shell, then canonicalise it.
    try:
        data = bytes.fromhex(args.data)
    except ValueError:
        parser.error('--data must contain hex byte pairs')
    if not 1 <= len(data) <= 256 or not 0 <= args.gap_ms <= 60000:
        parser.error('Expected 1..256 payload bytes and gap-ms in 0..60000')
    if args.protocol == 'i2c-scope' and (
        not 2000 <= args.scope_hz <= 20000 or not 5 <= args.gap_ms <= 1000 or
        not 0x08 <= args.address <= 0x77 or args.counter_step is not None
    ):
        parser.error('I2C scope: 2000..20000 Hz, gap 5..1000 ms, address 08..77, no payload counter')
    if args.counter_step is not None and (
        not -(1 << 31) <= args.counter_step < (1 << 31) or args.counter_step == 0 or
        not 1 <= args.counter_width <= 4 or args.counter_offset < 0 or
        args.counter_offset + args.counter_width > len(data)
    ):
        parser.error('Counter must fit the payload, width 1..4, step nonzero int32')

    def interrupt(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    client = connect(args)
    record = Path(__file__).resolve().parent.parent / 'local/generator-session.json'
    status_file = record.with_name('generator-status.json')
    detached = False

    def shell(text, expected=None):
        reply = command(client.transport.dev, text)
        print(reply, flush=True)
        if expected is not None and expected not in reply:
            raise RuntimeError('Command rejected: ' + text)
        return reply

    try:
        shell('')
        shell('signals mode none', 'mode=none')
        shell('signals standalone ' + ('on' if args.standalone else 'off'),
              'standalone=' + ('on' if args.standalone else 'off'))
        if args.protocol == 'i2c-scope':
            shell('signals mode i2c', 'mode=i2c')
            shell(f'signals i2c config 100000 {args.address:02x}', 'output=configured')
            if args.internal_pullups:
                shell('signals i2c pullups on', 'internal_pullups=on')
            shell(f'signals i2c scope {args.scope_hz} {args.gap_ms}', 'accepted=scope')
        else:
            shell('signals mode ' + args.protocol, 'mode=' + args.protocol)
            settings = f'{args.baud} 8 N 1' if args.protocol == 'uart' else f'{args.hz} {args.spi_mode}'
            shell(f'signals {args.protocol} config {settings}', 'output=configured')
            shell(f'signals {args.protocol} data {data.hex()}', f'frame_bytes={len(data)}')
            if args.counter_step is not None:
                shell(f'signals counter set {args.counter_offset} {args.counter_width} '
                      f'{args.counter_order} {args.counter_step}', 'counter=on')
            shell(f'signals {args.protocol} loop {args.gap_ms}', 'accepted=loop')
        time.sleep(0.2)
        shell('signals status', 'output=running')
        if args.standalone:
            print('STANDALONE: closing USB control; board continues until stop, error or reset',
                  flush=True)
            detached = True
            return
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps({'pid': os.getpid(), 'port': client.transport.port,
                                      'protocol': args.protocol, 'data': data.hex(),
                                      'gap_ms': args.gap_ms, 'counter_step': args.counter_step,
                                      'script': str(Path(__file__).resolve())}) + '\n')
        print('RUNNING: USB control kept open; Ctrl-C/SIGTERM stops and releases pins', flush=True)
        while True:
            time.sleep(2)
            reply = command(client.transport.dev, 'signals status')
            healthy = 'scope_errors=0' in reply if args.protocol == 'i2c-scope' else ' error=0' in reply
            if 'output=running' not in reply or not healthy:
                raise RuntimeError('Output stopped or failed: ' + reply)
            status_file.write_text(json.dumps({'pid': os.getpid(), 'time': time.time(),
                                               'reply': reply}) + '\n')
    except KeyboardInterrupt:
        print('Stopping output', flush=True)
    finally:
        try:
            if not detached:
                shell('signals mode none', 'mode=none')
        finally:
            client.transport.close()
            if record.exists():
                record.unlink()
            if status_file.exists():
                status_file.unlink()


if __name__ == '__main__':
    main()
