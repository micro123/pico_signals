#!/usr/bin/env python3
"""Exercise real PyQt6 widgets; --hardware tests USB output and raw capture."""
import argparse
import json
from pathlib import Path
import sys
import tempfile
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from PyQt6.QtCore import QPoint,Qt
from PyQt6.QtGui import QColor,QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from signals_app.app import Window
from signals_app.model import ROOT,PROTOCOLS,default_document,presets,validate
from capture import RATES,Record


def pump(seconds=.1,until=None,timeout=25):
    end=time.monotonic()+(timeout if until else seconds)
    while time.monotonic()<end:
        QApplication.processEvents()
        if until and until():return
        time.sleep(.01)
    if until:raise TimeoutError('Qt operation did not complete')


def screenshot(window,name):
    pump(.15)
    path=ROOT/'build/gui'/name
    path.parent.mkdir(parents=True,exist_ok=True)
    assert window.grab().save(str(path))
    print('Screenshot:',path,flush=True)


def dark(app):
    palette=QPalette()
    for role,color in [(QPalette.ColorRole.Window,'#252a30'),(QPalette.ColorRole.WindowText,'#e5eaf0'),
        (QPalette.ColorRole.Base,'#171d23'),(QPalette.ColorRole.AlternateBase,'#252a30'),
        (QPalette.ColorRole.Text,'#e5eaf0'),(QPalette.ColorRole.Button,'#303840'),
        (QPalette.ColorRole.ButtonText,'#e5eaf0'),(QPalette.ColorRole.Highlight,'#167463'),
        (QPalette.ColorRole.HighlightedText,'#ffffff'),(QPalette.ColorRole.Mid,'#56616d')]:palette.setColor(role,QColor(color))
    app.setPalette(palette)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hardware',action='store_true')
    parser.add_argument('--port',default='/dev/ttyACM1')
    args=parser.parse_args()
    app=QApplication([]);app.setStyle('Fusion')
    window=Window(demo=not args.hardware);window.show();pump()
    count=0
    for protocol in PROTOCOLS:
        window.select_protocol(protocol)
        assert validate(window.document())==validate(default_document(protocol)),protocol
        count+=1
    for path in presets():
        source=json.loads(path.read_text());window.import_document(source)
        assert validate(window.document())==validate(source),path
        count+=1
    print('Qt protocol/example round trips:',count,flush=True)
    window.import_document(default_document('uart'));window.counter_widgets['step'].setValue(-1);window.generate_loop()
    assert window.document()['counter']['step']==-1
    window.flow.selectRow(3);window.move_instruction(-1);assert window.steps()[2]['op']=='jump'
    window.move_instruction(1);window.add_instruction('data');assert len(window.steps())==5
    window.remove_instruction();assert len(window.steps())==4
    window.check_document();assert '校验通过' in window.notice.text()
    if args.hardware:window.port.setCurrentIndex(window.port_paths.index(args.port))
    window.toggle_connection();pump(until=lambda:not window.busy)
    assert window.connected,window.notice.text()
    try:
        window.payload.setPlainText('not hex');window.deploy('run');assert not window.busy
        assert 'hex' in window.notice.text().lower(),window.notice.text()
        window.import_document(default_document('uart'));window.counter_widgets['step'].setValue(-1);window.generate_loop()
        window.deploy('load');pump(until=lambda:not window.busy)
        assert 'ready'==window.last_status['program'],window.notice.text()
        window.deploy('single');pump(until=lambda:not window.busy)
        if args.hardware:pump(until=lambda:window.last_status.get('program')=='done')
        window.deploy('run');pump(until=lambda:not window.busy)
        assert window.last_status['output']=='running',window.notice.text()
        pump(until=lambda:window.last_status.get('next_data'))
        screenshot(window,'qt-flow.png')
        window.tabs.setCurrentIndex(0);screenshot(window,'qt-output.png')
        window.toggle_connection();pump(until=lambda:not window.busy);assert not window.connected
        window.toggle_connection();pump(until=lambda:not window.busy);assert window.connected
        before=window.last_status['frames_sent']
        pump(until=lambda:window.last_status['frames_sent']!=before)
        assert window.last_status['output']=='running'
        window.stop_output();pump(until=lambda:not window.busy)
        window.stop_output(True);pump(until=lambda:not window.busy)
        assert window.last_status['output']=='idle'
        # Start a safe known loopback source for the hardware GUI capture.
        if args.hardware:
            doc={'protocol':'pwm','config':{'hz':1000,'duty_permille':500},'data':'e8030000',
                 'steps':[{'op':'send'},{'op':'jump','target':0,'count':0}]}
            window.import_document(doc);window.deploy('run');pump(until=lambda:not window.busy)
        window.capture_mode.setCurrentIndex(1)
        assert window.capture_rate.count()==len(RATES)
        assert not window.capture_rate.isEditable()
        window.capture_mode.setCurrentIndex(1);window.capture_rate.setCurrentIndex(RATES.index(1000000));window.capture_samples.setValue(16384)
        window.capture_pull.setCurrentIndex(2);window.tabs.setCurrentIndex(2)
        window.start_capture();pump(until=lambda:not window.busy)
        pump(until=lambda:window.last_status.get('capture')=='done')
        pump(until=lambda:window.record is not None and not window.busy)
        assert window.record and window.record.samples==16384,window.notice.text()
        if args.hardware:assert len(set(window.record.unpack()))==2
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'capture.sigcap';window.record.save(path)
            window.open_capture(path);pump(until=lambda:not window.busy)
            assert window.record.unpack()==Record.load(path).unpack()
        screenshot(window,'qt-capture-light.png')
        window.zoom.setValue(32);window.position.setValue(300)
        QTest.mouseClick(window.waveform,Qt.MouseButton.LeftButton,pos=QPoint(150,60))
        QTest.mouseClick(window.waveform,Qt.MouseButton.LeftButton,pos=QPoint(300,60))
        assert 'Δt' in window.cursor_label.text()
        screenshot(window,'qt-capture-zoom.png')
        dark(app);window.setStyleSheet(window.styleSheet());screenshot(window,'qt-capture-dark.png')
        window.resize(980,680);pump(.2);screenshot(window,'qt-capture-compact.png')
        window.stop_capture();pump(until=lambda:not window.busy)
        if args.hardware:assert window.last_status['output']=='running'
        window.uart_path.setText('/dev/signals-nonexistent');window.toggle_uart()
        pump(until=lambda:window.uart_thread is None)
        assert window.uart_button.isEnabled()
        if args.hardware:
            # Exercise the Qt upgrade integration with the same confirmed image.
            window.stop_output();pump(until=lambda:not window.busy)
            window.image_path.setText(str(ROOT/'build/ota/firmware/zephyr/zephyr.signed.bin'))
            window.start_upgrade();pump(until=lambda:not window.busy,timeout=35)
            assert window.connected and '已确认' in window.notice.text(),window.notice.text()
        print('PASS Qt: forms/flow/decrement/load/single/run/reconnect/stop/capture/file/zoom/pan/cursors/UART error',flush=True)
    finally:
        if args.hardware and window.connected and not window.busy:
            # Work runs on the same serial owner, never a second process.
            from check_capture import restore
            def restore_device():window.device.capture_stop();window.device.stop();restore(window.device);return window.device.status()
            window.submit('恢复测试前配置',restore_device,window.update_status);pump(until=lambda:not window.busy)
        pump(until=lambda:not window.busy and not window.poll_pending)
        window.close();pump(.2);app.quit()

if __name__=='__main__':main()
