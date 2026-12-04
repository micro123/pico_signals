#!/usr/bin/env python3
"""PyQt pretrigger controls, zero marker and actual overwrite gap rendering."""
import argparse
from pathlib import Path
import struct
import sys
import tempfile
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'desktop')]
import cbor2
from PyQt6.QtCore import QPoint,Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
from signals_app.app import Window
from capture import Record,RollingWindow,STREAM_MAGIC
from check_gui import pump,screenshot,dark


def gap_snapshot():
 path=Path('build/capture/overwrite-hardware.sigstream')
 with path.open('rb') as source:
  assert source.read(len(STREAM_MAGIC))==STREAM_MAGIC
  size=struct.unpack('<I',source.read(4))[0];frame=cbor2.loads(source.read(size))
 block=Record(frame['meta'],frame['data']);assert frame['gap']
 window=RollingWindow();window.append(int(block.metadata['capture_first']),block.unpack())
 rec=window.record(block.metadata);assert rec.mask.count(0)>0
 target=Path('build/capture/overwrite-first-gap.sigcap');rec.save(target);return target


def main():
 ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--hardware',action='store_true');args=ap.parse_args()
 app=QApplication([]);app.setStyle('Fusion');window=Window(demo=not args.hardware);window.show();pump()
 if args.hardware:window.port.setCurrentIndex(window.port_paths.index('/dev/ttyACM1'))
 window.toggle_connection();pump(until=lambda:not window.busy);assert window.connected
 try:
  if args.hardware:
   window.import_document({'protocol':'pwm','config':{'hz':1000,'duty_permille':500},'data':'e8030000','steps':[{'op':'send'},{'op':'jump','target':0,'count':0}]})
   window.deploy('run');pump(until=lambda:not window.busy)
  window.capture_mode.setCurrentIndex(1);assert window.capture_pre.isEnabled()
  window.capture_rate.setCurrentIndex(window.capture_rate.findData(1000000));window.capture_samples.setValue(65536);window.capture_pull.setCurrentIndex(2)
  for choice,pre in [(1,6552),(2,32768)]:
   window.capture_pre.setCurrentIndex(choice);assert window.capture_trigger.currentIndex()==1
   window.record=None;window.start_capture();pump(until=lambda:not window.busy)
   pump(until=lambda:window.last_status.get('capture')=='done',timeout=10)
   pump(until=lambda:window.record is not None and not window.busy)
   rec=window.record;assert int(rec.metadata['capture_trigger_index'])==pre,window.notice.text()
   assert (rec.value(pre-1)&1,rec.value(pre)&1)==(0,1)
   assert 'T = 0' in window.capture_summary.text()
   screenshot(window,f'qt-pretrigger-{choice}.png')
  dark(app);window.setStyleSheet(window.styleSheet());window.resize(980,680);pump(.2)
  screenshot(window,'qt-pretrigger-dark-compact.png')
  window.open_capture(gap_snapshot());pump(until=lambda:not window.busy)
  assert window.record.mask.count(0)>0 and '缺失' in window.capture_summary.text()
  QTest.mouseClick(window.waveform,Qt.MouseButton.LeftButton,pos=QPoint(120,45))
  assert '缺失区间' in window.cursor_label.text()
  screenshot(window,'qt-overwrite-gap.png')
  print('PASS Qt: 10%/50% controls and edge index, T=0, dark compact, real gap snapshot, missing cursor',flush=True)
 finally:
  if args.hardware:
   from check_capture import restore
   def cleanup():window.device.capture_stop();window.device.stop();restore(window.device)
   window.submit('恢复配置',cleanup);pump(until=lambda:not window.busy)
  pump(until=lambda:not window.busy and not window.poll_pending);window.close();pump(.3);app.quit()
if __name__=='__main__':main()
