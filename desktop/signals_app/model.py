"""Protocol metadata and editable flow documents, independent of the GUI toolkit."""
import copy
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
from program import WAVE_PROTOCOLS, compile_flow

PROTOCOLS = ('uart', 'spi', 'i2c', 'i2c-scope', *WAVE_PROTOCOLS, 'modbus')
NAMES = {'uart': 'UART', 'spi': 'SPI', 'i2c': 'I²C · 硬件应答',
         'i2c-scope': 'I²C · 地址诊断', 'i2c-write': 'I²C · 忽略 ACK',
         'stepdir': 'STEP / DIR', 'encoder': '编码器 A/B/Z',
         'dmanchester': '差分 Manchester', 'onewire': '1-Wire',
         'modbus': 'Modbus RTU', 'microwire': 'Microwire', 'smbus': 'SMBus',
         'manchester': 'Manchester'}
TITLES = {p: NAMES.get(p, p.upper()) for p in PROTOCOLS}
# key, visible label, default, minimum/choices, maximum. Booleans use no range.
def num(key, label, default, low, high):
    return (key, label, default, low, high)
def choice(key, label, default, values):
    return (key, label, default, values, None)
def boolean(key, label, default=False):
    return (key, label, default, None, None)
HZ = num('hz', '时钟 / Hz', 100000, 10000, 1000000)
ADDRESS = num('address', '7 位地址（十进制）', 80, 8, 119)
PULL = boolean('internal_pullups', '内部弱上拉（示波器短线测试）')
SCHEMAS = {
 'uart': [num('baud','波特率 / baud',115200,1200,1000000)],
 'spi': [num('hz','时钟 / Hz',100000,10000,8000000),choice('mode','SPI 模式',0,[0,1,2,3])],
 'i2c': [ADDRESS,choice('hz','时钟 / Hz',100000,[100000,400000]),PULL],
 'i2c-scope': [ADDRESS,choice('hz','控制器时钟 / Hz',100000,[100000,400000]),num('scope_hz','诊断时钟 / Hz',5000,2000,20000),PULL],
 'pwm': [num('hz','频率 / Hz',1000,1,100000),num('duty_permille','占空比 / ‰',500,10,990)],
 'stepdir': [num('hz','步进频率 / Hz',1000,1,100000),choice('direction','方向',0,[0,1])],
 'encoder': [num('hz','周期频率 / Hz',1000,1,100000),choice('direction','方向',0,[0,1])],
 'i2s': [num('sample_rate','采样率 / Hz',48000,8000,48000),choice('bits','样本位宽',16,[16,24,32])],
 'manchester': [num('bitrate','码率 / bit/s',10000,100,1000000),choice('polarity','极性',0,[0,1])],
 'nec': [num('carrier_hz','载波 / Hz',38000,30000,60000),boolean('modulated','启用载波调制',True)],
 'rc5': [num('carrier_hz','载波 / Hz',36000,30000,60000),boolean('modulated','启用载波调制',True)],
 'ws2812': [num('reset_us','复位间隔 / µs',300,300,1000)],
 'i2c-write': [num('hz','时钟 / Hz',5000,2000,100000),ADDRESS,PULL],
 'onewire': [boolean('reset','发送复位脉冲',True),PULL],
 'can': [num('bitrate','码率 / bit/s',500000,10000,1000000),boolean('extended','29 位扩展标识符')],
 'lin': [num('baud','波特率 / baud',19200,1000,20000),boolean('enhanced_checksum','增强校验和',True)],
 'dmx': [num('channels','通道数量',512,1,512)],
 'dshot': [choice('bitrate','码率 / bit/s',600000,[150000,300000,600000]),boolean('telemetry','遥测请求位')],
 'sent': [num('tick_us','Tick / µs',3,3,90),num('pause_ticks','Pause / tick（0 = 关闭）',0,0,768)],
 'ps2': [num('hz','时钟 / Hz',12000,10000,16700),PULL],
 'microwire': [HZ,num('address_bits','地址位宽',6,6,9),choice('word_bits','数据位宽',16,[8,16])],
 'smbus': [num('hz','时钟 / Hz',5000,2000,100000),ADDRESS,choice('transaction','事务','word',['byte','word','block']),PULL],
 'sbus': [boolean('inverted','反相输出',True)],
 'crsf': [num('address','设备地址（十进制）',200,0,255),boolean('channels','16 通道自动打包',True)],
 'hdlc': [num('bitrate','码率 / bit/s',100000,100,1000000),choice('encoding','编码','nrz',['nrz','nrzi'])],
 'jtag': [num('hz','时钟 / Hz',100000,1000,1000000),choice('mode','移位模式','dr',['raw','ir','dr']),num('bits','移位位数（0 = 全部）',0,0,2048)],
 'swd': [num('hz','时钟 / Hz',100000,1000,1000000),choice('mode','操作','write',['write','read','reset']),boolean('line_reset','发送线路复位',True),boolean('swj_switch','发送 SWJ 切换序列'),PULL],
 'modbus': [num('baud','波特率 / baud · 8E1',19200,1200,115200)],
}
SCHEMAS['dmanchester'] = SCHEMAS['manchester']
PINS = {
 'uart': ('TX','—','—','—'), 'spi': ('MISO','CS','SCK','MOSI'),
 'i2c': ('SDA','SCL','—','—'), 'i2c-scope': ('SDA','SCL','触发','—'),
 'pwm': ('PWM','—','—','触发'), 'stepdir': ('STEP','DIR','nEN','触发'),
 'encoder': ('A','B','Z','触发'), 'i2s': ('BCLK','WS','DATA','触发'),
 'nec': ('载波','包络','—','触发'), 'rc5': ('载波','包络','—','触发'),
 'i2c-write': ('SDA','SCL','—','触发'), 'onewire': ('DQ','—','—','触发'),
 'ps2': ('DATA','CLK','—','触发'), 'microwire': ('DI','CLK','CS','触发'),
 'smbus': ('SDA','SCL','—','触发'), 'hdlc': ('DATA','CLK','—','触发'),
 'jtag': ('TCK','TMS','TDI','触发'), 'swd': ('SWDIO','SWCLK','—','触发'),
}
HINTS = {
 'uart': '8N1，原始字节。', 'spi': '8 位，MSB 优先；GP0 为输入，可不连接。',
 'i2c': '需要从设备 ACK 和外部上拉。仅看完整波形请选择“I²C · 忽略 ACK”。',
 'i2c-scope': '仅重复地址 + W 和 ACK 时隙；数据与计数器不参与。需要上拉到 3.3 V；仅下载时初始化也会短暂输出地址探测。',
 'pwm': 'LE32 脉冲数（1～4096）；单次事务不超过 1 秒。',
 'stepdir': 'LE32 步数（1～4096）；nEN 为低有效。',
 'encoder': 'LE32 周期数 + LE32 每转周期数。',
 'i2s': '左右声道成对排列，各样本大端字节序。',
 'nec': '地址 + 命令，共 2 字节；自动生成反码。',
 'rc5': '14 位帧，大端 2 字节，范围 3000～3FFF。',
 'ws2812': 'GRB 三字节一组，固定 800 kbit/s。',
 'i2c-write': '原始数据，不含地址；保留并忽略 ACK 位，完整输出 STOP。需要上拉。',
 'onewire': '原始写入字节；忽略 Presence，仅生成写时隙，需要上拉。',
 'can': 'BE32 标识符 + 0～8 数据字节；输出 TXD，忽略 ACK；实际总线需 CAN 收发器。',
 'lin': 'ID（0～61）+ 可选 1～8 数据字节；实际总线需 LIN 收发器。',
 'dmx': 'Start code + 通道值，未指定通道补零；实际总线需 RS-485 收发器。',
 'modbus': '地址 + 功能码 + PDU，不含 CRC；自动生成 CRC；实际总线需 RS-485 收发器。',
 'dshot': 'BE16 命令 / 油门（0～2047）；校验与遥测位自动打包。',
 'sent': 'STATUS + 1～6 个 DATA nibble，每个占 1 字节且为 0～15；CRC 自动生成。自增需用有界循环避免超过 15。',
 'ps2': '原始扫描码；设备侧发送，奇校验自动生成。DATA / CLK 开漏，需要上拉。',
 'microwire': '操作码（0～3）+ BE16 地址 + 可选数据字；不采样 DO。',
 'smbus': '命令 + 字节 / LE16 字 / count + block；自动追加 PEC，忽略 ACK，需要上拉。',
 'sbus': '16 个 LE16 通道（0～2047）+ flags，共 33 字节；固定 100 kbaud 8E2。',
 'crsf': '通道模式：16 个 LE16；原始模式：类型 + 载荷。CRC 自动生成。',
 'hdlc': '原始帧；自动追加 FCS、位填充和标志。',
 'jtag': 'IR / DR：LSB 优先数据；raw：每字节 bit0=TMS、bit1=TDI。不采样 TDO。',
 'swd': 'write：描述符 0～7 + LE32；read：描述符；reset：00。忽略 ACK，不采样返回。',
}

def presets():
    return sorted((ROOT / 'examples').glob('*.json'))

def default_document(protocol):
    filename = {'uart':'uart-counter-loop', 'spi':'spi-counter-loop',
                'i2c':'i2c-address-loop', 'i2c-scope':'i2c-address-loop'}.get(protocol, protocol+'-loop')
    source = json.loads((ROOT / 'examples' / (filename+'.json')).read_text(encoding='utf-8'))
    source['protocol'] = protocol
    if protocol == 'i2c':
        source['data'] = '0055aaff'
        source['config'] = {'hz':100000, 'address':80, 'internal_pullups':False}
    return source

def validate(source):
    if not isinstance(source, dict):
        raise ValueError('流程文件必须是 JSON 对象')
    protocol = source.get('protocol')
    if protocol not in PROTOCOLS:
        raise ValueError('未知协议：'+str(protocol))
    if not isinstance(source.get('config', {}), dict):
        raise ValueError('config 必须是对象')
    try:
        return compile_flow(source)
    except (KeyError, TypeError, AttributeError, IndexError) as error:
        raise ValueError('流程字段缺失或类型错误：'+str(error)) from error

def single(source):
    result = copy.deepcopy(source)
    result['steps'] = [{'op':'send'}]
    return result

def simple_loop(source, gap):
    result = copy.deepcopy(source)
    result['steps'] = [{'op':'send'}]
    if result.get('counter'):
        result['steps'].append({'op':'step'})
    result['steps'] += [{'op':'wait','ms':gap}, {'op':'jump','target':0,'count':0}]
    validate(result)
    return result

def parse_status(reply):
    return dict(re.findall(r'\b([a-z][a-z0-9_]*)=([^\s]*)', reply.replace('signals>','')))


def describe_output(state):
    """Describe device parameters, never the editor's unsent draft."""
    protocol = state.get('protocol', state.get('mode','none'))
    mode = state.get('mode','none')
    if mode in ('uart','modbus'):
        return f"{state.get('baud','?')} baud · " + ('8E1 · CRC 自动生成' if mode=='modbus' else f"{state.get('bits','8')}{state.get('parity','N')}{state.get('stop','1')}")
    if mode=='spi':
        return f"{state.get('hz','?')} Hz · Mode {state.get('spi_mode','?')} · MSB"
    if mode=='i2c':
        if state.get('backend')=='pio-address-scope':
            return f"地址 {state.get('address','?')} · {state.get('scope_hz','?')} Hz · 地址诊断"
        return f"地址 {state.get('address','?')} · {state.get('hz','?')} Hz · 需要 ACK"
    if mode=='wave':
        rate=state.get('rate','?')
        option=int(state.get('option','0'))
        if protocol=='sent': return f'Tick {rate} µs · Pause {option} tick'
        if protocol=='pwm': return f'{rate} Hz · 占空比 {option/10:g}%'
        if protocol in ('stepdir','encoder'): return f'{rate} Hz · 方向 {option}'
        if protocol=='i2s': return f'{rate} samples/s · {option} bit'
        if protocol=='ws2812': return f'800 kbit/s · Reset {option} µs'
        if protocol in ('i2c-write','smbus'): return f'{rate} Hz · 地址 0x{option & 127:02X} · 忽略 ACK'
        if protocol=='can': return f'{rate} bit/s · {29 if option else 11} 位 ID · TXD'
        if protocol=='lin': return f'{rate} baud · '+('增强' if option else '经典')+'校验'
        if protocol=='dmx': return f'250 kbaud · {option} 通道'
        if protocol in ('nec','rc5'): return f'载波 {rate} Hz · '+('调制' if option else '包络')
        if protocol=='ps2': return f'{rate} Hz · 设备侧发送'
        if protocol=='jtag': return f"{rate} Hz · {('RAW','IR','DR')[option & 3]} · {option >> 8 or '全部'} bit"
        if protocol=='swd': return f"{rate} Hz · {('WRITE','READ','RESET')[option & 3]} · 忽略返回"
        if protocol=='microwire': return f'{rate} Hz · 地址 {option & 15} bit · 数据 {16 if option & 256 else 8} bit'
        return f'{rate} bit/s · option={option}'
    return '未配置输出'


def hexdump(value):
    data=bytes.fromhex(value)
    lines=[]
    for offset in range(0,len(data),16):
        chunk=data[offset:offset+16]
        visible=''.join(chr(v) if 32<=v<127 else '.' for v in chunk)
        lines.append(f'{offset:04X}  '+chunk.hex(' ').upper().ljust(47)+'  | '+visible)
    return '\n'.join(lines)
