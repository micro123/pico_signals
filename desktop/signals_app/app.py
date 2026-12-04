"""Cross-platform PyQt6 controller; device traffic stays on one worker."""
import argparse
import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QAction, QFontDatabase, QKeySequence
from PyQt6.QtWidgets import (QApplication,QCheckBox,QComboBox,QFileDialog,QFormLayout,
    QGridLayout,QGroupBox,QHBoxLayout,QHeaderView,QLabel,QLineEdit,QListWidget,
    QMainWindow,QPlainTextEdit,QProgressBar,QPushButton,QScrollArea,QSlider,
    QSpinBox,QSplitter,QTableWidget,QTableWidgetItem,QTabWidget,QToolButton,
    QVBoxLayout,QWidget,QSizePolicy)
import serial
from serial.tools import list_ports
from .model import (ROOT,PROTOCOLS,TITLES,SCHEMAS,PINS,HINTS,presets,default_document,
                    validate,single,simple_loop,describe_output,hexdump)
from .device import Device,DemoDevice
from .qt_plot import Waveform
from capture import RATES,STREAM_RATES,SCOPE_RATES,Record
from update import image_identity


def spin(value,low,high):
    widget=QSpinBox();widget.setRange(low,high);widget.setValue(value)
    widget.setKeyboardTracking(False);return widget

def combo(values):
    widget=QComboBox()
    for value in values:widget.addItem(str(value),value)
    return widget

def button(text,callback,primary=False):
    widget=QPushButton(text);widget.clicked.connect(callback)
    if primary:widget.setObjectName('primary')
    return widget

def group(title):
    widget=QGroupBox(title);layout=QVBoxLayout(widget);layout.setContentsMargins(10,12,10,8);layout.setSpacing(6)
    return widget,layout

def scroll(widget):
    area=QScrollArea();area.setWidgetResizable(True);area.setFrameShape(QScrollArea.Shape.NoFrame);area.setWidget(widget);return area

def mono(widget):widget.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))

class Bridge(QObject):
    finished=pyqtSignal(str,object,object,object,bool)
    log=pyqtSignal(str)
    progress=pyqtSignal(str,float)
    uart=pyqtSignal(str)
    uartClosed=pyqtSignal(str)

class Window(QMainWindow):
    def __init__(self,demo=False,port=None,capture_file=None):
        super().__init__()
        self.setWindowTitle('Signals · 数字协议发生器 / 8 路采集')
        self.resize(1200,850);self.setMinimumSize(960,680)
        self.demo=demo;self.connected=False;self.busy=False;self.poll_pending=False;self.closing=False
        self.last_status={};self.protocol=None;self.base={};self.drafts={};self.config_widgets={}
        self.streaming=False;self.stream_display_at=0
        self.capture_read_attempted=None
        self.record=None;self.uart_port=None;self.uart_thread=None;self.uart_stop=threading.Event()
        self.bridge=Bridge(self)
        self.bridge.finished.connect(self.finished)
        self.bridge.log.connect(self.log)
        self.bridge.progress.connect(self.progress)
        self.bridge.uart.connect(self.append_uart)
        self.bridge.uartClosed.connect(self.uart_closed)
        self.worker=ThreadPoolExecutor(max_workers=1,thread_name_prefix='signals-io')
        self.device=(DemoDevice if demo else Device)(self.bridge.log.emit)
        self.controls=[]
        self.build_ui();self.refresh_ports();self.select_protocol('uart')
        self.timer=QTimer(self);self.timer.timeout.connect(self.poll);self.timer.start(1000)
        self.stream_timer=QTimer(self);self.stream_timer.timeout.connect(self.poll_stream);self.stream_timer.start(10)
        self.log('PyQt6 上位机就绪；连接只读取状态，不切换输出。')
        if demo:self.message('模拟模式：不会连接或修改真实设备。')
        if capture_file:QTimer.singleShot(0,lambda:self.open_capture(capture_file))
        if port:
            def connect_port():
                index=next((i for i,p in enumerate(self.port_paths) if Path(p).resolve()==Path(port).resolve()),None)
                if index is None:self.message('未发现控制口：'+port,True)
                elif self.busy:QTimer.singleShot(100,connect_port)
                else:self.port.setCurrentIndex(index);self.toggle_connection()
            QTimer.singleShot(0,connect_port)

    def build_ui(self):
        self.setStyleSheet('''
            QWidget { color:palette(window-text); }
            QTabBar::tab:selected { color:palette(window-text);font-weight:600; }
            QGroupBox { border:1px solid palette(mid); border-radius:5px; margin-top:8px; }
            QGroupBox::title { subcontrol-origin:margin; left:9px; padding:0 3px; }
            QPushButton { padding:5px 10px; }
            QPushButton#primary { background:#167463; color:white; border:1px solid #167463; border-radius:4px; }
            QPushButton#primary:disabled { background:palette(mid);color:palette(text); }
            QPushButton#stop { color:#c03935; }
            QLineEdit,QSpinBox,QComboBox { padding:3px; min-height:22px; }
            QTabWidget::pane { border:1px solid palette(mid); }
            QListWidget { border:0; }
            QListWidget::item { padding:4px 6px; }
            QLabel#notice { padding:4px; }
        ''')
        root=QWidget();self.setCentralWidget(root);outer=QVBoxLayout(root);outer.setContentsMargins(10,8,10,8);outer.setSpacing(6)
        connection=QHBoxLayout()
        title=QLabel('Signals  ·  Pico 2 W  ·  3.3 V'+('  ·  模拟模式' if self.demo else ''))
        title.setStyleSheet('font-size:17px;font-weight:600;');title.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);title.setToolTip(title.text());connection.addWidget(title,1)
        self.port=QComboBox();self.port.setMinimumContentsLength(20);self.port.setMaximumWidth(360)
        self.refresh_button=button('刷新',self.refresh_ports)
        self.connect_button=button('连接设备',self.toggle_connection,True)
        connection.addWidget(self.port);connection.addWidget(self.refresh_button);connection.addWidget(self.connect_button);outer.addLayout(connection)
        self.notice=QLabel();self.notice.setObjectName('notice');self.notice.setWordWrap(True);self.notice.hide();outer.addWidget(self.notice)
        split=QSplitter();outer.addWidget(split,1)
        sidebar=QWidget();side=QVBoxLayout(sidebar);side.setContentsMargins(0,0,8,0);side.setSpacing(6)
        side.addWidget(QLabel('输出协议'))
        self.search=QLineEdit();self.search.setPlaceholderText('筛选协议');self.search.textChanged.connect(self.filter_protocols);side.addWidget(self.search)
        self.protocol_list=QListWidget()
        for p in PROTOCOLS:self.protocol_list.addItem(TITLES[p])
        self.protocol_list.currentRowChanged.connect(self.protocol_selected);side.addWidget(self.protocol_list,1)
        help_label=QLabel('一次运行一种输出协议\nPIO2 采集可与输出并行\n独立流程断开 USB 后继续')
        side.addWidget(help_label);split.addWidget(sidebar)
        workspace=QWidget();center=QVBoxLayout(workspace);center.setContentsMargins(6,0,0,0);center.setSpacing(6)
        self.heading=QWidget();heading=QHBoxLayout(self.heading);heading.setContentsMargins(0,0,0,0)
        self.protocol_title=QLabel();self.protocol_title.setStyleSheet('font-size:20px;font-weight:600;');heading.addWidget(self.protocol_title)
        heading.addWidget(QLabel('草稿 · 下载后生效'));heading.addStretch()
        self.read_program_button=button('从设备读取',self.read_program)
        self.read_program_button.setToolTip('读取板端协议、当前载荷、计数器和流程，替换该协议草稿；保持输出运行。')
        self.read_program_button.setEnabled(False);self.controls.append(self.read_program_button);heading.addWidget(self.read_program_button)
        heading.addWidget(button('导入 JSON',self.import_file));heading.addWidget(button('导出 JSON',self.export_file));center.addWidget(self.heading)
        self.pins=QLabel();mono(self.pins);self.pins.setStyleSheet('padding:5px;border:1px solid palette(mid);border-radius:4px;');center.addWidget(self.pins)
        self.tabs=QTabWidget();center.addWidget(self.tabs,1)
        self.build_config();self.build_flow();self.build_capture();self.build_upgrade();self.build_uart()
        self.tabs.currentChanged.connect(self.page_changed)
        split.addWidget(workspace);split.setSizes([185,1000]);split.setCollapsible(0,False)
        self.status_line=QLabel('未连接设备');self.status_line.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);self.status_line.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        outer.addWidget(self.status_line)
        self.monitor=QGroupBox('板端发送监视 · 下一帧载荷');monitor=QVBoxLayout(self.monitor);monitor.setContentsMargins(8,12,8,5);monitor.setSpacing(3)
        self.live_details=QLabel('从 MCU 回读，独立于配置草稿');self.live_details.setWordWrap(True);monitor.addWidget(self.live_details)
        self.live_payload=QPlainTextEdit();self.live_payload.setReadOnly(True);self.live_payload.setMaximumHeight(65);mono(self.live_payload);monitor.addWidget(self.live_payload);outer.addWidget(self.monitor)
        footer=QHBoxLayout();self.operation=QLabel('就绪');footer.addWidget(self.operation,1)
        for text,fn,primary in [('单次发送',lambda:self.deploy('single'),False),('下载并运行',lambda:self.deploy('run'),True),
                                ('停止输出',lambda:self.stop_output(False),False),('释放引脚',lambda:self.stop_output(True),False)]:
            control=button(text,fn,primary);self.controls.append(control);control.setEnabled(False)
            if text=='停止输出':control.setObjectName('stop')
            footer.addWidget(control)
        outer.addLayout(footer)
        self.log_toggle=QToolButton();self.log_toggle.setText('控制日志');self.log_toggle.setCheckable(True)
        self.log_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon);self.log_toggle.setArrowType(Qt.ArrowType.RightArrow);outer.addWidget(self.log_toggle)
        self.log_panel=QWidget();logs=QVBoxLayout(self.log_panel);logs.setContentsMargins(0,0,0,0);logs.setSpacing(2)
        log_actions=QHBoxLayout();log_actions.addStretch();log_actions.addWidget(button('复制日志',lambda:QApplication.clipboard().setText(self.log_view.toPlainText())))
        log_actions.addWidget(button('清空',lambda:self.log_view.clear()));logs.addLayout(log_actions)
        self.log_view=QPlainTextEdit();self.log_view.setReadOnly(True);self.log_view.setMaximumBlockCount(1200);self.log_view.setMaximumHeight(120);mono(self.log_view);logs.addWidget(self.log_view)
        self.log_panel.hide();outer.addWidget(self.log_panel)
        self.log_toggle.toggled.connect(lambda visible:(self.log_panel.setVisible(visible),self.log_toggle.setArrowType(Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow)))
        for key,fn in [('Ctrl+O',self.import_file),('Ctrl+S',self.export_file),('F5',self.check_document)]:
            action=QAction(self);action.setShortcut(QKeySequence(key));action.triggered.connect(fn);self.addAction(action)

    def build_config(self):
        page=QWidget();layout=QVBoxLayout(page);layout.setSpacing(8)
        row=QHBoxLayout();row.addWidget(QLabel('示例'));self.preset_files=presets();self.preset=combo([p.stem for p in self.preset_files]);row.addWidget(self.preset,1);row.addWidget(button('载入示例',self.load_preset));layout.addLayout(row)
        columns=QHBoxLayout();left=QVBoxLayout();right=QVBoxLayout();columns.addLayout(left,3);columns.addLayout(right,2);layout.addLayout(columns)
        self.settings_box,self.settings_layout=group('协议参数');self.settings_form=QFormLayout();self.settings_form.setSpacing(6);self.settings_layout.addLayout(self.settings_form);left.addWidget(self.settings_box)
        payload,payload_layout=group('发送载荷 · HEX');self.payload_hint=QLabel();self.payload_hint.setWordWrap(True);payload_layout.addWidget(self.payload_hint)
        self.payload=QPlainTextEdit();self.payload.setMinimumHeight(95);self.payload.setMaximumHeight(180);mono(self.payload);payload_layout.addWidget(self.payload);left.addWidget(payload);left.addStretch()
        self.counter_box,counter_layout=group('载荷字段自增 / 自减');self.counter_enabled=QCheckBox('启用计数器 · STEP 更新');counter_layout.addWidget(self.counter_enabled)
        self.counter_fields=QWidget();fields=QGridLayout(self.counter_fields);fields.setContentsMargins(0,0,0,0);self.counter_widgets={}
        for index,(key,title,value,low,high) in enumerate([('offset','偏移 / 字节',0,0,255),('width','宽度 / 字节',1,1,4),('step','步长（负数自减）',1,-2147483648,2147483647)]):
            widget=spin(value,low,high);self.counter_widgets[key]=widget
            fields.addWidget(QLabel(title),(index//2)*2,index%2);fields.addWidget(widget,(index//2)*2+1,index%2)
        self.counter_order=combo(['le','be']);fields.addWidget(QLabel('字节序'),2,1);fields.addWidget(self.counter_order,3,1)
        counter_layout.addWidget(self.counter_fields);self.counter_enabled.toggled.connect(self.counter_fields.setEnabled);right.addWidget(self.counter_box)
        quick,quick_layout=group('快速循环');gaprow=QHBoxLayout();gaprow.addWidget(QLabel('帧间隔 / ms'));self.gap=spin(100,0,60000);gaprow.addWidget(self.gap);quick_layout.addLayout(gaprow)
        quick_layout.addWidget(button('生成循环流程',self.generate_loop));quick_layout.addWidget(QLabel('SEND → STEP → WAIT → JUMP'));right.addWidget(quick);right.addStretch();layout.addStretch()
        self.tabs.addTab(scroll(page),'输出配置')

    def build_flow(self):
        page=QWidget();layout=QVBoxLayout(page)
        hint=QLabel('索引从 0 开始，最多 64 条。WAIT：毫秒；JUMP：目标索引、次数（0 = 无限）。移动或删除后请检查跳转目标。');hint.setWordWrap(True);layout.addWidget(hint)
        self.flow=QTableWidget(0,3);self.flow.setHorizontalHeaderLabels(['指令','参数 1','参数 2'])
        self.flow.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.ResizeToContents)
        self.flow.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.Stretch)
        self.flow.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.Stretch)
        self.flow.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows);layout.addWidget(self.flow,1)
        actions=QHBoxLayout()
        for op in ['send','wait','step','jump','data']:actions.addWidget(button('+ '+op.upper(),lambda _,op=op:self.add_instruction(op)))
        actions.addStretch();layout.addLayout(actions)
        actions=QHBoxLayout()
        for title,fn in [('上移',lambda:self.move_instruction(-1)),('下移',lambda:self.move_instruction(1)),('删除',self.remove_instruction),('校验流程',self.check_document)]:actions.addWidget(button(title,fn))
        load=button('仅下载，不运行',lambda:self.deploy('load'));load.setEnabled(False);self.controls.append(load);actions.addWidget(load);actions.addStretch();layout.addLayout(actions)
        self.tabs.addTab(page,'流程编辑')

    def build_capture(self):
        page=QWidget();layout=QVBoxLayout(page);layout.setSpacing(6)
        layout.addWidget(QLabel('PIO2 · CH0～CH7 = GP10～GP17 · 3.3 V 输入 · 可与输出并行'))
        self.capture_options=QGroupBox('采集参数');self.capture_options.setCheckable(True);self.capture_options.setChecked(True)
        form=QGridLayout(self.capture_options)
        self.capture_mode=combo(['环形连续记录','单次 / 预触发采集'])
        self.capture_rate=QComboBox()
        self.capture_samples=spin(65536,4,65536);self.capture_samples.setSingleStep(4)
        self.capture_trigger=combo(['立即采集','上升沿','下降沿']);self.capture_channel=combo([f'CH{i} / GP{i+10}' for i in range(8)])
        self.capture_pre=combo(['0% · 无预触发','10% · 触发前历史','50% · 触发居中'])
        self.capture_pre.currentIndexChanged.connect(self.pretrigger_changed)
        self.capture_timeout=spin(5000,100,60000);self.capture_timeout.setToolTip('预触发从历史填满后开始计算边沿等待超时；低速时完成块扫描有报告延迟。');self.capture_pull=combo(['无上下拉','内部弱上拉','内部弱下拉'])
        self.capture_path=QLineEdit();self.capture_path.setPlaceholderText('留空：自动保存到 build/capture/stream-时间.sigstream')
        self.capture_form=QWidget();inner=QGridLayout(self.capture_form);inner.setContentsMargins(0,0,0,0)
        for i,(title,widget) in enumerate([('采集模式',self.capture_mode),('采样率',self.capture_rate),('单次点数',self.capture_samples),('触发方式',self.capture_trigger),('触发通道',self.capture_channel),('超时 / ms',self.capture_timeout),('输入偏置',self.capture_pull),('预触发比例',self.capture_pre)]):
            inner.addWidget(QLabel(title),i//2,(i%2)*2);inner.addWidget(widget,i//2,(i%2)*2+1)
        inner.addWidget(QLabel('连续记录文件'),4,0);inner.addWidget(self.capture_path,4,1,1,2)
        self.capture_choose=button('选择…',self.choose_stream_file);inner.addWidget(self.capture_choose,4,3)
        self.capture_mode.currentIndexChanged.connect(self.capture_mode_changed);self.capture_mode_changed()
        form.addWidget(self.capture_form);self.capture_options.toggled.connect(self.capture_form.setVisible);layout.addWidget(self.capture_options)
        actions=QHBoxLayout()
        self.capture_buttons=[]
        for title,fn,primary in [('开始采集',self.start_capture,True),('停止采集',self.stop_capture,False),('读取结果',self.read_capture,False)]:
            control=button(title,fn,primary);control.setEnabled(False);self.controls.append(control);actions.addWidget(control);self.capture_buttons.append(control)
        actions.addWidget(button('打开记录',lambda:self.open_capture()));actions.addWidget(button('保存 .sigcap',self.save_capture));actions.addStretch();layout.addLayout(actions)
        self.capture_state=QLabel('等待设备连接；可直接打开已保存的采集文件。');layout.addWidget(self.capture_state)
        self.capture_summary=QLabel('连续模式：128 KiB 环形缓冲 · 逐块无损压缩并记录到文件 · 缓冲满覆盖旧数据 · 缺失区间按真实时间标记');self.capture_summary.setWordWrap(False);self.capture_summary.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);layout.addWidget(self.capture_summary)
        zoomrow=QHBoxLayout();zoomrow.addWidget(QLabel('缩放'));self.zoom=QSlider(Qt.Orientation.Horizontal);self.zoom.setRange(1,256);self.zoom.setValue(1);zoomrow.addWidget(self.zoom,1)
        zoomrow.addWidget(QLabel('位置'));self.position=QSlider(Qt.Orientation.Horizontal);self.position.setRange(0,1000);zoomrow.addWidget(self.position,1);layout.addLayout(zoomrow)
        self.waveform=Waveform();layout.addWidget(self.waveform,1)
        self.cursor_label=QLabel('点击设置游标 A / B；仅显示原始电平。');self.cursor_label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);layout.addWidget(self.cursor_label)
        self.waveform.cursorChanged.connect(lambda text:(self.cursor_label.setText(text),self.cursor_label.setToolTip(text)))
        self.zoom.valueChanged.connect(lambda value:(setattr(self.waveform,'zoom',value),self.waveform.update()))
        self.position.valueChanged.connect(lambda value:(setattr(self.waveform,'position',value),self.waveform.update()))
        self.capture_page=scroll(page)
        self.tabs.addTab(self.capture_page,'8 路采集')

    def build_upgrade(self):
        page=QWidget();layout=QVBoxLayout(page)
        hint=QLabel('选择签名 .bin。开始后停止采集与输出，再上传、校验、重启并确认镜像；无需 BOOTSEL。');hint.setWordWrap(True);layout.addWidget(hint)
        row=QHBoxLayout();self.image_path=QLineEdit();self.image_path.setReadOnly(True);self.image_path.setPlaceholderText('尚未选择固件');row.addWidget(self.image_path,1);row.addWidget(button('选择 .bin',self.choose_firmware));layout.addLayout(row)
        self.image_details=QLabel();layout.addWidget(self.image_details)
        form=QFormLayout();self.upgrade_transport=combo(['USB CDC','Wi-Fi · SMP/UDP 1337']);self.host=QLineEdit();self.host.setPlaceholderText('设备 IPv4 地址或主机名');self.host.setEnabled(False)
        self.upgrade_transport.currentIndexChanged.connect(lambda index:self.host.setEnabled(index==1));form.addRow('通道',self.upgrade_transport);form.addRow('Wi-Fi 地址',self.host);layout.addLayout(form)
        self.upgrade_progress=QProgressBar();self.upgrade_progress.setValue(0);layout.addWidget(self.upgrade_progress)
        start=button('停止采集与输出并升级',self.start_upgrade,True);start.setEnabled(False);self.controls.append(start);layout.addWidget(start)
        note=QLabel('升级后 RAM 中的输出配置和采集记录会清除。Wi-Fi 仅用于 OTA，控制和采集读取仍使用 USB。');note.setWordWrap(True);layout.addWidget(note);layout.addStretch();self.tabs.addTab(page,'固件升级')

    def build_uart(self):
        page=QWidget();layout=QVBoxLayout(page)
        hint=QLabel('UART1 后台日志：GP8 TX → 3.3 V USB 转串口 RX，共地，115200 8N1。与 USB CDC 控制口不同。');hint.setWordWrap(True);layout.addWidget(hint)
        row=QHBoxLayout();self.uart_path=QLineEdit();self.uart_path.setPlaceholderText('/dev/ttyUSB0 或 COM3');row.addWidget(self.uart_path,1)
        self.uart_button=button('打开日志口',self.toggle_uart);row.addWidget(self.uart_button);row.addWidget(button('清空',lambda:self.uart_view.clear()));layout.addLayout(row)
        self.uart_view=QPlainTextEdit();self.uart_view.setReadOnly(True);self.uart_view.setMaximumBlockCount(2000);mono(self.uart_view);layout.addWidget(self.uart_view,1);self.tabs.addTab(page,'串口日志')

    def log(self,text):
        if not self.closing:self.log_view.appendPlainText(datetime.now().strftime('%H:%M:%S')+'  '+text)
    def message(self,text,error=False):
        self.notice.setText(text);self.notice.setVisible(bool(text));self.notice.setStyleSheet('color:#c03935;' if error else '')
    def set_busy(self,busy,title=''):
        self.busy=busy
        self.connect_button.setEnabled(not busy);self.port.setEnabled(not busy and not self.connected);self.refresh_button.setEnabled(not busy and not self.connected)
        for control in self.controls:control.setEnabled(self.connected and not busy)
        if self.streaming:
            self.capture_buttons[0].setEnabled(False);self.capture_buttons[2].setEnabled(False)
        self.capture_mode.setEnabled(not self.streaming and not busy)
        if title:self.operation.setText(title)
    def submit(self,title,fn,done=None,poll=False):
        if self.closing or (self.busy and not poll):return
        if not poll:self.set_busy(True,title)
        future=self.worker.submit(fn)
        def completed(task):
            try:result,error=task.result(),None
            except Exception as exc:result,error=None,exc
            if not self.closing:self.bridge.finished.emit(title,result,error,done,poll)
        future.add_done_callback(completed)
    def finished(self,title,result,error,done,poll):
        if poll:self.poll_pending=False
        if self.closing:return
        if not poll:self.set_busy(False)
        if error:
            if title=='连续采集数据块':self.streaming=False;self.set_busy(self.busy)
            self.message(title+'：'+str(error),True);self.log(title+'：'+str(error))
            if title=='在线升级固件':self.connection_changed(False)
            elif isinstance(error,(serial.SerialException,TimeoutError)) and not self.busy:
                self.submit('关闭失去响应的控制口',self.device.close,lambda _:self.connection_changed(False))
            return
        if not poll:self.operation.setText(title+' · 完成')
        if done:done(result)
    def progress(self,text,value):
        self.capture_state.setText(text)
        if value>=0:self.upgrade_progress.setValue(round(value*100))
    def refresh_ports(self):
        self.port.clear()
        if self.demo:self.port_paths=['demo'];self.port.addItem('离线模拟设备');return
        ports=sorted(list_ports.comports(),key=lambda p:(p.product!='Signals development',p.device))
        self.port_paths=[p.device for p in ports]
        for p in ports:self.port.addItem(p.device+' · '+(p.product or p.description or '串口'))
        if not ports:self.port.addItem('未发现串口')
    def toggle_connection(self):
        if self.connected:self.submit('断开控制口（独立任务继续）',self.device.close,lambda _:self.connection_changed(False));return
        if not self.port_paths:self.message('请连接 Pico 后刷新串口列表。',True);return
        path=self.port_paths[self.port.currentIndex()]
        if self.uart_port and Path(path).resolve()==Path(self.uart_port).resolve():self.message('控制口和日志口不能相同。',True);return
        def opened(result):
            info,state=result;self.connection_changed(True);self.update_status(state);self.message('已连接 · 固件 '+info.get('version','未知')+'；输出未更改。')
        self.submit('连接设备',lambda:self.device.open(path),opened)
    def connection_changed(self,connected):
        self.connected=connected;self.connect_button.setText('断开连接' if connected else '连接设备');self.set_busy(False)
        if not connected:self.streaming=False;self.capture_read_attempted=None
        if not connected:self.status_line.setText('未连接；板端独立任务可能仍在运行。');self.live_payload.setPlainText('连接后重新读取 MCU 载荷')
    def poll(self):
        if self.connected and not self.streaming and not self.busy and not self.poll_pending:
            self.poll_pending=True;self.submit('读取状态',self.device.status,self.update_status,poll=True)
    def update_status(self,state):
        self.last_status=dict(state)
        protocol=state.get('protocol',state.get('mode','none'))
        self.status_line.setText(('模拟连接' if self.demo else 'USB 已连接')+f"   |   {protocol} · {state.get('output','—')}   |   帧数 {state.get('frames_sent','—')}   |   流程 {state.get('program','—')} / PC {state.get('program_pc','—')}   |   Wi-Fi {state.get('wifi_ipv4','none')}")
        self.status_line.setToolTip(json.dumps(state,ensure_ascii=False,indent=2))
        payload=state.get('next_data','');counter='计数器关闭'
        if state.get('counter')=='on':counter=f"字段 +{state.get('offset','?')} / {state.get('width','?')} B / {state.get('order','?')} · 步长 {state.get('step','?')} · 当前值 {state.get('next','?')}"
        self.live_details.setText(describe_output(state)+' · '+counter+' · '+datetime.now().strftime('%H:%M:%S'))
        value=hexdump(payload) if payload else '设备没有数据载荷；地址诊断仅生成地址与 ACK 时隙。'
        if self.live_payload.toPlainText()!=value:self.live_payload.setPlainText(value)
        address=state.get('wifi_ipv4','none')
        if address!='none' and not self.host.text():self.host.setText(address)
        if 'capture' in state:self.capture_state.setText(f"板端采集 {state['capture']} · 编号 {state.get('capture_id','?')} · 错误 {state.get('capture_error','0')} · {state.get('capture_bytes','0')} B / {state.get('capture_codec','—')}")
        elif self.connected:self.capture_state.setText('当前固件尚不支持采集，需要升级到 0.11.0。')
        if state.get('error','0')!='0':self.message('输出错误 '+state['error']+'，请检查载荷范围与接线。',True)
        identity=state.get('capture_id')
        if (self.connected and not self.streaming and not self.busy and
                state.get('capture')=='done' and state.get('capture_mode')!='ring' and
                state.get('capture_error','0')=='0' and identity is not None and
                identity!=self.capture_read_attempted):
            self.read_capture(automatic=True)
    def page_changed(self,index):
        capture=index==2;self.heading.setVisible(not capture);self.pins.setVisible(not capture);self.monitor.setVisible(not capture)

    def filter_protocols(self,text):
        for index,protocol in enumerate(PROTOCOLS):self.protocol_list.item(index).setHidden(text.casefold() not in (protocol+' '+TITLES[protocol]).casefold())
    def select_protocol(self,protocol):self.protocol_list.setCurrentRow(PROTOCOLS.index(protocol))
    def protocol_selected(self,index):
        if index<0:return
        if self.protocol:
            try:self.drafts[self.protocol]=self.document()
            except (ValueError,KeyError) as error:
                previous=PROTOCOLS.index(self.protocol);self.protocol_list.blockSignals(True);self.protocol_list.setCurrentRow(previous);self.protocol_list.blockSignals(False);self.message(str(error),True);return
        self.show_document(self.drafts.get(PROTOCOLS[index],default_document(PROTOCOLS[index])))
    def show_document(self,source):
        self.base=copy.deepcopy(source);self.protocol=source['protocol'];self.protocol_title.setText(TITLES[self.protocol])
        self.pins.setText('    '.join(f'GP{i}  {signal}' for i,signal in enumerate(PINS.get(self.protocol,('DATA','—','—','触发')))))
        self.config_widgets={}
        while self.settings_form.rowCount():self.settings_form.removeRow(0)
        for key,title,default,low,high in SCHEMAS[self.protocol]:
            value=source.get('config',{}).get(key,default)
            if type(default) is bool:widget=QCheckBox();widget.setChecked(value)
            elif isinstance(low,list):widget=combo(low);widget.setCurrentIndex(low.index(value))
            else:widget=spin(value,low,high)
            self.settings_form.addRow(title,widget);self.config_widgets[key]=widget
        self.payload.setPlainText(source.get('data',''));self.payload.setEnabled(self.protocol!='i2c-scope');self.payload_hint.setText(HINTS.get(self.protocol,'原始数据，最多 256 字节，允许空格和换行。'))
        counter=source.get('counter',{});self.counter_enabled.setChecked(bool(counter));self.counter_box.setEnabled(self.protocol!='i2c-scope');self.counter_fields.setEnabled(bool(counter))
        for key,widget in self.counter_widgets.items():widget.setValue(counter.get(key,0 if key=='offset' else 1))
        self.counter_order.setCurrentIndex(int(counter.get('order','le')=='be'))
        self.set_steps(source['steps'])
        for i,path in enumerate(self.preset_files):
            if json.loads(path.read_text(encoding='utf-8'))==source:self.preset.setCurrentIndex(i);break
        self.message('')
    def document(self):
        source=copy.deepcopy(self.base);config=source.setdefault('config',{})
        for key,title,default,low,high in SCHEMAS[self.protocol]:
            widget=self.config_widgets[key]
            config[key]=widget.isChecked() if type(default) is bool else widget.currentData() if isinstance(low,list) else widget.value()
        if self.protocol!='i2c-scope':source['data']=self.payload.toPlainText().strip()
        if self.counter_enabled.isChecked() and self.protocol!='i2c-scope':
            source['counter']={key:widget.value() for key,widget in self.counter_widgets.items()};source['counter']['order']=self.counter_order.currentText()
        else:source.pop('counter',None)
        source['steps']=self.steps();return source
    def import_document(self,source):
        validate(source);self.drafts[source['protocol']]=copy.deepcopy(source)
        self.protocol_list.blockSignals(True);self.select_protocol(source['protocol']);self.protocol_list.blockSignals(False);self.show_document(source)
    def load_preset(self):
        try:self.import_document(json.loads(self.preset_files[self.preset.currentIndex()].read_text(encoding='utf-8')));self.message('示例已载入草稿，尚未下载。')
        except (OSError,ValueError,KeyError) as error:self.message(str(error),True)
    def import_file(self):
        path,_=QFileDialog.getOpenFileName(self,'导入流程',str(ROOT/'examples'),'流程 (*.json)')
        if path:
            try:self.import_document(json.loads(Path(path).read_text(encoding='utf-8')));self.message('已导入 '+path+'；尚未下载。')
            except (OSError,ValueError,KeyError) as error:self.message(str(error),True)
    def export_file(self):
        try:source=self.document();validate(source)
        except (ValueError,KeyError) as error:self.message(str(error),True);return
        path,_=QFileDialog.getSaveFileName(self,'导出流程',self.protocol+'-flow.json','流程 (*.json)')
        if path:
            try:Path(path).write_text(json.dumps(source,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');self.message('已导出 '+path)
            except OSError as error:self.message(str(error),True)
    def set_steps(self,steps):
        self.flow.setRowCount(0)
        for row in steps:
            index=self.flow.rowCount();self.flow.insertRow(index)
            op=combo(['send','wait','step','jump','data']);op.setCurrentText(row['op']);self.flow.setCellWidget(index,0,op)
            first=str(row.get({'wait':'ms','jump':'target','data':'hex'}.get(row['op'],''),''))
            self.flow.setItem(index,1,QTableWidgetItem(first));self.flow.setItem(index,2,QTableWidgetItem(str(row.get('count',''))))
            op.currentTextChanged.connect(lambda _,widget=op:self.update_flow_row(widget));self.update_flow_row(op)
        self.flow.setVerticalHeaderLabels([str(i) for i in range(len(steps))])
    def update_flow_row(self,widget):
        index=next((i for i in range(self.flow.rowCount()) if self.flow.cellWidget(i,0) is widget),None)
        if index is None:return
        op=widget.currentText()
        for column,enabled in [(1,op in ('wait','jump','data')),(2,op=='jump')]:
            item=self.flow.item(index,column)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled|Qt.ItemFlag.ItemIsSelectable|(Qt.ItemFlag.ItemIsEditable if enabled else Qt.ItemFlag.NoItemFlags))
            item.setToolTip(('毫秒' if op=='wait' else '目标索引（从 0 开始）' if op=='jump' else '同长度 HEX 载荷') if column==1 else '跳转次数；0 为无限')
    def steps(self):
        result=[]
        for i in range(self.flow.rowCount()):
            op=self.flow.cellWidget(i,0).currentText();row={'op':op};first=self.flow.item(i,1).text()
            if op=='wait':row['ms']=int(first)
            if op=='jump':row.update(target=int(first),count=int(self.flow.item(i,2).text()))
            if op=='data':row['hex']=first.strip()
            result.append(row)
        return result
    def add_instruction(self,op):
        try:
            steps=self.steps()
            if len(steps)>=64:raise ValueError('最多 64 条指令')
            row={'op':op}
            if op=='wait':row['ms']=100
            if op=='jump':row.update(target=0,count=0)
            if op=='data':row['hex']=self.payload.toPlainText().strip()
            steps.append(row);self.set_steps(steps);self.flow.selectRow(len(steps)-1)
        except ValueError as error:self.message(str(error),True)
    def move_instruction(self,direction):
        index=self.flow.currentRow();target=index+direction
        if index<0 or not 0<=target<self.flow.rowCount():return
        try:
            steps=self.steps();steps.insert(target,steps.pop(index));self.set_steps(steps);self.flow.selectRow(target)
        except ValueError as error:self.message(str(error),True)
    def remove_instruction(self):
        index=self.flow.currentRow()
        if index>=0:self.flow.removeRow(index);self.flow.setVerticalHeaderLabels([str(i) for i in range(self.flow.rowCount())])
    def generate_loop(self):
        try:self.show_document(simple_loop(self.document(),self.gap.value()));self.tabs.setCurrentIndex(1);self.message('已生成循环草稿；受限字段请使用有界循环与 DATA 复位。')
        except (ValueError,KeyError) as error:self.message(str(error),True)
    def check_document(self):
        try:_,_,steps=validate(self.document());self.message(f'校验通过 · {len(steps)} 条指令；尚未下载。')
        except (ValueError,KeyError) as error:self.message(str(error),True)
    def deploy(self,action):
        try:source=self.document();source=single(source) if action=='single' else source;validate(source)
        except (ValueError,KeyError) as error:self.message(str(error),True);return
        self.message('');self.submit({'single':'单次发送','load':'下载并回读流程','run':'下载并运行'}[action],lambda:self.device.deploy(source,action!='load'),self.update_status)
    def read_program(self):
        def received(result):
            source,state=result
            if self.protocol!=source['protocol']:
                try:self.drafts[self.protocol]=self.document()
                except (ValueError,KeyError):pass
            self.import_document(source);self.update_status(state);self.tabs.setCurrentIndex(1)
            self.message(f"已从设备载入 {TITLES[source['protocol']]} · {len(source['steps'])} 条指令；载荷为读取时当前值，重新下载从指令 0 开始；板端运行状态未更改。")
        self.submit('从设备读取发送程序',self.device.read_program,received)
    def stop_output(self,release=False):self.submit('停止并释放引脚' if release else '停止输出',lambda:self.device.stop(release),self.update_status)

    def pretrigger_changed(self):
        if self.capture_pre.currentIndex() and self.capture_trigger.currentIndex()==0:self.capture_trigger.setCurrentIndex(1)
        self.capture_mode_changed()
    def capture_mode_changed(self):
        previous=self.capture_rate.currentData();continuous=self.capture_mode.currentIndex()==0
        rates=STREAM_RATES if continuous else SCOPE_RATES if self.capture_pre.currentIndex() else RATES
        self.capture_rate.clear()
        for rate in rates:
            self.capture_rate.addItem(f'{rate//1000} kS/s' if rate<1000000 else f'{rate//1000000} MS/s',rate)
        selected=previous if previous in rates else 10000 if continuous else 1000000
        self.capture_rate.setCurrentIndex(self.capture_rate.findData(selected))
        self.capture_samples.setEnabled(not continuous);self.capture_pre.setEnabled(not continuous);self.capture_path.setEnabled(continuous);self.capture_choose.setEnabled(continuous)
    def choose_stream_file(self):
        path,_=QFileDialog.getSaveFileName(self,'选择连续记录文件','capture.sigstream','Signals stream (*.sigstream)')
        if path:self.capture_path.setText(path)
    def start_capture(self):
        if self.streaming:self.message('请先停止当前连续记录。',True);return
        rate=self.capture_rate.currentData();samples=self.capture_samples.value();pre=(0,10,50)[self.capture_pre.currentIndex()]
        trigger=('immediate','rising','falling')[self.capture_trigger.currentIndex()]
        args=(trigger,self.capture_channel.currentIndex(),self.capture_timeout.value(),('none','up','down')[self.capture_pull.currentIndex()])
        if self.capture_mode.currentIndex()==0:
            path=self.capture_path.text().strip()
            if not path:
                directory=ROOT/'build/capture';directory.mkdir(parents=True,exist_ok=True)
                path=str(directory/('stream-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.sigstream'))
            def started(state):
                self.streaming=True;self.stream_display_at=0;self.record=None;self.waveform.set_record(None)
                self.capture_options.setChecked(False);self.update_status(state);self.set_busy(False)
                self.message('正在连续记录：'+Path(path).name+'；界面仅显示最近 65536 点。')
            self.submit('启动环形连续记录',lambda:self.device.capture_stream_start(rate,*args,path=path),started)
        else:self.submit('启动单次采集（输出继续）',lambda:self.device.capture_start(rate,samples,*args,pre=pre),self.update_status)
    def poll_stream(self):
        if self.connected and self.streaming and not self.busy and not self.poll_pending:
            self.poll_pending=True;self.submit('连续采集数据块',self.device.capture_stream_poll,self.stream_updated,poll=True)
    def stream_updated(self,result):
        record=result['record']
        if record is not None:self.record=record
        now=time.monotonic()
        if result['done'] or now-self.stream_display_at>=.1:
            self.stream_display_at=now
            if self.record:self.waveform.set_record(self.record);self.zoom.setValue(1);self.position.setValue(0)
            duration=result['samples']*(self.record.period if self.record else 0)
            self.capture_summary.setText(f"实收 {result['received']:,} 点 · 时间 {duration:.3f} s · 缺失 {result['lost']:,} 点 / {result['gap_count']} 段 · 积压 {result['queued']} 块")
            self.capture_summary.setToolTip('完整记录文件：'+str(result['path']))
            missing=result['lost']*(self.record.period if self.record else 0)
            self.capture_state.setText(f"环形采集 {result['state']} · 错误 {result['error']} · 累计死区 {missing*1000:.3f} ms · 序号 / CRC 通过")
        if result.get('gap'):
            gap=result['gap'];period=self.record.period
            self.message(f"缓冲覆盖：缺失样本 [{gap['first']}, {gap['first']+gap['samples']})，死区 {gap['samples']*period*1000:.3f} ms；采样继续。")
        if result['done']:
            self.streaming=False;self.set_busy(False)
            self.message(('连续记录已停止并保存：' if not result['error'] else f"连续记录中断，错误 {result['error']}；已保存中断前的数据：")+str(result['path']),bool(result['error']))
            self.poll()
    def stop_capture(self):self.submit('停止采集（输出继续）',self.device.capture_stop,self.update_status)
    def read_capture(self,automatic=False):
        if self.busy or self.streaming or not self.connected:return
        # Mark before submitting, including failures: polling must not repeatedly
        # download the same result or retry a failed transfer without user action.
        self.capture_read_attempted=self.last_status.get('capture_id')
        def received(record):
            self.show_record(record)
            self.message(f"{'已自动读取' if automatic else '已读取'}采集 #{record.metadata.get('capture_id','?')} · {record.samples:,} 点 · CRC 校验通过。")
        self.submit('自动读取并校验采集数据' if automatic else '读取并校验采集数据',lambda:self.device.capture_read(lambda value:self.bridge.progress.emit(f'读取结果 {value*100:.0f}%',-1)),received)
    def show_record(self,record):
        self.record=record;self.waveform.set_record(record);self.zoom.setValue(1);self.position.setValue(0)
        self.capture_options.setChecked(False)
        self.capture_summary.setText(f"起始样本 {record.metadata.get('capture_first','0')} · 文件状态 {record.metadata.get('capture_file_state','单次/快照')} · 记录 #{record.metadata.get('capture_id','?')} · {record.rate:,.2f} S/s · {record.samples:,} 点 · {record.samples*record.period*1000:.3f} ms · {record.codec} {len(record.data):,} B（{100*len(record.data)/record.samples:.2f}%）· CRC 通过")
        if int(record.metadata.get('capture_pre_percent','0')):
            before=int(record.metadata['capture_trigger_index'])
            self.capture_summary.setText(f"预触发 {record.metadata['capture_pre_percent']}% · 触发前 {before:,} 点 / 触发后 {record.samples-before:,} 点 · {record.rate:,.2f} S/s · T = 0 · CRC 通过")
        missing=int(record.metadata.get('capture_lost','0'))
        if missing:
            self.capture_summary.setText(f"文件记录 · 实收 {record.metadata.get('capture_received','?')} 点 · 缺失 {missing:,} 点 / {record.metadata.get('capture_gap_count','?')} 段 · 死区 {missing*record.period*1000:.3f} ms · 红色区域没有有效样本")
        self.capture_summary.setToolTip(self.capture_summary.text())
        self.tabs.setCurrentIndex(2)
    def open_capture(self,path=None):
        if self.streaming:self.message('请先停止连续记录，再打开文件。',True);return
        if not path:path,_=QFileDialog.getOpenFileName(self,'打开采集文件','','Signals capture (*.sigcap *.sigstream)')
        if path:self.submit('读取采集文件',lambda:Record.load(path),self.show_record)
    def save_capture(self):
        if self.record is None:self.message('请先读取采集结果或打开文件。',True);return
        path,_=QFileDialog.getSaveFileName(self,'保存无损采集文件','capture.sigcap','Signals capture (*.sigcap)')
        if path:
            record=self.record;self.submit('保存无损采集文件',lambda:record.save(path),lambda _:self.message('已保存 '+path))

    def choose_firmware(self):
        path,_=QFileDialog.getOpenFileName(self,'选择签名固件',str(ROOT/'build/ota/firmware/zephyr'),'签名固件 (*.bin)')
        if path:
            try:_,version=image_identity(Path(path).read_bytes());self.image_path.setText(path);self.image_details.setText(f'版本 {version} · {Path(path).stat().st_size:,} 字节')
            except (OSError,ValueError) as error:self.message(str(error),True)
    def start_upgrade(self):
        try:
            if self.demo:raise ValueError('模拟模式不执行升级。')
            if not self.image_path.text():raise ValueError('请先选择签名 .bin 文件。')
            path=Path(self.image_path.text());_,version=image_identity(path.read_bytes())
            wireless=self.upgrade_transport.currentIndex()==1;host=self.host.text().strip()
            if wireless and (not host or not re.fullmatch(r'[A-Za-z0-9.:-]+',host)):raise ValueError('请输入有效设备地址。')
            port=self.port_paths[self.port.currentIndex()]
        except (ValueError,OSError) as error:self.message(str(error),True);return
        self.streaming=False
        self.message('升级期间保持供电；升级后输出配置和采集记录需重新加载。');self.upgrade_progress.setValue(0)
        def upgrade():
            self.device.capture_stop();self.device.stop();self.device.close()
            command=[sys.executable,'-u',str(ROOT/'tools/update.py'),'--host' if wireless else '--port',host if wireless else port,'update',str(path)]
            with subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True) as process:
                for line in process.stdout:
                    self.bridge.log.emit(line.rstrip());match=re.search(r'Uploaded (\d+)/(\d+)',line)
                    if match:self.bridge.progress.emit(line.rstrip(),int(match[1])/int(match[2]))
                if process.wait():raise RuntimeError('固件升级失败；请检查日志并重新连接。')
            return self.device.open(port)
        def complete(result):
            info,state=result;self.connection_changed(True);self.update_status(state);self.upgrade_progress.setValue(100);self.message('升级完成，镜像已确认 · '+info.get('version',version))
        self.submit('在线升级固件',upgrade,complete)

    def toggle_uart(self):
        if self.uart_thread is not None:self.uart_stop.set();self.uart_button.setEnabled(False);return
        path=self.uart_path.text().strip()
        if not path:self.message('请输入日志串口路径或 COM 编号。',True);return
        if self.connected and Path(path).resolve()==Path(self.port_paths[self.port.currentIndex()]).resolve():self.message('日志口不能与控制口相同。',True);return
        self.uart_port=path;self.uart_stop.clear();self.uart_path.setEnabled(False);self.uart_button.setText('关闭日志口')
        def read():
            error=''
            try:
                import codecs
                decoder=codecs.getincrementaldecoder('utf-8')(errors='replace')
                with serial.Serial(path,115200,timeout=.2,exclusive=True) as dev:
                    while not self.uart_stop.is_set():
                        data=dev.read(2048)
                        if data and not self.closing:self.bridge.uart.emit(decoder.decode(data))
            except (OSError,serial.SerialException) as exc:error=str(exc)
            if not self.closing:self.bridge.uartClosed.emit(error)
        self.uart_thread=threading.Thread(target=read,name='signals-uart',daemon=True);self.uart_thread.start()
    def append_uart(self,text):
        from PyQt6.QtGui import QTextCursor
        cursor=self.uart_view.textCursor();cursor.movePosition(QTextCursor.MoveOperation.End);cursor.insertText(text);self.uart_view.setTextCursor(cursor)
    def uart_closed(self,error):
        self.uart_thread=None;self.uart_port=None;self.uart_path.setEnabled(True);self.uart_button.setEnabled(True);self.uart_button.setText('打开日志口')
        if error:self.message(error,True)
    def closeEvent(self,event):
        if self.busy:self.message('操作进行中，请完成后关闭窗口。',True);event.ignore();return
        self.closing=True;self.timer.stop();self.stream_timer.stop();self.uart_stop.set();self.worker.submit(self.device.close);self.worker.shutdown(wait=False);event.accept()


def main():
    parser=argparse.ArgumentParser(description='Signals PyQt6 上位机')
    parser.add_argument('--demo',action='store_true',help='离线模拟，不打开硬件端口')
    parser.add_argument('--port',help='启动后连接指定 USB 控制口，仅查询状态')
    parser.add_argument('--capture-file',type=Path,help='打开已有 .sigcap 原始波形文件')
    args=parser.parse_args()
    app=QApplication([sys.argv[0]]);app.setApplicationName('Signals');app.setOrganizationName('Signals')
    window=Window(args.demo,args.port,args.capture_file);window.show()
    return app.exec()
