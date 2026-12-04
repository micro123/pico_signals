"""Raw eight-channel waveform widget using Qt's native painter."""
import math
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontDatabase, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QWidget

class Waveform(QWidget):
    cursorChanged=pyqtSignal(str)
    def __init__(self, parent=None):
        super().__init__(parent)
        self.record=None; self.raw=b''; self.mask=b''; self.zoom=1; self.position=0; self.cursors=[]
        self.setMinimumHeight(190)
        self.setMouseTracking(True)
        self.setToolTip('原始电平；点击设置时间游标 A / B。高密度边沿显示为竖线，放大后查看细节。')
    def set_record(self, record):
        self.record=record; self.raw=record.unpack() if record else b''; self.mask=record.mask if record else b''; self.cursors=[]; self.zoom=1; self.position=0; self.update()
    def viewport(self):
        span=max(4,math.ceil(self.record.samples/self.zoom))
        return int((self.record.samples-span)*self.position/1000),span
    def mousePressEvent(self, event):
        if not self.record or event.button()!=Qt.MouseButton.LeftButton: return
        x=event.position().x()
        if not 82<=x<self.width()-12:return
        start,span=self.viewport()
        sample=min(self.record.samples-1,start+int((x-82)*span/max(1,self.width()-94)))
        if len(self.cursors)==2:self.cursors=[]
        self.cursors.append(sample)
        text='游标 A = '+f'{(self.cursors[0]+int(self.record.metadata.get('capture_first',0))-int(self.record.metadata.get('capture_trigger_index',0)))*self.record.period*1000:.6f} ms'
        if len(self.cursors)==2:
            delta=abs(self.cursors[1]-self.cursors[0])*self.record.period
            text+=f' · B = {(sample+int(self.record.metadata.get('capture_first',0))-int(self.record.metadata.get('capture_trigger_index',0)))*self.record.period*1000:.6f} ms · Δt = {delta*1e6:.3f} µs'
            if delta:text+=f' · 1/Δt = {1/delta:,.2f} Hz'
        if self.record.value(sample) is None:text+=' · 游标位于缺失区间'
        self.cursorChanged.emit(text);self.update()
    def paintEvent(self,event):
        painter=QPainter(self)
        painter.fillRect(self.rect(),QColor('#10161c'))
        font=QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont);font.setPixelSize(12);painter.setFont(font)
        if not self.record:
            painter.setPen(QColor('#cbd5df'));painter.drawText(18,30,'CH0..CH7 / GP10..GP17 — 读取设备结果或打开 .sigcap 文件');return
        width=self.width(); height=self.height();left=82;usable=max(1,width-left-12)
        start,span=self.viewport();lane=(height-28)/8
        painter.setPen(QColor('#9eafbf'));painter.drawText(4,15,'time/ms')
        for grid in range(9):
            x=left+usable*grid/8
            painter.setPen(QPen(QColor('#293641'),.6))
            painter.drawLine(QPointF(x,23),QPointF(x,height))
            painter.setPen(QColor('#becbd6'))
            text=f'{(int(self.record.metadata.get('capture_first',0))+start+span*grid/8-int(self.record.metadata.get('capture_trigger_index',0)))*self.record.period*1000:.3f}'
            text_width=painter.fontMetrics().horizontalAdvance(text)
            painter.drawText(QPointF(min(width-text_width-2,max(left,x-text_width/2)),15),text)
        first=int(self.record.metadata.get('capture_first',0))
        for gap in self.record.metadata.get('capture_gaps',[]):
            a=max(start,gap['first']-first);b=min(start+span,gap['first']+gap['samples']-first)
            if a>=b:continue
            x=left+(a-start)*usable/span;w=max(1,(b-a)*usable/span)
            painter.fillRect(QRectF(x,23,w,height-23),QColor('#663536'))
            painter.setPen(QColor('#ffd0bd'))
            painter.drawText(QPointF(x+3,37),f"缺失 {(b-a)*self.record.period*1000:.3f} ms")
        for channel in range(8):
            base=28+channel*lane;high=base+2;low=base+lane-5
            painter.setPen(QColor('#cbd5df'))
            painter.drawText(QPointF(5,base+lane/2+4),f'{channel} GP{channel+10}')
            path=QPainterPath();previous=None;mask=1<<channel
            for column in range(int(usable)):
                a=start+column*span//int(usable)
                b=min(self.record.samples,max(a+1,start+(column+1)*span//int(usable)))
                if not all(self.mask[a:b]):previous=None;continue
                chunk=self.raw[a:b];first=bool(chunk[0]&mask);y=high if first else low;x=left+column
                if previous is None:path.moveTo(x,y)
                else:path.lineTo(x,previous);path.lineTo(x,y)
                if any(bool(value&mask)!=first for value in chunk):path.lineTo(x,low);path.lineTo(x,high)
                previous=high if chunk[-1]&mask else low
                path.lineTo(x+1,previous)
            painter.setPen(QPen(QColor('#3fe1b0'),1));painter.drawPath(path)
        trigger=int(self.record.metadata.get('capture_trigger_index',0))-int(self.record.metadata.get('capture_first',0))
        if int(self.record.metadata.get('capture_pre_percent',0)) and start<=trigger<start+span:
            x=left+(trigger-start)*usable/span
            painter.setPen(QPen(QColor('#76bfff'),1.5,Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(x,20),QPointF(x,height));painter.drawText(QPointF(x+3,50),'T=0')
        painter.setPen(QPen(QColor('#ffcd62'),1,Qt.PenStyle.DashLine))
        for sample in self.cursors:
            if start<=sample<start+span:
                x=left+(sample-start)*usable/span
                painter.drawLine(QPointF(x,20),QPointF(x,height))
