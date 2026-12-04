#!/usr/bin/env python3
"""Exercise the MCU protocol program on hardware; drives GP0..GP3.

Checks state, instruction counts and payloads, not pin-level timing/bytes.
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

    def load(instructions, valid=True):
        shell('signals program clear', 'program=empty')
        for index, instruction in enumerate(instructions):
            shell('signals program add ' + instruction, f'program_steps={index + 1}')
        shell('signals program check', 'program_check=ok' if valid else 'rejected')

    def completed():
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            result = shell('signals program status')
            if result['program'] == 'done' and result['output'] == 'configured':
                return result
            assert result['program'] != 'error', result
            time.sleep(.02)
        raise AssertionError('Program did not finish')

    def reconnect():
        nonlocal client
        client.transport.close()
        time.sleep(.6)
        client = connect(args)
        shell('')

    try:
        shell('')
        shell('signals info', 'program_max=64')
        shell('signals mode uart')
        shell('signals uart config 115200 8 N 1')
        shell('signals uart data feffaa55')
        shell('signals program run', 'rejected')
        load(['jump 1 0'], valid=False)
        load(['step'], valid=False)
        load(['data 00'], valid=False)
        for invalid in ['wait -1', 'wait 60001', 'jump 64 0', 'jump 0 65536',
                        'jump 0 -1', 'data gg', 'send extra']:
            shell('signals program add ' + invalid, 'Expected:')
        shell('signals counter set 0 1 le 1')
        load(['send', 'step', 'wait 5', 'jump 0 9'])
        before = shell('signals program status')
        shell('signals program run', 'accepted=program')
        after = completed()
        assert int(after['frames_sent']) - int(before['frames_sent']) == 10, after
        assert after['next_data'] == '08ffaa55' and after['program_executed'] == '40', after
        # Restart resets PC/repetition state, while retaining current payload.
        shell('signals program run', 'accepted=program')
        after = completed()
        assert int(after['frames_sent']) - int(before['frames_sent']) == 20, after
        assert after['next_data'] == '12ffaa55' and after['program_executed'] == '40', after
        shell('signals uart data 0000aa55')
        shell('signals counter set 0 2 le -1')
        load(['send', 'step', 'jump 0 9'])
        shell('signals program run')
        assert completed()['next_data'] == 'f6ffaa55'
        load(['data 55aa55aa', 'send', 'data aa55aa55', 'send'])
        before = shell('signals program status')
        shell('signals program run')
        after = completed()
        assert int(after['frames_sent']) - int(before['frames_sent']) == 2, after
        assert after['next_data'] == 'aa55aa55', after  # SEND did not auto-STEP.
        load(['send', 'step', 'wait 20', 'jump 0 0'])
        shell('signals program run')
        before = shell('signals program status', 'program=running')
        for text in ['signals program clear', 'signals program add send',
                     'signals program run', 'signals counter off']:
            shell(text, 'rejected')
        for group, identifier in [(1, 5), (0, 5)]:
            try:
                client.request(group, identifier, {}, write=True)
            except SMPError as error:
                assert error.result.get('rc') == 10, error.result
            else:
                raise AssertionError('Management write/reset accepted during program')
        reconnect()
        after = shell('signals program status', 'program=running')
        assert int(after['frames_sent']) > int(before['frames_sent']), after
        assert after['standalone'] == 'on', after
        stopped = shell('signals program stop', 'program=stopped')
        time.sleep(.1)
        assert shell('signals program status')['frames_sent'] == stopped['frames_sent']
        # Long waits and instruction-only infinite loops must remain stoppable.
        for instructions in [['wait 60000'], ['jump 0 0']]:
            load(instructions)
            shell('signals program run')
            reconnect()
            shell('signals program status', 'program=running')
            started = time.monotonic()
            shell('signals program stop', 'program=stopped')
            assert time.monotonic() - started < 2
        load(['wait 0'] * 64)
        shell('signals program add send', 'rejected')
        shell('signals counter off')
        shell('signals uart config 9600 7 N 1', 'bits=7')
        load(['send'], valid=False)  # Existing high-bit payload is invalid at 7 bits.
        shell('signals uart data 0055')
        load(['data 0080', 'send'], valid=False)
        shell('signals mode spi', 'program=empty')
        shell('signals spi config 100000 0')
        shell('signals spi data 0000aa55')
        shell('signals counter set 0 2 be 1')
        load(['send', 'step', 'wait 10', 'jump 0 2'])
        before = shell('signals program status')
        shell('signals program run')
        after = completed()
        assert int(after['frames_sent']) - int(before['frames_sent']) == 3, after
        assert after['next_data'] == '0003aa55', after
        shell('signals mode i2c')
        shell('signals i2c config 100000 50')
        shell('signals i2c pullups on')
        shell('signals i2c scope 5000 10')
        shell('signals i2c stop')
        load(['send', 'wait 10', 'jump 0 0'])
        shell('signals program run')
        before = shell('signals program status', 'program=running')
        reconnect()
        after = shell('signals program status', 'program=running')
        assert int(after['scope_nacks']) > int(before['scope_nacks']), after
        assert after['scope_errors'] == '0', after
        assert after['frames_sent'] == before['frames_sent'], after
        shell('signals program stop', 'program=stopped')
        print('PASS: finite/restarted/nested-core loops, DATA, explicit increment/decrement, '
              'USB-independent execution, stop, program bounds, UART7, SPI, '
              'I2C NACK diagnostics and management exclusion')
    finally:
        try:
            shell('signals mode none')
            shell('signals standalone off')
        finally:
            client.transport.close()


if __name__ == '__main__':
    main()
