"""Decode actual production command streams; tests do not measure hardware edges."""

import ctypes
import errno
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from program import compile_flow


class Config(ctypes.Structure):
    _fields_=[('kind',ctypes.c_int),('rate',ctypes.c_uint32),('option',ctypes.c_uint32)]


class Buffer(ctypes.Structure):
    _fields_=[('words',ctypes.c_uint32*20000),('count',ctypes.c_size_t),
              ('cycles',ctypes.c_uint64),('error',ctypes.c_int)]


class Instruction(ctypes.Structure):
    _fields_=[('op',ctypes.c_int),('argument',ctypes.c_uint32),('count',ctypes.c_uint32),
              ('data_size',ctypes.c_size_t),('data',ctypes.c_uint8*256)]


class Program(ctypes.Structure):
    _fields_=[('instructions',Instruction*64),('remaining',ctypes.c_uint32*64),
              ('size',ctypes.c_size_t),('pc',ctypes.c_size_t),('executed',ctypes.c_uint64)]


class WaveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root=Path(__file__).resolve().parent.parent
        cls.temp=tempfile.TemporaryDirectory(prefix='signals-wave-')
        lib=Path(cls.temp.name)/'wave.so'
        subprocess.run([shutil.which('cc'),'-std=c11','-Wall','-Wextra','-Werror','-shared','-fPIC',
                        str(cls.root/'firmware/src/waveform.c'),str(cls.root/'firmware/src/modbus_frame.c'),
                        str(cls.root/'firmware/src/program.c'),
                        '-o',str(lib)],check=True,capture_output=True)
        cls.lib=ctypes.CDLL(str(lib))
        cls.lib.wave_build.argtypes=[ctypes.POINTER(Config),ctypes.c_void_p,ctypes.c_size_t,
                                     ctypes.c_uint,ctypes.POINTER(Buffer)]
        cls.lib.modbus_crc.argtypes=[ctypes.c_void_p,ctypes.c_size_t]
        cls.lib.modbus_crc.restype=ctypes.c_uint16
        cls.lib.modbus_frame.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p]
        cls.lib.wave_data_check.argtypes=[ctypes.POINTER(Config),ctypes.c_void_p,ctypes.c_size_t]
        cls.lib.program_next.argtypes=[ctypes.POINTER(Program)]
        cls.lib.program_next.restype=ctypes.POINTER(Instruction)

    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()

    def build(self,kind,rate,option,data):
        b=Buffer();c=Config(kind,rate,option)
        rc=self.lib.wave_build(ctypes.byref(c),data,len(data),2,ctypes.byref(b))
        self.assertEqual(rc,0,(kind,rate,option,rc))
        self.assertLessEqual(b.count,20000)
        words=list(b.words[:b.count]);self.assertEqual(words[-1]&0xffff,0xc022)
        self.assertTrue(all((w&0xfff0) in (0xe000,0xe080) for w in words[:-1]))
        events=[];time=0;outputs=0;directions=15
        odmask=3 if kind in (9,16,18) else 1 if kind==10 else 0
        inputs=odmask | (1 if kind==23 else 0)
        directions &= ~inputs
        self.words=words
        self.directions=[]
        for w in words[:-1]:
            ticks=(w>>16)+5
            if w&0x80:
                directions=w&15
            else:
                outputs=w&15
            self.assertEqual(outputs&directions&odmask,0) # No push-pull high on shared lines.
            value=(outputs&directions)|(~directions&inputs)
            self.directions.append(directions)
            events.append((time,value,ticks))
            time+=ticks
        self.assertEqual(time,b.cycles)
        self.assertEqual(events[-1][1]&8,0)
        self.assertEqual(events[0][1]&8,8)
        return events

    @staticmethod
    def changes(events,pin):
        last=0;out=[]
        for t,v,_ in events:
            x=(v>>pin)&1
            if x!=last:out.append((t,x));last=x
        return out

    def test_pwm_stepdir_counts_setup_and_duration(self):
        for hz in [1,1000,100000]:
            count=min(hz,4096)
            for duty in [10,500,990]:
                ev=self.build(0,hz,duty,count.to_bytes(4,'little'))
                edges=self.changes(ev,0)
                self.assertEqual(len(edges),count*2)
                period=(64000000+hz//2)//hz
                self.assertEqual([edges[i+2][0]-edges[i][0] for i in range(0,len(edges)-2,2)],
                                 [period]*(count-1))
                self.assertEqual(edges[1][0]-edges[0][0],period*duty//1000)
        for direction in [0,1]:
            ev=self.build(1,1000,direction,(5).to_bytes(4,'little'))
            self.assertEqual(len(self.changes(ev,0)),10)
            self.assertEqual(ev[0][1],12|(direction<<1))
            active=[v for _,v,_ in ev[1:-1]]
            self.assertTrue(all(v&2==direction<<1 and not v&4 for v in active))
            self.assertGreaterEqual(self.changes(ev,0)[0][0],384)
            self.assertEqual(ev[-1][1],4|(direction<<1))

    def test_encoder_gray_phases_and_index(self):
        for direction,expected in [(0,[1,3,2,0]),(1,[2,3,1,0])]:
            ev=self.build(2,1000,direction,(8).to_bytes(4,'little')+(4).to_bytes(4,'little'))
            states=[v for _,v,_ in ev[1:-1]]
            self.assertEqual([v&3 for v in states],expected*8)
            self.assertEqual([int(bool(v&4)) for v in states],[1]*4+[0]*12+[1]*4+[0]*12)
            previous=0
            for v in states:
                current=v&3;self.assertIn(current^previous,[1,2]);previous=current

    def test_i2s_ws_delay_and_big_endian_samples(self):
        for bits in [16,24,32]:
            size=bits//8
            values=[0x12345678>> (32-bits),(1<<bits)-1,0,1]
            data=b''.join(x.to_bytes(size,'big') for x in values)
            ev=self.build(3,48000,bits,data)
            rising=[v for t,v,d in ev if v&1]
            self.assertEqual(len(rising),1+bits*4)
            decoded=[]
            for w in range(4):
                sample=rising[1+w*bits:1+(w+1)*bits]
                decoded.append(sum(((v>>2)&1)<<(bits-1-i) for i,v in enumerate(sample)))
                self.assertEqual([(v>>1)&1 for v in sample], [w&1]*(bits-1)+[(w&1)^1])
            self.assertEqual(decoded,values)
            self.assertEqual(ev[0][1],10) # WS idle high, then boundary dummy WS low.
            self.assertEqual(ev[1][1],8)
            half=(64000000+48000*bits*2)//(48000*bits*4)
            times=[t for t,v,d in ev if v&1]
            self.assertEqual([b-a for a,b in zip(times,times[1:])],[half*2]*(len(times)-1))
            self.assertEqual(ev[-1][1],2)

    def test_manchester_and_differential_roundtrip(self):
        raw=bytes.fromhex('0055aaff')
        bits=[(v>>(7-b))&1 for v in raw for b in range(8)]
        for kind in [4,5]:
            for polarity in [0,1]:
                ev=self.build(kind,10000,polarity,raw)
                halves=[v&1 for _,v,_ in ev[1:-1]]
                self.assertEqual(len(halves),len(bits)*2)
                if kind==5:
                    self.assertEqual(ev[0][1]&1,polarity)
                    self.assertEqual(ev[-1][1]&1,polarity)
                previous=(ev[0][1]&1) if kind==5 else polarity;decoded=[]
                for i in range(0,len(halves),2):
                    a,b=halves[i:i+2];self.assertNotEqual(a,b)
                    decoded.append(a^polarity if kind==4 else int(a==previous))
                    previous=b
                self.assertEqual(decoded,bits)

    def test_ws2812_timing_reset_and_grb(self):
        raw=bytes.fromhex('0055aa')
        ev=self.build(8,800000,300,raw)
        self.assertEqual(ev[1],(64,8,19200))
        payload=ev[2:-2]
        self.assertEqual(len(payload),len(raw)*16)
        bits=[]
        for i in range(0,len(payload),2):
            _,high,h=payload[i];_,low,l=payload[i+1]
            self.assertEqual((high,low),(9,8));self.assertEqual(h+l,80)
            self.assertIn(h,[24,48]);bits.append(int(h==48))
        self.assertEqual(bits,[(v>>(7-b))&1 for v in raw for b in range(8)])
        self.assertEqual(ev[-2][2],19200)
        self.build(8,800000,1000,bytes(range(255)))

    def test_nec_inverses_lsb_and_rc5_biphase(self):
        # Envelope mode gives independent mark/space decoding without carrier.
        ev=self.build(6,38000,0,bytes.fromhex('1020'))
        edges=self.changes(ev,1)
        runs=[(edges[i][1],(edges[i+1][0]-edges[i][0])//64) for i in range(len(edges)-1)]
        self.assertEqual(runs[:2],[(1,9000),(0,4500)])
        bits=[]
        for i in range(32):
            self.assertEqual(runs[2+2*i],(1,560))
            bits.append(int(runs[3+2*i][1]==1690))
        data=bytes(sum(bits[i*8+j]<<j for j in range(8)) for i in range(4))
        self.assertEqual(data,bytes.fromhex('10ef20df'))
        self.assertEqual(runs[-1],(1,560))
        ev=self.build(7,36000,0,bytes.fromhex('3555'))
        # Long spaces are split; sample at half-bit centers using timestamps.
        def at(t):
            return next(v for start,v,duration in ev if start<=t<start+duration)
        halves=[(at(64+i*889*64+400*64)>>1)&1 for i in range(28)]
        bits=[(0x3555>>i)&1 for i in range(13,-1,-1)]
        self.assertEqual(halves,[x for bit in bits for x in ((0,1) if bit else (1,0))])
        for kind,data in [(6,b'\xff\xff'),(7,bytes.fromhex('3fff'))]:
            for carrier in [30000,36000,38000,60000]:
                ev=self.build(kind,carrier,1,data)
                self.assertTrue(all(not(v&1) or v&2 for _,v,_ in ev))
                # 1/3-duty carrier appears only in active envelope windows.
                self.assertGreater(len(self.changes(ev,0)),100)

    def test_modbus_known_crc_and_mutation(self):
        raw=bytes.fromhex('01030000000a');out=(ctypes.c_uint8*256)()
        self.assertEqual(self.lib.modbus_frame(raw,len(raw),out),8)
        self.assertEqual(bytes(out[:8]),bytes.fromhex('01030000000ac5cd'))
        self.assertEqual(self.lib.modbus_crc(b'123456789',9),0x4b37)
        self.assertEqual(self.lib.modbus_frame(bytes(255),255,out),-errno.EINVAL)
        self.assertEqual(self.lib.modbus_frame(bytes.fromhex('f803'),2,out),-errno.EINVAL)
        for baud,expected in [(1200,33),(9600,5),(19200,3),(38400,2),(115200,2)]:
            self.assertEqual(self.lib.modbus_silence_ms(baud),expected)
        a=bytes.fromhex('010600010000');b=bytes.fromhex('010600010001')
        self.assertNotEqual(self.lib.modbus_crc(a,len(a)),self.lib.modbus_crc(b,len(b)))

    def test_chain_footer_preserves_body_idle_and_nonblocking_boundary(self):
        self.lib.wave_chain_footer.argtypes=[ctypes.POINTER(Buffer),ctypes.c_uint]
        for rate in (2000,50000,100000):
            for size in (1,4,256):
                if rate==2000 and size==256:continue # finite waveform duration limit
                raw=bytes((i&255 for i in range(size)))
                original=Buffer();config=Config(9,rate,0x150)
                self.assertEqual(self.lib.wave_build(ctypes.byref(config),raw,len(raw),0,ctypes.byref(original)),0)
                body=list(original.words[:original.count-1])
                cycles=original.cycles
                for slot in (0,1):
                    self.lib.wave_chain_footer(ctypes.byref(original),slot)
                    self.assertEqual(list(original.words[:original.count-1]),body)
                    self.assertEqual(original.words[original.count-1],0xc000|slot)
                    self.assertEqual(original.cycles,cycles)
                    # Immediately before the IRQ: marker low, open-drain pads
                    # released by the I2C STOP. No GPIO edge is added by IRQ.
                    self.assertEqual(body[-1]&15,0) # latches stay low, marker low
                    self.assertEqual(next(w&15 for w in reversed(body) if w&0x80),8)
                    self.assertEqual(body[-1]>>16,59) # 64 PIO clocks of idle

    def test_i2c_batch_matches_complete_frames_and_counter_sequence(self):
        class Counter(ctypes.Structure):
            _fields_=[('offset',ctypes.c_uint8),('width',ctypes.c_uint8),
                      ('big_endian',ctypes.c_bool),('step',ctypes.c_int32)]
        self.lib.wave_i2c_batch_limit.argtypes=[ctypes.POINTER(Config),ctypes.c_size_t]
        self.lib.wave_build_i2c_batch.argtypes=[ctypes.POINTER(Config),ctypes.c_void_p,ctypes.c_size_t,
                                               ctypes.c_uint,ctypes.POINTER(Buffer),ctypes.c_uint,ctypes.c_void_p]
        for rate,size in ((2000,1),(50000,4),(100000,1),(100000,256)):
            config=Config(9,rate,0x150);limit=self.lib.wave_i2c_batch_limit(ctypes.byref(config),size)
            self.assertTrue(1<=limit<=16)
            for step,big in ((1,False),(-1,True)):
                width=min(size,2);counter=Counter(0,width,big,step)
                raw=bytes([255]*width+[0xaa]*(size-width));batch=Buffer()
                self.assertEqual(self.lib.wave_build_i2c_batch(ctypes.byref(config),raw,size,0,
                    ctypes.byref(batch),limit,ctypes.byref(counter)),0)
                expected=[];data=raw;cycles=0
                for n in range(limit):
                    frame=Buffer()
                    self.assertEqual(self.lib.wave_build(ctypes.byref(config),data,size,0,ctypes.byref(frame)),0)
                    expected.extend(frame.words[:frame.count-1])
                    expected.append(0xa042 if n+1<limit else 0xc020)
                    cycles+=frame.cycles+(5 if n+1<limit else 0)
                    value=(int.from_bytes(data[:width],'big' if big else 'little')+step)&((1<<(width*8))-1)
                    data=value.to_bytes(width,'big' if big else 'little')+data[width:]
                self.assertEqual(list(batch.words[:batch.count]),expected)
                self.assertEqual(batch.cycles,cycles)
                self.assertLessEqual(batch.count,20000)
        self.assertEqual(self.lib.wave_build_i2c_batch(ctypes.byref(config),raw,size,0,
            ctypes.byref(batch),limit+1,None),-errno.EINVAL)

    def test_i2c_write_complete_bytes_ack_release_and_stop(self):
        raw=bytes.fromhex('0055aaff')
        for rate in [2000,5000,100000]:
            ev=self.build(9,rate,0x150,raw)
            previous=ev[0][1];samples=[];conditions=[]
            for _,pins,_ in ev[1:]:
                if not previous&2 and pins&2:samples.append(pins&1)
                if previous&2 and pins&2 and (previous^pins)&1:conditions.append(pins&1)
                previous=pins
            self.assertEqual(conditions,[0,1]) # Exactly START, STOP; no SDA edge in ACK-high.
            expected=b'\xa0'+raw
            self.assertEqual(len(samples),len(expected)*9+1) # Extra SCL rise belongs to STOP.
            for i,value in enumerate(expected):
                bits=samples[i*9:i*9+9]
                self.assertEqual(bits[:8],[(value>>bit)&1 for bit in range(7,-1,-1)])
                self.assertEqual(bits[8],1) # Released ninth slot, observed NACK in no-target model.
            self.assertEqual(ev[-1][1],3)
            self.build(9,rate,0x177,bytes(min(256,(rate-4)//9-1)))

    def test_onewire_reset_presence_release_and_lsb_slots(self):
        raw=b'\xcc\x55\xaa'
        for reset in [0,1]:
            ev=self.build(10,14285,reset|2,raw)
            body=ev[1:-1]
            if reset:
                self.assertEqual([(v&1,d//64) for _,v,d in body[:2]],[(0,480),(1,480)])
                body=body[2:]
            bits=[(v>>bit)&1 for v in raw for bit in range(8)]
            self.assertEqual(len(body),len(bits)*2)
            for i,bit in enumerate(bits):
                _,low,lt=body[i*2];_,high,ht=body[i*2+1]
                self.assertEqual((low&1,high&1),(0,1))
                self.assertEqual((lt//64,ht//64),(6,64) if bit else (60,10))
            self.assertEqual(ev[-1][1],1)
        self.build(10,14285,3,bytes(256))

    def test_can_standard_extended_destuff_crc_and_recessive_ack(self):
        def binary(value,width):return [(value>>i)&1 for i in range(width-1,-1,-1)]
        for extended in [0,1]:
            for identifier in [0,0x123,0x1fffffff if extended else 0x7ff]:
                for raw in [b'',b'\0'*8,b'\xff'*8,bytes.fromhex('0055aaff')]:
                    ev=self.build(11,500000,extended,identifier.to_bytes(4,'big')+raw)
                    self.assertEqual((ev[1][1],ev[1][2]),(9,128*11))
                    wire=[v&1 for _,v,d in ev[2:-2]]
                    self.assertTrue(all(d==128 for _,_,d in ev[2:-2]))
                    decoded=[];i=0;last=None;run=0;stuffed=0
                    while i<len(wire):
                        value=wire[i];i+=1;decoded.append(value)
                        run=run+1 if value==last else 1;last=value
                        if run==5:
                            self.assertLess(i,len(wire))
                            self.assertEqual(wire[i],value^1)
                            last=wire[i];run=1;i+=1;stuffed+=1
                    self.assertGreater(stuffed,0)
                    expected=[0]+binary(identifier>>18 if extended else identifier,11)
                    if extended:expected += [1,1]+binary(identifier&0x3ffff,18)
                    expected += [0,0,0]+binary(len(raw),4)+[bit for b in raw for bit in binary(b,8)]
                    self.assertEqual(decoded[:-15],expected)
                    # Independent polynomial long division of the complete codeword.
                    remainder=decoded[:]
                    divisor=binary(0xc599,16)
                    for pos in range(len(remainder)-15):
                        if remainder[pos]:
                            for j,bit in enumerate(divisor):remainder[pos+j]^=bit
                    self.assertEqual(remainder[-15:],[0]*15)
                    self.assertEqual(ev[-2][1:],(9,13*128)) # Delimiters, unacknowledged ACK, EOF, IFS.

    def test_lin_pid_checksums_and_header_only(self):
        for enhanced in [0,1]:
            for identifier in [0,0x12,0x3c,0x3d]:
                for raw in [b'',bytes.fromhex('abbdcdeeff001020')]:
                    ev=self.build(12,19200,enhanced,bytes([identifier])+raw)
                    period=(64000000+9600)//19200
                    self.assertEqual(ev[1][1:],(8,14*period))
                    body=ev[3:-1]
                    def byte_at(index):
                        group=body[index:index+10]
                        self.assertEqual((group[0][1]&1,group[-1][1]&1),(0,1))
                        return sum((group[bit+1][1]&1)<<bit for bit in range(8))
                    self.assertEqual(byte_at(0),0x55)
                    pid=byte_at(10);idbits=[(identifier>>i)&1 for i in range(6)]
                    self.assertEqual(pid&63,identifier)
                    self.assertEqual(pid>>6,(idbits[0]^idbits[1]^idbits[2]^idbits[4])|
                                     ((1^idbits[1]^idbits[3]^idbits[4]^idbits[5])<<1))
                    if raw:
                        decoded=[byte_at(21+10*i) for i in range(len(raw)+1)]
                        self.assertEqual(decoded[:-1],list(raw))
                        total=sum(raw)+(pid if enhanced and identifier<60 else 0)
                        while total>255:total=(total&255)+(total>>8)
                        self.assertEqual(decoded[-1],255-total)
                    else:self.assertEqual(len(body),21) # SYNC/PID + idle; no fake slave bytes.

    def test_dmx_full_universe_zero_padding_break_and_8n2(self):
        raw=bytes.fromhex('0010203040')
        ev=self.build(13,250000,512,raw)
        self.assertEqual(ev[1][1:],(8,176*64))
        self.assertEqual(ev[2][1:],(9,12*64))
        body=ev[3:3+513*10];decoded=[]
        for i in range(513):
            group=body[10*i:10*(i+1)]
            self.assertEqual(group[0][1:],(8,256))
            self.assertEqual(group[-1][1:],(9,512))
            decoded.append(sum((group[b+1][1]&1)<<b for b in range(8)))
        self.assertEqual(bytes(decoded),raw+bytes(513-len(raw)))

    def test_dshot_rates_values_telemetry_and_checksum(self):
        for rate in [150000,300000,600000]:
            for telemetry in [0,1]:
                for value in [0,47,48,1046,2047]:
                    ev=self.build(14,rate,telemetry,value.to_bytes(2,'big'))
                    payload=ev[1:33];period=(64000000+rate//2)//rate;bits=[]
                    for i in range(16):
                        _,high,ht=payload[i*2];_,low,lt=payload[i*2+1]
                        self.assertEqual((high,low),(9,8));self.assertEqual(ht+lt,period)
                        self.assertIn(ht,[period*3//8,period*6//8]);bits.append(int(ht==period*6//8))
                    packet=sum(bit<<(15-i) for i,bit in enumerate(bits))
                    self.assertEqual(packet>>5,value);self.assertEqual((packet>>4)&1,telemetry)
                    nibbles=[(packet>>n)&15 for n in [0,4,8,12]]
                    self.assertEqual(nibbles[0]^nibbles[1]^nibbles[2]^nibbles[3],0)

    def test_sent_sync_nibbles_augmented_crc_and_pause(self):
        table=[0,13,7,10,14,3,9,4,1,12,6,11,15,2,8,5]
        for tick in (3,90):
            for pause in (0,12,768):
                for data in (bytes.fromhex('00070408070408'),bytes.fromhex('0f00'),bytes.fromhex('000f0f0f0f0f0f')):
                    ev=self.build(15,tick,pause,data)
                    falls=[t for t,v in self.changes(ev,0) if v==0]
                    counts=[(b-a)//(tick*64) for a,b in zip(falls,falls[1:])]
                    crc=5
                    for value in data[1:]:crc=table[crc]^value
                    crc=table[crc]
                    self.assertEqual(counts,[56]+[12+x for x in data]+[12+crc]+([pause] if pause else []))
                    # Every low pulse is five ticks even when long highs split into commands.
                    changes=self.changes(ev,0)
                    for i,(time,value) in enumerate(changes[:-1]):
                        if value==0:self.assertEqual(changes[i+1][0]-time,5*tick*64)

    def test_ps2_device_clock_lsb_odd_parity_and_release(self):
        for rate in (10000,16700):
            data=bytes.fromhex('001cf01c55aaff')
            ev=self.build(16,rate,1,data)
            previous=ev[0][1];samples=[]
            for _,pins,_ in ev[1:]:
                if previous&2 and not pins&2:samples.append(pins&1)
                previous=pins
            self.assertEqual(len(samples),11*len(data))
            for i,value in enumerate(data):
                bits=samples[11*i:11*i+11]
                self.assertEqual((bits[0],bits[-1]),(0,1))
                self.assertEqual(sum(bit<<b for b,bit in enumerate(bits[1:9])),value)
                self.assertEqual(sum(bits[1:10])%2,1)
            self.assertEqual(self.directions[-1]&3,0)
        self.build(16,10000,1,bytes(256))

    def test_microwire_commands_widths_and_read_clocks(self):
        for address_bits in (6,7,8,9):
            for word_bits in (8,16):
                for opcode,address in [(0,0),(0,3<<(address_bits-2)),(0,1<<(address_bits-2)),
                                        (1,1),(2,(1<<address_bits)-1),(3,2)]:
                    writing=opcode==1 or (opcode==0 and address>>(address_bits-2)==1)
                    data=bytes([opcode])+address.to_bytes(2,'big')+(bytes.fromhex('a5')*(word_bits//8) if writing else b'')
                    ev=self.build(17,100000,address_bits|(256 if word_bits==16 else 0),data)
                    samples=[v for _,v,_ in ev if v&2]
                    self.assertTrue(all(v&4 for v in samples))
                    command=(1<<(address_bits+2))|(opcode<<address_bits)|address
                    bits=[v&1 for v in samples]
                    expected=[(command>>i)&1 for i in range(address_bits+2,-1,-1)]
                    expected += [(v>>i)&1 for v in data[3:] for i in range(7,-1,-1)]
                    if opcode==2:expected += [0]*(word_bits+1)
                    self.assertEqual(bits,expected)
                    self.assertFalse(ev[-1][1]&4)

    def test_smbus_write_byte_word_block_pec(self):
        def crc8(data):
            crc=0
            for byte in data:
                crc^=byte
                for _ in range(8):crc=((crc<<1)^(7 if crc&128 else 0))&255
            return crc
        for transaction,raw in [(0,bytes.fromhex('1001')),(1,bytes.fromhex('100102')),
                                (2,b'\x10\x20'+bytes(range(32)))]:
            for address in (8,0x50,0x77):
                ev=self.build(18,5000,address|256|(transaction<<9),raw)
                previous=ev[0][1];samples=[]
                for _,pins,_ in ev[1:]:
                    if not previous&2 and pins&2:samples.append(pins&1)
                    previous=pins
                expected=bytes([address<<1])+raw
                expected+=bytes([crc8(expected)])
                for i,value in enumerate(expected):
                    group=samples[i*9:i*9+9]
                    self.assertEqual(group[:8],[(value>>b)&1 for b in range(7,-1,-1)])
                    self.assertEqual(group[8],1)
                self.assertEqual(len(samples),len(expected)*9+1)

    @staticmethod
    def sample(events,time):
        return next(value for start,value,duration in events if start<=time<start+duration)

    @staticmethod
    def channels_unpacked(packet):
        value=int.from_bytes(packet,'little')
        return [(value>>(11*i))&2047 for i in range(16)]

    def test_sbus_16_channels_flags_inversion_even_parity(self):
        channels=[0,1,172,992,1811,2047,0x555,0x2aa]+list(range(8))
        raw=b''.join(x.to_bytes(2,'little') for x in channels)+b'\x0f'
        for invert in (0,1):
            ev=self.build(19,100000,invert,raw);packet=[]
            for byte in range(25):
                bits=[(self.sample(ev,64+(byte*12+bit)*640+320)&1)^invert for bit in range(12)]
                self.assertEqual((bits[0],bits[10],bits[11]),(0,1,1))
                self.assertEqual(sum(bits[1:10])%2,0)
                packet.append(sum(bits[b+1]<<b for b in range(8)))
            self.assertEqual((packet[0],packet[23],packet[24]),(15,15,0))
            self.assertEqual(self.channels_unpacked(bytes(packet[1:23])),channels)

    def test_crsf_channel_and_raw_frames_crc_and_length(self):
        channels=list(range(16));raw=b''.join(x.to_bytes(2,'little') for x in channels)
        for option,data,length in [(0x1c8,raw,26),(0xea,bytes.fromhex('140055aaff'),8),
                                   (0xc8,b'\x14'+bytes(60),64)]:
            ev=self.build(20,420000,option,data);period=(64000000+210000)//420000
            packet=[]
            for byte in range(length):
                bits=[self.sample(ev,64+(byte*10+bit)*period+period//2)&1 for bit in range(10)]
                self.assertEqual((bits[0],bits[-1]),(0,1))
                packet.append(sum(bits[b+1]<<b for b in range(8)))
            self.assertEqual(packet[:2],[option&255,length-2])
            crc=0
            for byte in packet[2:-1]:
                crc ^= byte
                for _ in range(8):crc=((crc<<1)^(0xd5 if crc&128 else 0))&255
            self.assertEqual(packet[-1],crc)
            if option&256:
                self.assertEqual(packet[2],0x16)
                self.assertEqual(self.channels_unpacked(bytes(packet[3:-1])),channels)
            else:self.assertEqual(bytes(packet[2:-1]),data)

    def test_hdlc_flags_destuff_nrz_nrzi_and_fcs_residue(self):
        for encoding in (0,1):
            for raw in (b'123456789',b'\xff'*256,bytes(range(256))):
                ev=self.build(21,100000,encoding,raw)
                samples=[v&1 for _,v,_ in ev if v&2];bits=[];previous=1
                for line in samples:
                    bits.append(int(line==previous) if encoding else line);previous=line
                flag=[0,1,1,1,1,1,1,0]
                self.assertEqual(bits[:8],flag);self.assertEqual(bits[-8:],flag)
                body=bits[8:-8];decoded=[];run=0;i=0
                while i<len(body):
                    bit=body[i];i+=1;decoded.append(bit);run=run+1 if bit else 0
                    if run==5:
                        self.assertEqual(body[i],0);i+=1;run=0
                packet=bytes(sum(decoded[i+j]<<j for j in range(8)) for i in range(0,len(decoded),8))
                self.assertEqual(packet[:-2],raw)
                if raw==b'123456789':self.assertEqual(packet[-2:],bytes.fromhex('6e90'))
                crc=0xffff
                for byte in packet:
                    crc^=byte
                    for _ in range(8):crc=(crc>>1)^(0x8408 if crc&1 else 0)
                self.assertEqual(crc,0xf0b8)

    def test_jtag_tap_ir_dr_non_byte_shifts_and_raw(self):
        transitions=[(1,0),(0,0)]
        for mode,bits,data in [(1,4,b'\x0a'),(2,13,bytes.fromhex('5515')),(0,0,bytes([0,1,2,3]))]:
            ev=self.build(22,100000,mode|(bits<<8),data)
            samples=[((v>>1)&1,(v>>2)&1) for _,v,_ in ev if v&1]
            self.assertEqual(samples[:7],[(1,0)]*6+[(0,0)])
            body=samples[7:]
            if mode:
                prefix=[(1,0)]+([(1,0)] if mode==1 else [])+[(0,0),(0,0)]
                self.assertEqual(body[:len(prefix)],prefix)
                shifted=body[len(prefix):-2]
                self.assertEqual([x[1] for x in shifted],[(data[b//8]>>(b%8))&1 for b in range(bits)])
                self.assertEqual([x[0] for x in shifted],[0]*(bits-1)+[1])
                self.assertEqual(body[-2:],transitions)
            else:self.assertEqual(body,[(x&1,x>>1) for x in data])
        self.build(22,100000,2,bytes(256))

    def test_swd_headers_parity_turnaround_ownership_and_reset(self):
        for mode in (0,1,2):
            for reset,switch in ((0,0),(1,0),(1,1)):
                data=bytes.fromhex('0555aa00ff') if mode==0 else bytes([5 if mode==1 else 0])
                option=mode|256|(reset<<9)|(switch<<10)
                ev=self.build(23,100000,option,data)
                samples=[];fall_owners=[];previous=ev[0][1]
                for i,(_,value,_) in enumerate(ev[1:],1):
                    if value&2 and not previous&2:samples.append((value&1,self.directions[i]&1))
                    if previous&2 and not value&2:fall_owners.append(self.directions[i]&1)
                    previous=value
                offset=0
                if reset or switch or mode==2:
                    self.assertEqual(samples[:56],[(1,1)]*56);offset=56
                    if switch:
                        self.assertEqual([x[0] for x in samples[offset:offset+16]],[(0xe79e>>b)&1 for b in range(16)])
                        offset+=16
                        self.assertEqual(samples[offset:offset+56],[(1,1)]*56);offset+=56
                    self.assertEqual(samples[offset:offset+8],[(0,1)]*8);offset+=8
                if mode!=2:
                    header=samples[offset:offset+8];offset+=8
                    values=[x[0] for x in header]
                    self.assertEqual((values[0],values[6],values[7]),(1,0,1))
                    self.assertEqual(values[1:5],[1,mode,0,1]) # descriptor5 = AP + address8
                    self.assertEqual(sum(values[1:6])%2,0)
                    self.assertTrue(all(owned for _,owned in header))
                    released=5 if mode==0 else 38
                    self.assertEqual(fall_owners[offset-1:offset-1+released],[0]*released)
                    self.assertTrue(all(not owned for _,owned in samples[offset:offset+released]));offset+=released
                    if mode==0:
                        bits=[v for v,owned in samples[offset:offset+33]]
                        self.assertTrue(all(owned for _,owned in samples[offset:offset+33]))
                        self.assertEqual(sum(bits[b]<<b for b in range(32)),0xff00aa55)
                        self.assertEqual(sum(bits)%2,0);offset+=33
                    self.assertEqual(samples[offset:offset+8],[(0,1)]*8)
                self.assertEqual(self.directions[-1]&1,0) # End/stop releases SWDIO.

    def test_additional_protocol_invalid_layouts_and_parameters(self):
        invalid=[(15,2,0,b'\0\0'),(15,3,11,b'\0\0'),(15,3,0,b'\0\x10'),
                 (16,9999,0,b'\0'),(17,100000,262,bytes.fromhex('0100400000')),
                 (17,100000,262,bytes.fromhex('01000000')),
                 (18,5000,0x750,b'\x10\x00'),(18,5000,0x350,b'\x10\x00'),
                 (18,5000,0x550,b'\x10\x02\x00'),(19,100000,1,bytes(32)),
                 (19,100000,1,b'\x00\x08'+bytes(31)),(19,100000,1,bytes(32)+b'\x10'),
                 (20,420000,0x1c8,bytes(31)),(20,420000,0xc8,bytes(62)),
                 (21,100,0,bytes(256)),(22,100000,1025,b'\x10'),
                 (22,100000,0,b'\x04'),(22,1000,2,bytes(256)),
                 (23,100000,0x300,bytes.fromhex('0800000000')),(23,100000,0x301,bytes(5)),
                 (23,100000,0x302,b'\x01')]
        for kind,rate,option,data in invalid:
            c=Config(kind,rate,option);b=Buffer()
            self.assertLess(self.lib.wave_build(ctypes.byref(c),data,len(data),0,ctypes.byref(b)),0)
        for name,settings,data in [('sent',{},'0010'),('sent',{'pause_ticks':1},'0000'),
                ('ps2',{'hz':9999},'00'),('microwire',{},'0100400000'),
                ('smbus',{},'1000'),('smbus',{'transaction':'block'},'100200'),
                ('sbus',{},'00'*32+'10'),('crsf',{},'00'*31),
                ('hdlc',{'bitrate':100},'00'*256),('jtag',{'mode':'ir','bits':4},'10'),
                ('jtag',{'mode':'raw'},'04'),('swd',{'mode':'read'},'0000000000')]:
            with self.assertRaises(ValueError,msg=name):
                compile_flow({'protocol':name,'config':settings,'data':data,'steps':[{'op':'send'}]})

    def test_bounded_counter_examples_through_actual_c_flow_and_payload_checker(self):
        from program import wave_settings
        for name,kind,period in [('sent',15,16),('sbus',19,1024),('crsf',20,1024)]:
            document=json.loads((self.root/f'examples/{name}-loop.json').read_text())
            _,_,commands=compile_flow(document)
            flow=Program();flow.size=len(commands)
            for index,command in enumerate(commands):
                words=command.split();instruction=flow.instructions[index]
                instruction.op={'send':0,'wait':1,'step':2,'jump':3,'data':4}[words[0]]
                if words[0]=='wait':instruction.argument=int(words[1])
                if words[0]=='jump':instruction.argument=int(words[1]);instruction.count=int(words[2])
                if words[0]=='data':
                    raw=bytes.fromhex(words[1]);instruction.data_size=len(raw)
                    instruction.data[:len(raw)]=raw
            self.assertEqual(self.lib.program_validate(ctypes.byref(flow)),0)
            self.lib.program_rewind(ctypes.byref(flow))
            config=Config(kind,*wave_settings(name,document['config']))
            initial=bytes.fromhex(document['data']);data=bytearray(initial);rule=document['counter']
            order='little' if rule['order']=='le' else 'big'
            values=[];resets=0
            for _ in range(period*2*6):
                pointer=self.lib.program_next(ctypes.byref(flow));self.assertTrue(pointer)
                instruction=pointer.contents
                start=rule['offset'];end=start+rule['width']
                if instruction.op==0:
                    self.assertEqual(self.lib.wave_data_check(ctypes.byref(config),bytes(data),len(data)),0)
                    values.append(int.from_bytes(data[start:end],order))
                    if len(values)==period*2:break
                elif instruction.op==2:
                    value=(int.from_bytes(data[start:end],order)+rule['step'])% (1<<(8*rule['width']))
                    data[start:end]=value.to_bytes(rule['width'],order)
                elif instruction.op==4:
                    data[:]=bytes(instruction.data[:instruction.data_size]);resets+=1
            self.assertEqual(len(values),period*2)
            self.assertEqual(values[:period],values[period:]);self.assertGreaterEqual(resets,1)

    def test_new_protocol_rejection_at_host_and_firmware_boundaries(self):
        invalid=[(9,2000,0x150,bytes(221)),(9,5000,0x180,b'\0'),
                 (10,14285,4,b'\0'),(11,500000,0,bytes.fromhex('00000800')),
                 (11,500000,1,bytes.fromhex('20000000')),(11,500000,0,bytes(13)),
                 (12,19200,1,b'\x3e'),(12,19200,1,bytes(10)),
                 (13,250000,1,bytes(3)),(14,600000,0,bytes.fromhex('0800')),
                 (14,200000,0,bytes(2)),(14,600000,1,b'\0')]
        for kind,rate,opt,data in invalid:
            c=Config(kind,rate,opt);b=Buffer()
            self.assertLess(self.lib.wave_build(ctypes.byref(c),data,len(data),0,ctypes.byref(b)),0)
        for name,data,settings in [
                ('i2c-write','00'*221,{'hz':2000}),('i2c-write','00',{'ignore_ack':False}),
                ('onewire','00',{'ignore_presence':False}),('onewire','00',{'reset':1}),
                ('can','00000800',{}),('can','20000000',{'extended':True}),
                ('can','00000123',{'ignore_ack':False}),('lin','3e00',{}),
                ('dmx','000000',{'channels':1}),('dshot','0800',{}),
                ('dshot','0000',{'bitrate':200000}),('dshot','0000',{'telemetry':1})]:
            document={'protocol':name,'config':settings,'data':data,'steps':[{'op':'send'}]}
            with self.assertRaises(ValueError,msg=(name,data,settings)):compile_flow(document)

    def test_examples_and_payload_boundaries(self):
        names=['pwm','stepdir','encoder','i2s','manchester','dmanchester','nec','rc5','ws2812','modbus',
               'i2c-write','onewire','can','lin','dmx','dshot',
               'sent','ps2','microwire','smbus','sbus','crsf','hdlc','jtag','swd']
        for name in names:
            doc=json.loads((self.root/f'examples/{name}-loop.json').read_text())
            proto,cmds,steps=compile_flow(doc)
            self.assertEqual(proto,name);self.assertTrue(steps)
            self.assertTrue(any(' config ' in cmd for cmd in cmds))
        for path in self.root.glob('examples/*-loop.json'):
            compile_flow(json.loads(path.read_text()))
        invalid=[(0,100000,500,b'\0'*4),(1,1000,0,(1001).to_bytes(4,'little')),
                 (2,1000,0,(2).to_bytes(4,'little')+bytes(4)),(3,48000,24,bytes(4)),
                 (6,38000,1,bytes(3)),(7,36000,1,bytes(2)),(8,800000,300,bytes(4)),
                 (4,100,0,bytes(256))]
        for kind,rate,opt,data in invalid:
            c=Config(kind,rate,opt);b=Buffer()
            self.assertLess(self.lib.wave_build(ctypes.byref(c),data,len(data),0,ctypes.byref(b)),0)
        # Worst-size valid finite cases fit the preallocated DMA buffer.
        self.build(0,4096,500,(4096).to_bytes(4,'little'))
        self.build(2,4096,1,(4096).to_bytes(4,'little')+(4096).to_bytes(4,'little'))
        self.build(4,2048,0,bytes(256))
        self.build(5,2048,1,bytes(256))
        self.build(3,8000,32,bytes(256))


if __name__=='__main__':unittest.main()
