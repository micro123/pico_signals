#!/usr/bin/env python3
"""Check low-speed address diagnostics with scope probes only (no target).

Drives GP0/GP1 with internal weak pulls and GP2 as a trigger marker.
This verifies state/counters, not actual scope waveforms or timing.
"""

import argparse
import time

from update import SMPError, connect
from wifi_setup import command
from probe_i2c import fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    args = parser.parse_args()
    args.host = None
    client = connect(args)

    def shell(text, expected=None):
        reply = command(client.transport.dev, text)
        print(reply, flush=True)
        assert expected is None or expected in reply, (text, reply)
        return fields(reply)

    try:
        shell('')
        shell('signals mode i2c')
        shell('signals i2c config 100000 50')
        for invalid in ['1999 10', '20001 10', '5000 4', '5000 1001', '-1 10']:
            shell('signals i2c scope ' + invalid, 'Expected')
        shell('signals i2c pullups on', 'internal_pullups=on')
        shell('signals i2c data 0055aaff')
        initial = shell('signals counter set 0 2 le 1')
        shell('signals i2c scope 5000 10', 'accepted=scope')
        first = shell('signals counter status', 'output=running')
        assert first['backend'] == 'pio-address-scope' and first['scope_pio'] == '1', first
        resources = (first['scope_sm'], first['scope_dma'])
        assert 0 <= int(resources[0]) < 4 and 0 <= int(resources[1]) < 16, first
        time.sleep(.5)
        after = shell('signals counter status', 'output=running')
        assert int(after['scope_nacks']) > int(first['scope_nacks']), after
        assert after['scope_errors'] == '0' and after['scope_acks'] == '0', after
        assert after['frames_sent'] == initial['frames_sent'], after
        assert after['bytes_sent'] == initial['bytes_sent'], after
        assert after['next_data'] == '0055aaff', after
        for text in ['signals i2c pullups off', 'signals counter off',
                     'signals i2c config 400000 50']:
            shell(text, 'rejected')
        try:
            client.request(1, 5, {}, write=True)
        except SMPError as error:
            assert error.result.get('rc') == 10, error.result
        else:
            raise AssertionError('Image erase accepted during diagnostics')
        stopped = shell('signals i2c stop', 'output=configured')
        time.sleep(.1)
        assert shell('signals i2c status')['scope_nacks'] == stopped['scope_nacks']
        shell('signals i2c send', 'rejected')
        shell('signals i2c config 100000 50', 'backend=hardware-i2c')
        shell('signals i2c pullups on')
        shell('signals i2c send', 'accepted=send')
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            after = shell('signals i2c status')
            if after['output'] == 'configured':
                break
            time.sleep(.05)
        else:
            raise AssertionError('Restored hardware transfer did not finish')
        assert after['error'] != '0' and after['frames_sent'] == initial['frames_sent'], after
        shell('signals i2c scope 2000 5', 'accepted=scope')
        time.sleep(.2)
        shell('signals i2c status', 'scope_errors=0')
        client.transport.close()
        time.sleep(.3)
        client = connect(args)
        shell('')
        shell('signals i2c status', 'output=configured')
        # Repeated release/reclaim must not leak state machines, instruction
        # slots or DMA channels, including both frequency limits.
        for hz in [20000, 5000, 2000, 5000, 20000, 5000]:
            shell('signals mode i2c')
            shell('signals i2c config 100000 50')
            shell('signals i2c pullups on')
            shell(f'signals i2c scope {hz} 10', 'backend=pio-address-scope')
            state = shell('signals i2c status', 'output=running')
            assert (state['scope_sm'], state['scope_dma']) == resources, state
            assert state['scope_errors'] == '0' and int(state['scope_nacks']) > 0, state
            shell('signals i2c stop', 'output=configured')
        shell('signals mode none', 'mode=none')
        print('PASS: PIO/DMA resources, NACK repeat, data counters unchanged, stop/disconnect, '
              'hardware backend restore, frequency bounds and resource reclaim')
    finally:
        try:
            command(client.transport.dev, 'signals mode none')
        finally:
            client.transport.close()


if __name__ == '__main__':
    main()
