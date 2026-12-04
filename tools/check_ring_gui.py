#!/usr/bin/env python3
"""Exercise rolling PyQt view, append-only record, stop/drain and file loading."""
import argparse
from pathlib import Path
import sys
import time
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'desktop')]
from PyQt6.QtWidgets import QApplication
from signals_app.app import Window
from capture import Record
from check_gui import pump,screenshot,dark


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--hardware',action='store_true');ap.add_argument('--port',default='/dev/ttyACM1');args=ap.parse_args()
    app=QApplication([]);app.setStyle('Fusion');window=Window(demo=not args.hardware);window.show();pump()
    if args.hardware:window.port.setCurrentIndex(window.port_paths.index(args.port))
    window.toggle_connection();pump(until=lambda:not window.busy);assert window.connected,window.notice.text()
    path=Path('build/capture/qt-ring-'+('hardware' if args.hardware else 'demo')+'.sigstream');path.unlink(missing_ok=True)
    try:
        if args.hardware:
            doc={'protocol':'pwm','config':{'hz':1000,'duty_permille':500},'data':'e8030000','steps':[{'op':'send'},{'op':'jump','target':0,'count':0}]}
            window.import_document(doc);window.deploy('run');pump(until=lambda:not window.busy)
        assert window.capture_mode.currentIndex()==0
        window.capture_rate.setCurrentIndex(window.capture_rate.findData(10000));window.capture_pull.setCurrentIndex(2)
        window.capture_path.setText(str(path));window.tabs.setCurrentIndex(2)
        window.start_capture();pump(until=lambda:not window.busy)
        assert window.streaming,window.notice.text()
        assert not window.capture_buttons[0].isEnabled() and window.capture_buttons[1].isEnabled()
        pump(until=lambda:window.record is not None and int(window.record.metadata['capture_first'])>0,timeout=18)
        assert window.streaming and window.record.samples==65536,window.capture_state.text()
        assert set(window.record.unpack())=={0,1}
        screenshot(window,'qt-ring-light.png');dark(app);window.setStyleSheet(window.styleSheet());screenshot(window,'qt-ring-dark.png')
        window.resize(980,680);pump(.2);screenshot(window,'qt-ring-compact.png')
        window.stop_capture();pump(until=lambda:not window.busy)
        pump(until=lambda:not window.streaming,timeout=20)
        assert window.device.stream.done and window.device.stream.error==0,window.notice.text()
        total=window.device.stream.total
        window.open_capture(path);pump(until=lambda:not window.busy)
        assert window.record.metadata['capture_file_state']=='stopped',window.record.metadata
        assert int(window.record.metadata['capture_total'])==total
        assert window.record.samples==65536 and int(window.record.metadata['capture_first'])==total-65536
        screenshot(window,'qt-ring-file.png')
        print('PASS Qt rolling: samples',total,'bounded window 65536; stop/drain/file/light/dark/compact',flush=True)
        # Start/close must end the journal and stop the MCU capture.
        path2=path.with_name(path.stem+'-close.sigstream');path2.unlink(missing_ok=True)
        window.capture_path.setText(str(path2));window.start_capture();pump(until=lambda:not window.busy)
        pump(until=lambda:window.device.stream.total>=2048,timeout=5)
    finally:
        window.streaming=False
        if args.hardware and window.connected:
            from check_capture import restore
            def restore_device():window.device.capture_stop();window.device.stop();restore(window.device)
            window.submit('恢复输出',restore_device);pump(until=lambda:not window.busy)
        pump(until=lambda:not window.busy and not window.poll_pending)
        window.close();pump(.5);app.quit()

if __name__=='__main__':main()
