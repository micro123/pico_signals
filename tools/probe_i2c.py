#!/usr/bin/env python3
"""Repeat I2C writes for scope inspection, including expected no-target failures.

Writes to the selected address may affect a connected target. No target is
required for address/NACK inspection. Never treats a failed transfer as ACK.
"""

import argparse
import json
import os
from pathlib import Path
import re
import signal
import time

from update import connect
from wifi_setup import command


def fields(reply):
    return dict(re.findall(r"(?:^|\s)([a-z_]+)=([^\s]+)", reply))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--address', type=lambda value: int(value, 16), default=0x50)
    parser.add_argument('--hz', type=int, choices=[100000, 400000], default=100000)
    parser.add_argument('--data', default='0055aaff')
    parser.add_argument('--internal-pullups', action='store_true')
    parser.add_argument('--interval', type=float, default=0.5, help='Seconds after each result')
    parser.add_argument('--count', type=int, default=0, help='Number of attempts; zero keeps running')
    args = parser.parse_args()
    args.host = None
    try:
        payload = bytes.fromhex(args.data)
    except ValueError:
        parser.error('Expected hex byte pairs')
    if not 1 <= len(payload) <= 256 or not 0x08 <= args.address <= 0x77:
        parser.error('Expected 1..256 bytes and a 7-bit target address in 08..77')
    if not 0.05 <= args.interval <= 60 or args.count < 0:
        parser.error('Expected interval in 0.05..60 seconds and a nonnegative count')

    def interrupt(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGTERM, interrupt)
    client = connect(args)
    local = Path(__file__).resolve().parent.parent / 'local'
    session_file = local / 'generator-session.json'
    status_file = local / 'generator-status.json'

    def shell(text):
        return command(client.transport.dev, text)

    try:
        shell('')
        print(shell('signals mode i2c'), flush=True)
        reply = shell(f'signals i2c config {args.hz} {args.address:02x}')
        assert 'output=configured' in reply and 'mode=i2c' in reply, reply
        print(reply, flush=True)
        if args.internal_pullups:
            reply = shell('signals i2c pullups on')
            assert 'internal_pullups=on' in reply, reply
            print(reply, flush=True)
        reply = shell('signals i2c data ' + payload.hex())
        assert f'frame_bytes={len(payload)}' in reply, reply
        time.sleep(.01)
        reply = shell('signals i2c status')
        state = fields(reply)
        if state.get('sda_level') != '1' or state.get('scl_level') != '1':
            raise RuntimeError('Bus is not idle-high; check pull-ups and wiring: ' + reply)
        local.mkdir(parents=True, exist_ok=True)
        session_file.write_text(json.dumps({'pid': os.getpid(), 'port': client.transport.port,
                                            'protocol': 'i2c-probe', 'address': args.address,
                                            'hz': args.hz, 'script': str(Path(__file__).resolve())}) + '\n')
        completed = 0
        while args.count == 0 or completed < args.count:
            before = fields(shell('signals i2c status'))
            reply = shell('signals i2c send')
            assert 'accepted=send' in reply, reply
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                reply = shell('signals i2c status')
                result = fields(reply)
                if result.get('output') == 'configured':
                    break
                time.sleep(.01)
            else:
                raise RuntimeError('I2C attempt did not finish: ' + reply)
            assert int(result['attempts']) == int(before['attempts']) + 1, reply
            success = int(result['frames_sent']) - int(before['frames_sent'])
            assert success == (1 if result['error'] == '0' else 0), reply
            completed += 1
            text = f'attempt={completed} success={success} driver_error={result["error"]}'
            print(text, flush=True)
            status_file.write_text(json.dumps({'pid': os.getpid(), 'time': time.time(),
                                               'reply': reply, 'probe': text}) + '\n')
            if args.count == 0 or completed < args.count:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print('Stopping I2C probe', flush=True)
    finally:
        try:
            print(shell('signals mode none'), flush=True)
        finally:
            client.transport.close()
            session_file.unlink(missing_ok=True)
            status_file.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
