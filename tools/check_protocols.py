#!/usr/bin/env python3
"""Check protocol switching and payload counters on hardware; drives GP0..GP3.

Does not require an external target and does not perform an I2C transaction.
Pin-level SPI decoding and real I2C ACK/data require external acceptance.
"""

import argparse
import re
import time

from update import SMPError, connect
from wifi_setup import command


def field(reply, name):
    match = re.search(r"(?:^|\s)" + re.escape(name) + r"=([^\s]+)", reply)
    assert match, (name, reply)
    return match.group(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port")
    args = parser.parse_args()
    args.host = None
    client = connect(args)

    def shell(text, expected=None):
        reply = command(client.transport.dev, text)
        print(reply, flush=True)
        assert expected is None or expected in reply, (text, reply)
        return reply

    def send_once(protocol):
        before = shell('signals status')
        shell(f'signals {protocol} send', 'accepted=send')
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            reply = shell('signals status')
            if field(reply, 'output') == 'configured':
                assert field(reply, 'error') == '0', reply
                assert int(field(reply, 'frames_sent')) == int(field(before, 'frames_sent')) + 1
                return reply
        raise AssertionError('Frame did not finish')

    try:
        shell('')
        shell('signals mode none', 'mode=none')
        shell('signals mode invalid', 'Expected')
        shell('signals mode spi', 'mode=spi')
        for invalid in ['0 0', '9999 0', '8000001 0', '100000 4', '-1 0', '100000x 0']:
            shell('signals spi config ' + invalid, 'Expected')
        shell('signals spi config 100000 0', 'spi_mode=0')
        shell('signals uart config 115200 8 N 1', 'rejected')
        shell('signals uart data 00', 'rejected')
        shell('signals uart send', 'rejected')
        shell('signals spi data 0055aaff', 'frame_bytes=4')
        for spi_mode in range(4):
            shell(f'signals spi config 100000 {spi_mode}', f'spi_mode={spi_mode}')
            send_once('spi')
            shell('signals spi rx', 'rx_bytes=4')
        # Two config changes before transfer exercise the driver's pointer cache.
        shell('signals spi config 200000 1', 'hz=200000')
        shell('signals spi config 300000 2', 'hz=300000')
        send_once('spi')
        shell('signals spi config 10000 0', 'hz=10000')
        shell('signals spi data ' + '55' * 256, 'frame_bytes=256')
        send_once('spi')
        shell('signals spi rx', 'rx_bytes=256')
        shell('signals spi config 8000000 3', 'hz=8000000')
        send_once('spi')
        shell('signals spi loop 100', 'accepted=loop')
        for group, identifier, payload in [(1, 1, {'off': 0}), (1, 5, {}), (0, 5, {})]:
            try:
                client.request(group, identifier, payload, write=True)
            except SMPError as error:
                assert error.result.get('rc') == 10, error.result
            else:
                raise AssertionError('Upgrade accepted while SPI was running')
        shell('signals counter off', 'rejected')
        shell('signals mode uart', 'mode=uart')
        shell('signals uart status', 'frame_bytes=0')
        shell('signals spi data ff', 'rejected')
        shell('signals uart config 115200 8 N 1', 'baud=115200')
        shell('signals uart data 0000aa55')
        for invalid in ['0 0 le 1', '0 5 le 1', '255 2 le 1', '3 2 le 1',
                        '0 2 xx 1', '0 2 le 0', '-1 2 le 1', '0 2 le 2147483648']:
            shell('signals counter set ' + invalid, 'Expected' if invalid != '3 2 le 1' and invalid != '255 2 le 1' else 'rejected')
        # One-byte, carry/borrow, non-unit steps and full 32-bit wrapping.
        cases = [(1, 'le', 1, 0xff), (1, 'be', -1, 0),
                 (2, 'le', 1, 0xff), (2, 'be', -1, 0x100),
                 (3, 'le', 3, 0xfffffe), (3, 'be', -2, 1),
                 (4, 'le', 1, 0xffffffff), (4, 'be', -1, 0)]
        for width, order, step, initial in cases:
            endian = 'little' if order == 'le' else 'big'
            value = initial.to_bytes(width, endian)
            payload = b'\xaa' + value + b'\x55'
            shell('signals uart data ' + payload.hex())
            shell(f'signals counter set 1 {width} {order} {step}', 'counter=on')
            send_once('uart')
            expected = (initial + step) % (1 << (8 * width))
            payload = b'\xaa' + expected.to_bytes(width, endian) + b'\x55'
            reply = shell('signals counter status', 'next_data=' + payload.hex())
            assert int(field(reply, 'next'), 16) == expected
        shell('signals counter off', 'counter=off')
        before = field(shell('signals counter status'), 'next_data')
        send_once('uart')
        assert field(shell('signals counter status'), 'next_data') == before
        shell('signals uart config 9600 7 N 1', 'bits=7')
        shell('signals counter set 0 1 le 1', 'rejected')
        shell('signals uart config 115200 8 N 1')
        shell('signals uart data 0000aa55')
        shell('signals counter set 0 2 le 1', 'counter=on')
        shell('signals uart data 0102', 'frame_bytes=2')
        shell('signals counter status', 'counter=off')
        shell('signals mode spi', 'mode=spi')
        shell('signals spi config 100000 0')
        shell('signals spi data 0000aa55')
        shell('signals counter set 0 2 le -1', 'counter=on')
        send_once('spi')
        shell('signals counter status', 'next_data=ffffaa55')
        shell('signals spi loop 100', 'accepted=loop')
        shell('signals mode i2c', 'mode=i2c')
        shell('signals counter status', 'counter=off')
        for invalid in ['50000 50', '100000 00', '100000 78', '400000 zz']:
            shell('signals i2c config ' + invalid, 'Expected')
        for speed in [100000, 400000]:
            shell(f'signals i2c config {speed} 50', f'hz={speed}')
        shell('signals i2c data 001122', 'frame_bytes=3')
        shell('signals counter set 1 2 be 1', 'counter=on')
        # No I2C transaction: user has no target or pull-ups attached yet.
        shell('signals mode none', 'mode=none')
        shell('signals status', 'output=idle')
        print('PASS: SPI modes/ranges/frames/RX status, mode ownership, upgrade exclusion, '
              'counter increment/decrement/endian/wrap, I2C config only', flush=True)
        print('External SPI decoding and I2C ACK/data remain separate acceptance checks')
    finally:
        try:
            command(client.transport.dev, 'signals mode none')
        finally:
            client.transport.close()


if __name__ == '__main__':
    main()
