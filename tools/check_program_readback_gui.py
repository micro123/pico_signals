#!/usr/bin/env python3
"""Exercise device-to-editor loading; hardware mode only queries the board."""
import argparse
import copy
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
from PyQt6.QtWidgets import QApplication
from signals_app.app import Window
from signals_app.model import PROTOCOLS,default_document,validate
from check_gui import pump,screenshot,dark


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hardware',action='store_true');parser.add_argument('--port',default='/dev/ttyACM1')
    args=parser.parse_args()
    app=QApplication([]);app.setStyle('Fusion');window=Window(demo=not args.hardware);window.show()
    assert not window.read_program_button.isEnabled()
    if args.hardware:window.port.setCurrentIndex(window.port_paths.index(args.port))
    window.toggle_connection();pump(until=lambda:window.connected and not window.busy)
    window.timer.stop();window.stream_timer.stop()
    pump(until=lambda:not window.busy and not window.poll_pending)
    try:
        if not args.hardware:
            for protocol in PROTOCOLS:
                source=default_document(protocol);window.import_document(source)
                window.deploy('run');pump(until=lambda:not window.busy)
                window.import_document(default_document('uart' if protocol!='uart' else 'spi'))
                window.read_program_button.click();pump(until=lambda:not window.busy)
                assert validate(window.document())==validate(source),protocol
                assert window.tabs.currentIndex()==1 and '已从设备载入' in window.notice.text()
            source=default_document('uart');window.import_document(source)
            window.deploy('run');pump(until=lambda:not window.busy)
            window.device.state['next_data']='f00055aa'
            window.import_document(default_document('spi'));window.payload.setPlainText('11223344')
            draft=copy.deepcopy(window.document())
            window.read_program_button.click();pump(until=lambda:not window.busy)
            assert window.document()['data']=='f00055aa'
            window.select_protocol('spi');assert window.document()==draft
            # Failed reads must leave the full existing draft untouched.
            with patch.object(window.device,'read_program',side_effect=ValueError('指令表不完整')):
                window.read_program_button.click();pump(until=lambda:not window.busy)
                assert window.document()==draft and '指令表不完整' in window.notice.text()
            window.read_program_button.click();pump(until=lambda:not window.busy)
        else:
            before=window.device.status()
            with patch.object(window.device,'shell',wraps=window.device.shell) as shell:
                window.read_program_button.click();pump(until=lambda:not window.busy)
                assert '已从设备载入' in window.notice.text(),window.notice.text()
                commands=[call.args[0] for call in shell.call_args_list]
                assert commands==['signals program list','signals status','signals program status'],commands
            source=window.document();validate(source)
            if source['protocol']!='i2c-scope':assert source['data']==window.last_status['next_data']
            assert source['steps']
            assert window.last_status['output']==before['output']
            assert window.last_status['program']==before['program']
            assert window.last_status.get('protocol')==before.get('protocol')
            # A second live read must work while the board continues running.
            window.read_program_button.click();pump(until=lambda:not window.busy)
            if before['output']=='running':
                window.submit('检查发送继续',window.device.status,window.update_status)
                pump(until=lambda:not window.busy)
                assert int(window.last_status['frames_sent'])>int(before['frames_sent'])
        window.message('已从设备载入发送程序；载荷为读取时当前值，重新下载从指令 0 开始；板端运行状态未更改。')
        notice=window.notice.text()
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'readback.json'
            with patch('signals_app.app.QFileDialog.getSaveFileName',return_value=(str(path),'')):
                window.export_file()
            assert validate(json.loads(path.read_text()))==validate(window.document())
        window.message(notice)
        if args.hardware:
            Path('build/readback-current.json').write_text(json.dumps(window.document(),ensure_ascii=False,indent=2)+'\n')
        screenshot(window,'qt-program-readback-hardware.png' if args.hardware else 'qt-program-readback-demo.png')
        dark(app);window.setStyleSheet(window.styleSheet());window.resize(980,680);pump(.2)
        screenshot(window,'qt-program-readback-compact.png')
        window.set_busy(True);assert not window.read_program_button.isEnabled();window.set_busy(False)
        window.toggle_connection();pump(until=lambda:not window.busy)
        assert not window.read_program_button.isEnabled()
        print('PASS Qt device-to-editor: '+('read-only Pico queries, live output unchanged, repeat read' if args.hardware else
              '29 protocols, current payload, other draft preserved, failure preserves editor')+', JSON export, compact/dark, button states',flush=True)
    finally:
        pump(until=lambda:not window.busy and not window.poll_pending)
        window.close();pump(.2);app.quit()


if __name__=='__main__':main()
