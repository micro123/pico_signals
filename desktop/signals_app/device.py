"""Serial operations. Only the GUI's single I/O worker calls this class."""
from .model import WAVE_PROTOCOLS, parse_status, validate
from .readback import document_from_device
from update import Client, SerialTransport
from capture import Record, StreamReader, StreamWriter, fetch, start_command, stream_command, pretrigger_points
from wifi_setup import command

REJECTED = ('rejected:', 'Expected:', 'Unknown command', 'Subcommands:', 'Cannot ')

class Device:
    def __init__(self, log=lambda text: None):
        self.transport = None
        self.capture_supported = False
        self.stream_supported = False
        self.scope_supported = False
        self.stream = None
        self.log = log

    def close(self):
        try:
            if self.stream and not self.stream.done:
                try:self.shell('signals capture stop',quiet=True)
                finally:self.stream.close('disconnected')
        finally:
            self.stream = None
            if self.transport:
                self.transport.close()
                self.transport = None

    def shell(self, text, expected=None, quiet=False):
        if self.transport is None:
            raise RuntimeError('请先连接 USB 控制口')
        reply = command(self.transport.dev, text)
        if not quiet:
            self.log('> '+text+'\n'+reply.strip())
        if any(word in reply for word in REJECTED) or (expected and expected not in reply):
            raise RuntimeError('设备拒绝命令：'+text+'\n'+reply.strip())
        return reply

    def open(self, port):
        self.close()
        try:
            self.transport = SerialTransport(port)
            self.shell('')
            info = self.shell('signals info', 'firmware=signals')
            if 'program_max=64' not in info:
                raise RuntimeError('当前固件不支持 64 条流程指令，请先升级')
            self.capture_supported = 'capture_channels=8' in info
            self.stream_supported = 'capture_stream_rates=' in info
            self.scope_supported = 'capture_pretrigger=10,50' in info
            return parse_status(info), self.status()
        except Exception:
            self.close()
            raise

    def status(self):
        state = parse_status(self.shell('signals status', 'output=', quiet=True))
        # Existing firmware exposes the live payload via program/counter status.
        # After STEP this is the next payload, not a capture of the last wire frame.
        # Chained batches commit the cursor at batch completion; hardware may
        # already be sending later prepared frames while status shows this cursor.
        state.update(parse_status(self.shell('signals program status', 'next_data=', quiet=True)))
        state.setdefault('next_data','')
        return state

    def deploy(self, source, run=True):
        # Full validation precedes every device mutation.
        protocol, config, instructions = validate(source)
        mode = 'wave' if protocol in WAVE_PROTOCOLS else 'i2c' if protocol == 'i2c-scope' else protocol
        changed = False
        try:
            self.shell('signals mode '+mode, 'mode='+mode)
            changed = True
            for text in config:
                self.shell(text)
            self.shell('signals program clear', 'program=empty')
            for index, text in enumerate(instructions):
                self.shell('signals program add '+text, f'program_steps={index+1}')
            listing = self.shell('signals program list')
            for index, text in enumerate(instructions):
                if f'{index} {text}' not in listing.splitlines():
                    raise RuntimeError(f'第 {index} 条指令回读不一致，未启动')
            self.shell('signals program check', 'program_check=ok')
            if run:
                self.shell('signals program run', 'accepted=program')
            return self.status()
        except Exception:
            if changed:
                try:
                    self.shell('signals program stop')
                except Exception:
                    pass
            raise

    def read_program(self):
        listing=self.shell('signals program list','program_steps=')
        state=self.status()
        return document_from_device(state,listing),state

    def stop(self, release=False):
        # mode none also stops non-program loops and releases every output pin.
        if release:
            self.shell('signals mode none', 'mode=none')
        else:
            self.shell('signals program stop')
        return self.status()

    def capture_start(self, rate, samples, trigger, channel, timeout, pull, pre=0):
        text=start_command(rate,samples,trigger,channel,timeout,pull,pre)
        if pre and not self.scope_supported:raise ValueError('预触发需要 0.13.0 或更新固件')
        if self.stream and not self.stream.done: raise ValueError('请先停止并读完当前连续记录')
        if not self.capture_supported: raise ValueError('采集功能需要 0.11.0 或更新固件')
        self.shell(text,'accepted=capture')
        return self.status()

    def capture_stop(self):
        if self.capture_supported:
            self.shell('signals capture stop')
        return self.status()

    def capture_read(self, progress=lambda value:None):
        if not self.capture_supported: raise ValueError('当前固件不支持采集')
        meta=parse_status(self.shell('signals capture status',quiet=True))
        return fetch(Client(self.transport),meta,progress)

    def capture_stream_start(self, rate, trigger, channel, timeout, pull, path=None):
        text=stream_command(rate,trigger,channel,timeout,pull)
        if not self.stream_supported:raise ValueError('环形连续采集需要 0.12.0 或更新固件')
        if self.stream and not self.stream.done:raise ValueError('请先停止当前连续记录')
        writer=StreamWriter(path) if path else None
        try:
            state=parse_status(self.shell(text,'accepted=capture'))
            self.stream=StreamReader(Client(self.transport),state['capture_id'],writer)
            return state
        except Exception:
            if writer:writer.close()
            raise
    def capture_stream_poll(self):
        if not self.stream:raise ValueError('尚未启动连续记录')
        try:return self.stream.poll()
        except Exception:
            try:self.shell('signals capture stop',quiet=True)
            finally:self.stream.close('host-error')
            raise


class DemoDevice:
    """Explicit offline simulator, never opens a serial device."""
    def __init__(self, log=lambda text: None):
        self.log = log
        self.capture_supported = True
        self.stream_supported = True
        self.scope_supported = True
        self.stream = None
        self.transport = None
        self.state = {'output':'idle', 'mode':'none', 'frames_sent':'0', 'bytes_sent':'0',
                      'program':'empty', 'program_pc':'0', 'program_executed':'0',
                      'error':'0', 'heartbeat_ticks':'0', 'wifi_ipv4':'none', 'standalone':'off', 'next_data':''}
    def open(self, port):
        self.log('模拟设备已连接；所有操作仅在本机演示。')
        return {'version':'模拟 0.15.0'}, self.status()
    def close(self):
        if self.stream and not self.stream.done:self.stream.close('disconnected')
    def status(self):
        self.state['heartbeat_ticks'] = str(int(self.state['heartbeat_ticks'])+2)
        if self.state['output'] == 'running':
            self.state['frames_sent'] = str(int(self.state['frames_sent'])+10)
            self.state['program_executed'] = str(int(self.state['program_executed'])+30)
        return dict(self.state)
    def deploy(self, source, run=True):
        validate(source)
        import copy
        self.document=copy.deepcopy(source)
        self.state['next_data'] = source.get('data','')
        self.state.update(mode='wave' if source['protocol'] in WAVE_PROTOCOLS else source['protocol'],
                          protocol=source['protocol'], output='running' if run else 'configured',
                          program='running' if run else 'ready', standalone='on', error='0')
        self.log('模拟下载并回读 '+str(len(source['steps']))+' 条指令')
        return self.status()
    def read_program(self):
        import copy
        if not hasattr(self,'document') or self.state['mode']=='none':
            raise ValueError('板端尚无可读取的发送流程')
        source=copy.deepcopy(self.document)
        if source['protocol']!='i2c-scope':source['data']=self.state['next_data']
        validate(source)
        return source,self.status()
    def stop(self, release=False):
        self.state.update(output='idle' if release else 'configured',program='stopped')
        if release:
            self.state['mode'] = 'none'
            self.state['protocol'] = 'none'
            self.state['next_data'] = ''
        return self.status()

    def capture_start(self, rate, samples, trigger, channel, timeout, pull, pre=0):
        start_command(rate,samples,trigger,channel,timeout,pull,pre)
        import zlib
        before=pretrigger_points(samples,pre)
        raw=bytes((((i-before)//16)&1)^(1 if pre and trigger=='rising' else 0) for i in range(samples))
        identity=str(int(self.state.get('capture_id','0'))+1)
        self.record=Record({'capture':'done','capture_mode':'scope' if pre else 'finite','capture_id':identity,'capture_error':'0','capture_samples':str(samples),
            'capture_clock':str(rate*3),'capture_div256':'256','capture_cycles':'3',
            'capture_bytes':str(samples),'capture_crc':str(zlib.crc32(raw)),'capture_codec':'raw8',
            'capture_trigger':trigger,'capture_trigger_channel':str(channel),
            'capture_pre_percent':str(pre),'capture_trigger_index':str(before)},raw)
        self.state.update(self.record.metadata)
        return self.status()
    def capture_stop(self):
        if self.stream:self.state['capture']='stopped'
        return self.status()
    def capture_stream_start(self, rate, trigger, channel, timeout, pull, path=None):
        stream_command(rate,trigger,channel,timeout,pull)
        import time,zlib
        self.state.update(capture='sampling',capture_mode='ring',capture_id='1')
        started=time.monotonic()
        def request(group,op,args):
            sequence=args['ack'];first=sequence*2048
            available=first+2048<=int((time.monotonic()-started)*rate)
            if self.state['capture']=='stopped':available=False
            raw=bytes(((i//max(1,rate//2000))&1) for i in range(first,first+2048)) if available else b''
            return {'id':1,'seq':sequence,'first':first,'data':raw,'codec':'raw8',
                'crc':zlib.crc32(raw),'clock':rate*3,'div256':256,'rate':rate,
                'state':self.state['capture'],'error':0,'queued':1 if available else 0}
        from types import SimpleNamespace
        self.stream=StreamReader(SimpleNamespace(request=request),1,StreamWriter(path) if path else None)
        return self.status()
    def capture_stream_poll(self):return self.stream.poll()
    def capture_read(self, progress=lambda value:None):
        if not hasattr(self,'record'): raise ValueError('请先启动模拟采集')
        progress(1)
        return self.record
