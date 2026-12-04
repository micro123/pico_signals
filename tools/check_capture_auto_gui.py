#!/usr/bin/env python3
"""Verify automatic finite-result reads with actual Qt widgets and I/O worker."""
import argparse
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from PyQt6.QtWidgets import QApplication
from signals_app.app import Window
from check_gui import pump,screenshot


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hardware',action='store_true')
    parser.add_argument('--port',default='/dev/ttyACM1')
    args=parser.parse_args()
    app=QApplication([]);window=Window(demo=not args.hardware);window.show()
    if args.hardware:window.port.setCurrentIndex(window.port_paths.index(args.port))
    try:
        window.toggle_connection();pump(until=lambda:window.connected and not window.busy)
        assert window.connected,window.notice.text()
        window.timer.stop();window.stream_timer.stop()
        if args.hardware and window.record:
            window.record.save('build/capture/before-auto-read-check.sigcap')
        if args.hardware:
            assert window.last_status.get('capture') not in ('prefill','armed','sampling'), 'Do not interrupt an active acquisition'
        window.capture_mode.setCurrentIndex(1)
        window.capture_rate.setCurrentIndex(window.capture_rate.findData(1000000))
        window.capture_samples.setValue(16384)
        with patch.object(window.device,'capture_read',wraps=window.device.capture_read) as read:
            window.record=None;window.start_capture()
            pump(until=lambda:not window.busy)
            window.poll();pump(until=lambda:window.record is not None and not window.busy)
            assert window.record.samples==16384
            assert '已自动读取' in window.notice.text()
            for _ in range(3):window.poll();pump(until=lambda:not window.busy and not window.poll_pending)
            assert read.call_count==1,read.call_count
            # A second acquisition must be read without manual intervention.
            window.record=None;window.start_capture();pump(until=lambda:not window.busy)
            window.poll();pump(until=lambda:window.record is not None and not window.busy)
            assert read.call_count==2
            # Reconnecting must load the MCU's existing completed result.
            window.toggle_connection();pump(until=lambda:not window.busy)
            window.record=None;window.toggle_connection()
            pump(until=lambda:window.connected and window.record is not None and not window.busy)
            assert read.call_count==3
            if not args.hardware:
                # A failed transfer is attempted once; explicit retry succeeds.
                with patch.object(window.device,'capture_read',side_effect=ValueError('CRC mismatch')) as failed:
                    window.start_capture();pump(until=lambda:not window.busy)
                    for _ in range(3):window.poll();pump(until=lambda:not window.busy and not window.poll_pending)
                    assert failed.call_count==1
                    assert 'CRC mismatch' in window.notice.text()
                window.capture_buttons[2].click();pump(until=lambda:not window.busy)
                assert read.call_count==4 and '已读取' in window.notice.text()
                previous=read.call_count
                for state in ('prefill','armed','sampling','stopped','error'):
                    window.update_status(dict(window.last_status,capture=state,capture_id='100'))
                window.update_status(dict(window.last_status,capture='done',capture_mode='ring',capture_id='100'))
                window.update_status(dict(window.last_status,capture='done',capture_mode='finite',capture_error='-5',capture_id='100'))
                pump();assert read.call_count==previous
                # Pending device work postpones automatic download until idle.
                state=dict(window.device.status(),capture_id=window.device.record.metadata['capture_id'])
                window.capture_read_attempted=None;window.set_busy(True);window.update_status(state)
                assert read.call_count==previous
                window.set_busy(False);window.update_status(state);pump(until=lambda:not window.busy)
                assert read.call_count==previous+1
                window.capture_pre.setCurrentIndex(2)
                window.record=None;window.start_capture();pump(until=lambda:not window.busy)
                assert window.record.metadata['capture_pre_percent']=='50'
                assert 'T = 0' in window.capture_summary.text()
        screenshot(window,'qt-auto-read-hardware.png' if args.hardware else 'qt-auto-read-demo.png')
        print('PASS Qt automatic capture reads: completion, next ID, deduplication, reconnect'+
              ('' if args.hardware else ', CRC failure/manual retry, inactive/ring/error exclusion, busy deferral, pretrigger'),flush=True)
    finally:
        pump(until=lambda:not window.busy and not window.poll_pending)
        window.close();pump(.2);app.quit()


if __name__=='__main__':main()
