#!/usr/bin/env python3
"""Configure fixed GP10..GP17 acquisition and save lossless .sigcap archives."""
import argparse
import cbor2
import bisect
import json
from pathlib import Path
import struct
import time
import zipfile
import zlib
from update import Client, connect
from wifi_setup import command

GROUP = 0x5343
MAX_SAMPLES = 65536
BLOCK_SAMPLES = 2048
STREAM_RATES = (1000,2000,5000,10000,20000)
STREAM_MAGIC = b"SIGSTRM\x02"
STREAM_MAGICS = (b"SIGSTRM\x01", STREAM_MAGIC)
RATES = (1000,2000,5000,10000,20000,50000,100000,200000,500000,1000000,2000000,5000000,10000000)
SCOPE_RATES = tuple(rate for rate in RATES if rate<=1000000)


def fields(reply):
    import re
    return dict(re.findall(r'\b([a-z][a-z0-9_]*)=([^\s]*)',reply.replace('signals>','')))


def start_command(rate, samples, trigger='immediate', channel=0, timeout=5000, pull='none', pre=0):
    if type(rate) is not int or rate not in RATES:
        raise ValueError('请选择固定采样率：'+', '.join(str(value) for value in RATES))
    if type(samples) is not int or not 4 <= samples <= MAX_SAMPLES or samples % 4:
        raise ValueError('采样点数必须为 4～65536，且为 4 的倍数')
    if trigger not in ('immediate','rising','falling') or type(channel) is not int or not 0<=channel<=7:
        raise ValueError('触发类型为 immediate/rising/falling，通道为 0～7')
    if type(timeout) is not int or not 100<=timeout<=60000 or pull not in ('none','up','down'):
        raise ValueError('触发超时范围 100～60000 ms；输入上拉 none/up/down')
    if type(pre) is not int or pre not in (0,10,50):raise ValueError('预触发比例为 0、10 或 50%')
    if pre:
        if rate not in SCOPE_RATES:raise ValueError('预触发请选择最高 1 MS/s 的固定档位')
        points=pretrigger_points(samples,pre)
        if trigger=='immediate' or not 0<points<samples:raise ValueError('预触发需要边沿触发，且触发前后至少保留 4 点')
        return f'signals capture scope {rate} {samples} {pre} {trigger} {channel} {timeout} {pull}'
    return f'signals capture start {rate} {samples} {trigger} {channel} {timeout} {pull}'


def pretrigger_points(samples, percent):return ((samples*percent+200)//400)*4


def stream_command(rate, trigger='immediate', channel=0, timeout=5000, pull='none'):
    start_command(rate,4,trigger,channel,timeout,pull)
    if rate not in STREAM_RATES: raise ValueError('连续模式请选择 1～20 kS/s 固定档位')
    return f'signals capture stream {rate} {trigger} {channel} {timeout} {pull}'


class Record:
    """Retain compact runs for plotting; only expand explicitly on export/test."""
    def __init__(self, metadata, data):
        self.metadata = dict(metadata)
        self.data = bytes(data)
        self.samples = int(metadata['capture_samples'])
        if not 4<=self.samples<=MAX_SAMPLES or self.samples%4:
            raise ValueError('无效的采样点数')
        self.codec = metadata['capture_codec']
        clock=int(metadata['capture_clock']); divider=int(metadata['capture_div256'])
        cycles=int(metadata.get('capture_cycles','3'))
        if clock<=0 or not 256<=divider<16777216 or cycles!=3:
            raise ValueError('无效的采样时钟参数')
        self.period = divider*cycles/(clock*256)
        self.rate = 1/self.period
        self.ends = []; self.values = []
        if self.codec=='raw8':
            if len(data)!=self.samples: raise ValueError('原始载荷长度错误')
            checksum=zlib.crc32(data)
        elif self.codec=='rle8':
            if not data or len(data)%3: raise ValueError('RLE 长度错误')
            total=0; checksum=0
            for offset in range(0,len(data),3):
                value,count=struct.unpack_from('<BH',data,offset)
                total+=count
                if count==0 or total>self.samples: raise ValueError('RLE 连续计数无效')
                self.ends.append(total); self.values.append(value)
                checksum=zlib.crc32(bytes([value])*count,checksum)
            if total!=self.samples: raise ValueError('RLE 采样点数不匹配')
        else: raise ValueError('未知采样编码：'+str(self.codec))
        if len(data)!=int(metadata['capture_bytes']) or checksum!=int(metadata['capture_crc']):
            raise ValueError('采集数据 CRC 或长度不匹配')
        first=int(metadata.get('capture_first',0));previous=first
        self.mask=bytearray(b'\x01')*self.samples
        gaps=metadata.get('capture_gaps',[])
        if not isinstance(gaps,list):raise ValueError('无效缺失区间')
        for gap in gaps:
            if not isinstance(gap,dict) or type(gap.get('first')) is not int or type(gap.get('samples')) is not int:
                raise ValueError('无效缺失区间')
            begin=gap['first'];end=begin+gap['samples']
            if begin<previous or gap['samples']<=0 or end>first+self.samples:
                raise ValueError('缺失区间越界或重叠')
            self.mask[begin-first:end-first]=bytes(end-begin);previous=end

    def value(self, sample):
        if not 0<=sample<self.samples: raise IndexError(sample)
        if not self.mask[sample]:return None
        return self.data[sample] if self.codec=='raw8' else self.values[bisect.bisect_right(self.ends,sample)]

    def unpack(self):
        if self.codec=='raw8': return self.data
        out=bytearray(); start=0
        for end,value in zip(self.ends,self.values):
            out.extend(bytes([value])*(end-start)); start=end
        return bytes(out)

    def save(self, path):
        metadata=dict(self.metadata)
        metadata.update(format='signals-capture',format_version=1,
                        channels=[{'channel':i,'gpio':10+i} for i in range(8)])
        with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('metadata.json',json.dumps(metadata,ensure_ascii=False,indent=2))
            archive.writestr('samples.bin',self.data)

    @classmethod
    def load(cls, path):
        with open(path,'rb') as source:
            if source.read(len(STREAM_MAGIC)) in STREAM_MAGICS: return load_stream(path)
        with zipfile.ZipFile(path) as archive:
            if archive.getinfo('metadata.json').file_size>8192 or archive.getinfo('samples.bin').file_size>MAX_SAMPLES:
                raise ValueError('采集文件超出容量限制')
            meta=json.loads(archive.read('metadata.json'))
            if meta.get('format')!='signals-capture' or meta.get('format_version')!=1:
                raise ValueError('不支持的采集文件格式')
            if meta.get('channels')!=[{'channel':i,'gpio':10+i} for i in range(8)]:
                raise ValueError('采集通道映射不匹配')
            return cls(meta,archive.read('samples.bin'))


def fetch(client, metadata, progress=lambda value:None):
    if metadata.get('capture')!='done': raise ValueError('采集尚未完成')
    identity=int(metadata['capture_id']); size=int(metadata['capture_bytes'])
    if not 1<=size<=MAX_SAMPLES: raise ValueError('无效采集数据长度')
    data=bytearray()
    while len(data)<size:
        off=len(data)
        result=client.request(GROUP,0,{'id':identity,'off':off,'len':min(2048,size-off)})
        chunk=result.get('data')
        if result.get('id')!=identity or result.get('off')!=off or not isinstance(chunk,bytes) or not 1<=len(chunk)<=min(2048,size-off):
            raise ValueError('采集数据分块或编号不匹配')
        data.extend(chunk); progress(len(data)/size)
    return Record(metadata,data)



class StreamWriter:
    """Append-only bounded-size frames; a crash leaves prior blocks readable."""
    def __init__(self, path):
        self.path=Path(path)
        self.file=self.path.open('xb')
        self.file.write(STREAM_MAGIC);self.file.flush()
    def frame(self, payload):
        data=cbor2.dumps(payload)
        self.file.write(struct.pack('<I',len(data))+data);self.file.flush()
    def block(self, record, gap=None):
        self.frame({'type':'block','meta':record.metadata,'data':record.data,'gap':gap})
    def close(self, state='interrupted', error=0, total=0, received=None, lost=0, gaps=0):
        if self.file.closed:return
        try:self.frame({'type':'end','state':state,'error':error,'samples':total,
                        'received':total if received is None else received,'lost':lost,'gaps':gaps})
        finally:self.file.close()


class RollingWindow:
    """Keep a bounded time window; unknown samples have an explicit gap mask."""
    def __init__(self):
        self.raw=bytearray();self.end=0;self.received=0;self.lost=0;self.gap_count=0;self.gaps=[]
    def append(self, first, raw):
        missing=first-self.end;gap=None
        if missing<0:raise ValueError('采样块倒退或重叠')
        if missing:
            gap={'first':self.end,'samples':missing}
            self.raw.extend(bytes(min(missing,MAX_SAMPLES)))
            self.gaps.append(gap);self.lost+=missing;self.gap_count+=1
        self.raw.extend(raw);del self.raw[:-MAX_SAMPLES]
        self.end=first+len(raw);self.received+=len(raw)
        begin=self.end-len(self.raw)
        self.gaps=[{'first':max(item['first'],begin),
                    'samples':min(item['first']+item['samples'],self.end)-max(item['first'],begin)}
                   for item in self.gaps if item['first']+item['samples']>begin]
        return gap
    def record(self, metadata):
        meta=dict(metadata)
        meta.update(capture_samples=str(len(self.raw)),capture_bytes=str(len(self.raw)),
                    capture_crc=str(zlib.crc32(self.raw)),capture_codec='raw8',
                    capture_first=str(self.end-len(self.raw)),capture_gaps=self.gaps,
                    capture_total=str(self.end),capture_received=str(self.received),
                    capture_lost=str(self.lost),capture_gap_count=str(self.gap_count))
        return Record(meta,bytes(self.raw))


class StreamReader:
    def __init__(self, client, identity, writer=None):
        self.client=client;self.identity=int(identity);self.writer=writer
        self.sequence=0;self.window_data=RollingWindow();self.raw=self.window_data.raw;self.meta=None
        self.done=False;self.error=0;self.state='sampling';self.queued=0
    @property
    def total(self):return self.window_data.end
    def close(self, state='interrupted', error=0):
        if self.writer:self.writer.close(state,error,self.total,self.window_data.received,self.window_data.lost,self.window_data.gap_count)
        self.done=True
    def poll(self):
        if self.done: raise ValueError('连续记录已结束')
        reply=self.client.request(GROUP,1,{'id':self.identity,'ack':self.sequence})
        seq=reply.get('seq');lost=reply.get('lost',0)
        if reply.get('id')!=self.identity or type(seq) is not int or seq<self.sequence or type(lost) is not int or lost!=seq-self.sequence or reply.get('first')!=seq*BLOCK_SAMPLES:
            raise ValueError('连续采集编号/序号/样本位置不连续或缺少丢块说明')
        data=reply.get('data');self.state=reply.get('state');self.error=reply.get('error');self.queued=reply.get('queued')
        if not isinstance(data,bytes) or len(data)>BLOCK_SAMPLES or self.state not in ('armed','sampling','stopped','error') or type(self.error) is not int or type(self.queued) is not int or not 0<=self.queued<64:
            raise ValueError('无效连续采集响应')
        record=None;gap=None
        if data:
            if not self.queued:raise ValueError('连续采集队列长度不匹配')
            first=seq*BLOCK_SAMPLES
            meta={'capture':'done','capture_mode':'ring','capture_id':str(self.identity),
                'capture_samples':str(BLOCK_SAMPLES),'capture_bytes':str(len(data)),
                'capture_codec':reply.get('codec'),'capture_crc':str(reply.get('crc')),
                'capture_clock':str(reply.get('clock')),'capture_div256':str(reply.get('div256')),
                'capture_cycles':'3','capture_rate':str(reply.get('rate')),'capture_first':str(first)}
            block=Record(meta,data)
            if self.meta and any(meta[key]!=self.meta[key] for key in ('capture_clock','capture_div256','capture_rate')):
                raise ValueError('连续采样时基发生变化')
            if lost:gap={'first':self.total,'samples':lost*BLOCK_SAMPLES}
            # Commit gap and block in one frame so an interrupted write leaves a
            # valid prefix; never publish a gap before validating its next block.
            if self.writer:self.writer.block(block,gap)
            self.window_data.append(first,block.unpack());self.meta=meta
            self.sequence=seq+1;record=self.window()
        elif self.queued or lost:raise ValueError('队列或缺口非空但数据块为空')
        elif self.state not in ('sampling','armed'):
            self.close(self.state,self.error)
        return {'record':record,'state':self.state,'error':self.error,'queued':self.queued,
                'samples':self.total,'received':self.window_data.received,'lost':self.window_data.lost,
                'gap_count':self.window_data.gap_count,'gap':gap,
                'done':self.done,'path':str(self.writer.path) if self.writer else None}
    def window(self):return self.window_data.record(self.meta)


def load_stream(path):
    """Validate a complete journal, retaining a bounded display window and gaps."""
    window=RollingWindow();meta=None;end=None;timing=None
    with open(path,'rb') as source:
        magic=source.read(len(STREAM_MAGIC))
        if magic not in STREAM_MAGICS:raise ValueError('无效连续记录文件')
        while True:
            header=source.read(4)
            if not header:break
            if len(header)!=4:break
            size=struct.unpack('<I',header)[0]
            if not 1<=size<=8192:raise ValueError('连续记录帧长度错误')
            data=source.read(size)
            if len(data)!=size:break
            frame=cbor2.loads(data)
            if not isinstance(frame,dict) or end is not None:raise ValueError('连续记录帧顺序错误')
            if frame.get('type')=='end':
                end=frame
                if end.get('samples')!=window.end or end.get('received',window.end)!=window.received or end.get('lost',0)!=window.lost or end.get('gaps',0)!=window.gap_count:
                    raise ValueError('连续记录总点数或缺口统计不匹配')
            elif frame.get('type')=='block':
                block=Record(frame['meta'],frame['data'])
                current=tuple(block.metadata.get(key) for key in ('capture_id','capture_clock','capture_div256','capture_rate'))
                first=int(block.metadata.get('capture_first',-1));missing=first-window.end
                expected={'first':window.end,'samples':missing} if missing>0 else None
                if block.samples!=BLOCK_SAMPLES or block.metadata.get('capture_gaps') or first<window.end or first%BLOCK_SAMPLES or (timing is not None and timing!=current) or frame.get('gap')!=expected or (missing and magic!=STREAM_MAGIC):
                    raise ValueError('连续记录块不连续或缺少缺口标记')
                timing=current;meta=block.metadata;window.append(first,block.unpack())
            else:raise ValueError('未知连续记录帧')
    if meta is None:raise ValueError('文件没有完整的采样数据块')
    meta.update(capture_file_state=str(end.get('state')) if end else 'interrupted',
                capture_file_error=str(end.get('error')) if end else 'unknown')
    return window.record(meta)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port')
    parser.add_argument('--rate',type=int,choices=RATES,default=1000000)
    parser.add_argument('--samples',type=int,default=65536)
    parser.add_argument('--pretrigger',type=int,choices=(0,10,50),default=0)
    parser.add_argument('--seconds',type=float,default=10,help='连续记录时长，秒')
    parser.add_argument('--trigger',choices=['immediate','rising','falling'],default='immediate')
    parser.add_argument('--channel',type=int,default=0)
    parser.add_argument('--timeout',type=int,default=5000)
    parser.add_argument('--pull',choices=['none','up','down'],default='none')
    parser.add_argument('action',choices=['run','status','stop','read','stream'])
    parser.add_argument('file',nargs='?',type=Path)
    args=parser.parse_args(); args.host=None
    text=start_command(args.rate,args.samples,args.trigger,args.channel,args.timeout,args.pull,args.pretrigger)
    if args.action in ('run','read','stream') and args.file is None: parser.error('run/read/stream 需要输出文件')
    if args.action=='stream':
        if args.pretrigger:parser.error('预触发用于 run 单次窗口，不用于 stream')
        text=stream_command(args.rate,args.trigger,args.channel,args.timeout,args.pull)
        if not 0<args.seconds<=86400:parser.error('--seconds 必须为 0～86400 秒')
    client=connect(args)
    def shell(text):
        reply=command(client.transport.dev,text)
        if 'rejected:' in reply or 'Unknown command' in reply: raise RuntimeError(reply)
        return fields(reply)
    try:
        shell('')
        if args.action=='stop': print(shell('signals capture stop')); return
        if args.action=='stream':
            writer=StreamWriter(args.file);reader=None
            try:
                meta=shell(text);reader=StreamReader(client,meta['capture_id'],writer)
                deadline=time.monotonic()+args.seconds;stopping=False
                while not reader.done:
                    if not stopping and time.monotonic()>=deadline:
                        shell('signals capture stop');stopping=True
                    result=reader.poll()
                    if result['record'] is None and not result['done']:time.sleep(.005)
                print(json.dumps({key:value for key,value in result.items() if key!='record'},indent=2))
                if reader.error:raise RuntimeError('连续采集停止，错误 '+str(reader.error))
            finally:
                if reader and not reader.done:
                    try:shell('signals capture stop')
                    finally:reader.close()
                else:writer.close()
            return
        if args.action=='run':
            shell(text)
            end=time.monotonic()+args.timeout/1000+args.samples/1000+3
            while True:
                meta=shell('signals capture status')
                if meta.get('capture') not in ('sampling','armed','prefill'): break
                if time.monotonic()>end: raise TimeoutError('采集超时')
                time.sleep(.05)
        else: meta=shell('signals capture status')
        print(json.dumps(meta,indent=2))
        if args.action in ('run','read'):
            record=fetch(client,meta)
            record.save(args.file)
            print(f'Saved {record.samples} samples, {record.rate:g} samples/s, {record.codec}, {len(record.data)} stored bytes')
    finally: client.transport.close()

if __name__=='__main__': main()
