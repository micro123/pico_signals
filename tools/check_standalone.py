#!/usr/bin/env python3
"""Check board-driven UART/SPI/I2C scope loops across USB control disconnects.

Drives GP0..GP3. Checks state/counters, not physical bytes or timing.
"""

import argparse
import time

from probe_i2c import fields
from update import SMPError, connect
from wifi_setup import command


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

    def reconnect():
        nonlocal client
        client.transport.close()
        time.sleep(.7)
        client = connect(args)
        shell('')

    try:
        shell('')
        shell('signals mode none')
        shell('signals standalone invalid', 'Expected:')
        for protocol in ['uart', 'spi', 'i2c']:
            shell('signals mode ' + protocol)
            settings = {'uart': '115200 8 N 1', 'spi': '100000 0',
                        'i2c': '100000 50'}[protocol]
            shell(f'signals {protocol} config {settings}', 'output=configured')
            if protocol == 'i2c':
                shell('signals i2c pullups on')
                start = 'signals i2c scope 5000 10'
                count = 'scope_nacks'
            else:
                shell(f'signals {protocol} data 0000aa55')
                shell('signals counter set 0 2 le 1')
                start = f'signals {protocol} loop 20'
                count = 'frames_sent'
            shell('signals standalone off', 'standalone=off')
            shell(start, 'accepted=')
            reconnect()
            first = shell('signals status', 'output=configured')
            time.sleep(.1)
            assert shell('signals status')[count] == first[count]
            shell('signals standalone on', 'standalone=on')
            shell(start, 'accepted=')
            first = shell('signals counter status', 'output=running')
            shell('signals standalone off', 'rejected')
            reconnect()
            after = shell('signals counter status', 'output=running')
            assert after['standalone'] == 'on', after
            assert int(after[count]) > int(first[count]), after
            if protocol == 'i2c':
                assert after['scope_errors'] == '0' and after['scope_acks'] == '0', after
                assert after['frames_sent'] == first['frames_sent'], after
            else:
                assert after['next_data'] != first['next_data'], after
                assert after['error'] == '0', after
            for group, identifier in [(1, 5), (0, 5)]:
                try:
                    client.request(group, identifier, {}, write=True)
                except SMPError as error:
                    assert error.result.get('rc') == 10, error.result
                else:
                    raise AssertionError('Management write/reset accepted during standalone')
            stopped = shell(f'signals {protocol} stop', 'output=configured')
            time.sleep(.1)
            assert shell('signals status')[count] == stopped[count]
            shell('signals mode none', 'mode=none')
        # Stop must wake a long inter-frame wait even without a USB keeper.
        shell('signals mode uart')
        shell('signals uart config 115200 8 N 1')
        shell('signals uart data 55')
        shell('signals uart loop 60000', 'accepted=loop')
        reconnect()
        shell('signals status', 'output=running')
        started = time.monotonic()
        shell('signals uart stop', 'output=configured')
        assert time.monotonic() - started < 2
        print('PASS: default disconnect-stop, standalone UART/SPI/I2C scope, reconnect-stop, '
              'counter progression, management exclusion and long-gap stop')
    finally:
        try:
            shell('signals mode none')
            shell('signals standalone off')
        finally:
            client.transport.close()


if __name__ == '__main__':
    main()
