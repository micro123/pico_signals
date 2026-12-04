#!/usr/bin/env python3
"""Check UART/SPI PIO resources, formats and complete-frame counters on hardware.

Drives GP0..GP3. External decoding, real SPI response bytes and timing remain
separate acceptance checks. No external loopback is assumed.
"""

import argparse
import time

from probe_i2c import fields
from update import connect
from wifi_setup import command


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    args=parser.parse_args();args.host=None
    client=connect(args)

    def shell(text, expected=None):
        reply=command(client.transport.dev,text)
        print(reply,flush=True)
        assert expected is None or expected in reply,(text,reply)
        return fields(reply)

    def send(protocol):
        before=shell('signals status')
        shell(f'signals {protocol} send','accepted=send')
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            after=shell('signals status')
            if after['output']=='configured':
                assert after['error']=='0',after
                assert int(after['frames_sent'])==int(before['frames_sent'])+1,after
                assert int(after['bytes_sent'])==int(before['bytes_sent'])+int(after['frame_bytes']),after
                return after
            time.sleep(.01)
        raise AssertionError('PIO transaction did not finish')

    try:
        shell('')
        shell('signals mode none')
        for cycle in range(3):
            for protocol in ['uart','spi']:
                shell('signals mode '+protocol)
                config='115200 8 N 1' if protocol=='uart' else '100000 0'
                state=shell(f'signals {protocol} config {config}','backend=pio-'+protocol)
                assert state['serial_pio']=='1' and state['serial_sm']=='0',state
                assert state['tx_dma']=='0' and state['rx_dma']==('-1' if protocol=='uart' else '1'),state
                shell(f'signals {protocol} data 0055aaff')
                send(protocol)
        shell('signals mode uart')
        for baud in [1200,1000000]:
            for bits in [7,8]:
                for parity in ['N','E','O']:
                    for stop in [1,2]:
                        shell(f'signals uart config {baud} {bits} {parity} {stop}','backend=pio-uart')
                        shell('signals uart data 00552a7f')
                        send('uart')
        shell('signals mode spi')
        for hz in [10000,8000000]:
            for mode in range(4):
                shell(f'signals spi config {hz} {mode}','backend=pio-spi')
                shell('signals spi data '+bytes(range(256)).hex())
                send('spi')
                shell('signals spi rx','rx_bytes=256')
        # Counter advance must follow wire completion; covers both protocols,
        # signs and carry/borrow, with non-counter bytes preserved.
        for protocol in ['uart','spi']:
            shell('signals mode '+protocol)
            config='115200 8 N 1' if protocol=='uart' else '100000 0'
            shell(f'signals {protocol} config {config}')
            for step,initial,expected in [(1,'ffffaa55','0000aa55'),(-1,'0000aa55','ffffaa55')]:
                shell(f'signals {protocol} data {initial}')
                shell(f'signals counter set 0 2 le {step}')
                send(protocol)
                shell('signals counter status','next_data='+expected)
        print('PASS: UART/SPI PIO resource reclaim, all UART formats at baud limits, '
              'all SPI modes at rate limits with 256-byte DMA TX/RX, increment/decrement')
        print('Pin timing, SPI RX values and external receiver decoding not verified')
    finally:
        try:command(client.transport.dev,'signals mode none')
        finally:client.transport.close()


if __name__=='__main__':main()
