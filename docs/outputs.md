# 无需从设备应答的数字输出

0.8.0 增加 PWM/有限脉冲串、STEP/DIR、编码器 A/B/Z、I²S、Manchester、差分 Manchester、
红外 NEC/基本 RC5、WS2812，以及 Modbus RTU 报文发送。
0.9.0 继续增加 I²C 完整写帧、1-Wire 写时隙、经典 CAN、LIN、DMX512 和 DShot。
I²C ACK、1-Wire Presence、CAN ACK 可以忽略，完整发完当前编排事务。
这是协议信号生成，成功帧数不代表目标已收到或接受数据。

所有输出为 3.3 V，复用 GP0～GP3，一次运行一种模式。USB 下载流程后，MCU 独立执行。
程序与配置只保存在 RAM，重启清除。原 UART、SPI、I²C 功能继续保留。

0.10.0 的 SENT、PS/2、Microwire、SMBus PEC、SBUS、CRSF、HDLC、JTAG、SWD
参数与示例见 [协议发送扩展](outputs-extra.md)，使用相同的流程下载与独立运行方式。

## 用法和示例

在项目目录运行：

```sh
# 下载、回读检查、启动，然后工具退出
~/Zephyr/.venv/bin/python tools/program.py run examples/pwm-loop.json
# 查询执行位置、计数和下一帧数据
~/Zephyr/.venv/bin/python tools/program.py status
# 重新连接后停止，保留程序和配置
~/Zephyr/.venv/bin/python tools/program.py stop
```

将文件替换为下列示例即可切换模式，工具会先停止并释放旧输出：

| 文件 | 输出 |
| --- | --- |
| [pwm-loop.json](../examples/pwm-loop.json) | 1 kHz、50% 占空比、100 个脉冲一组 |
| [stepdir-loop.json](../examples/stepdir-loop.json) | 1 kHz、方向 0、100 步一组 |
| [encoder-loop.json](../examples/encoder-loop.json) | A/B 每通道 1 kHz、100 周期、每 25 周期一个 Z |
| [i2s-loop.json](../examples/i2s-loop.json) | 48 kHz、16 位左右声道、左声道自增 |
| [manchester-loop.json](../examples/manchester-loop.json) | 10 kbit/s、四字节载荷，前两字节大端自增 |
| [dmanchester-loop.json](../examples/dmanchester-loop.json) | 10 kbit/s、差分 Manchester 固定载荷 |
| [nec-loop.json](../examples/nec-loop.json) | 38 kHz 载波，地址 0x10、命令从 0x20 自增 |
| [rc5-loop.json](../examples/rc5-loop.json) | 36 kHz 载波、基本 RC5 原始帧 0x3000 |
| [ws2812-loop.json](../examples/ws2812-loop.json) | 三个 GRB 像素，首字节自增 |
| [modbus-loop.json](../examples/modbus-loop.json) | 19200 8E1、功能码 06、寄存器值自增并重算 CRC |
| [i2c-write-loop.json](../examples/i2c-write-loop.json) | 地址 0x50、5 kHz、忽略 ACK，完整数据自增 |
| [onewire-loop.json](../examples/onewire-loop.json) | reset + 原始 LSB 优先写时隙，忽略 Presence |
| [can-loop.json](../examples/can-loop.json) | 标准 ID 0x123、500 kbit/s、自动 CRC15/位填充，忽略 ACK |
| [can-extended-loop.json](../examples/can-extended-loop.json) | 扩展 ID 0x18ff1234，500 kbit/s |
| [lin-loop.json](../examples/lin-loop.json) | ID 0x12、19200 baud、PID 与增强 checksum 自动生成 |
| [lin-header-loop.json](../examples/lin-header-loop.json) | 只发 ID 0x12 的 header，响应阶段不填数据 |
| [dmx-loop.json](../examples/dmx-loop.json) | 250 kbit/s、完整 512 通道，未提供的通道填零 |
| [dshot-loop.json](../examples/dshot-loop.json) | DShot600、值 0、自动生成校验 |

## 固定引脚和参数

除 Modbus 外，新协议使用 `signals mode wave` 和 `signals wave ...`。
GP3 为高有效帧标记，从发送准备到该事务结束保持高；它不是外部握手。
其余未使用引脚为输入/高阻。所有示波器探头与板子共地。

| 协议 | GP0 | GP1 | GP2 | GP3 | config 的 rate / option |
| --- | --- | --- | --- | --- | --- |
| pwm | PWM | 未用 | 未用 | 帧标记 | 频率 1..100000 Hz / 占空比 10..990 千分比 |
| stepdir | STEP | DIR | nENABLE | 帧标记 | 步频 1..100000 Hz / 方向 0 或 1 |
| encoder | A | B | Z | 帧标记 | 每通道周期频率 1..100000 Hz / 方向 0 或 1 |
| i2s | BCLK | WS | DATA | 帧标记 | 采样率 8000..48000 Hz / 字长 16、24 或 32 |
| manchester | 编码数据 | 未用 | 未用 | 帧标记 | 位率 100..1000000 / 极性 0 或 1 |
| dmanchester | 编码数据 | 未用 | 未用 | 帧标记 | 位率 100..1000000 / 初始极性 0 或 1 |
| nec | 调制信号 | 正极性包络 | 未用 | 帧标记 | 载波 30000..60000 Hz / 0=纯包络，1=调制 |
| rc5 | 调制信号 | 正极性包络 | 未用 | 帧标记 | 载波 30000..60000 Hz / 0=纯包络，1=调制 |
| ws2812 | DATA | 未用 | 未用 | 帧标记 | 固定 800000 bit/s / reset 300..1000 µs |
| modbus | UART TX | 未用 | 未用 | 未用 | 独立 config：1200..115200 baud，固定 8E1 |
| i2c-write | SDA 开漏 | SCL 开漏 | 未用 | 帧标记 | 2000..100000 Hz / 7 位地址，bit8=内部弱上拉 |
| onewire | DQ 开漏 | 未用 | 未用 | 帧标记 | 固定 14285（70 µs 时隙）/ bit0=reset，bit1=内部弱上拉 |
| can | CAN TXD 逻辑 | 未用 | 未用 | 帧标记 | 10000..1000000 bit/s / 0=11 位 ID，1=29 位 ID |
| lin | LIN TXD 逻辑 | 未用 | 未用 | 帧标记 | 1000..20000 baud / 0=classic，1=enhanced checksum |
| dmx | DMX TXD 逻辑 | 未用 | 未用 | 帧标记 | 固定 250000 bit/s / 通道数 1..512 |
| dshot | DShot 信号 | 未用 | 未用 | 帧标记 | 150000、300000 或 600000 bit/s / telemetry 位 0 或 1 |

示例原生命令：

```text
signals mode wave
signals wave config pwm 1000 500
signals wave data 64000000
signals wave send
signals wave loop 100
signals wave status
signals wave stop
signals wave release
```

wave config 会清除旧载荷、计数规则和流程表，防止协议更换后误用载荷布局。
普通 loop 在完整事务成功后自动更新计数字段；流程程序通过显式 STEP 更新。
运行中禁止修改，镜像写入和管理复位与输出互斥。mode none 停止并释放全部引脚。

## 各模式载荷与边界

### PWM、STEP/DIR 和编码器

PWM/STEP 的 data 是 **4 字节小端脉冲数量**，例如 `64000000` 表示 100。
数量 1..4096，且一次事务不超过 1 秒；例如 100 Hz 最多 100 个。
占空比和频率为 config 参数，计数器修改载荷只改变脉冲数量，不会自动扫频。

STEP 为 50% 占空比；DIR 和 nENABLE 在首个 STEP 前建立约 5 µs，发送期间使能低，
停止后 STEP 低、nENABLE 高，DIR 保留。实际驱动器的建立时间与使能要求需按型号核对。
本版不包含加减速曲线；板子只输出控制信号，不直接驱动电机。

编码器 data 是 **小端 uint32 周期数 + 小端 uint32 每圈周期数**，共 8 字节。
周期数 1..4096 且不超过一次 1 秒；每圈周期数 1..4096。
方向 0 为 `00→01→11→10→00`（按 GP1:GP0 表示），方向 1 反向。
每一 A/B 完整周期含 4 个相位变化；Z 在每圈第一个完整周期为高。
每个事务从相位 00 和圈内位置 0 重新开始，不跨事务维持绝对位置。

### I²S

data 为 **大端左样本 + 大端右样本**，可包含多对，样本字节数必须与 16/24/32 位配置一致。
左 WS=0，右 WS=1；MSB 优先，WS 在下一字 MSB 前一位变化。
WS 空闲为高，起始先切换为低并发送一个边界 dummy bit，再发左声道 MSB，
最后有收尾下降沿。无 MCLK。

这是**有限样本突发**发生器：一次 SEND 内 BCLK 连续；不同 SEND 之间时钟停止，
不能作为无缝持续播放音频的时钟源。所有样本仍受 256 字节载荷上限约束。
counter 应按大端配置，改变原始样本位型；不自动做有符号饱和或音频合成。

### Manchester 和差分 Manchester

字节 MSB 优先。普通 Manchester 极性 0 定义 `0=低→高，1=高→低`，极性 1 反转。
差分 Manchester 每位中间必翻转，0 在位开始翻转、1 不翻转；option 为初始电平，
在空闲及首位前先建立该电平。
解码器必须配置相同约定。每次事务重新建立初始相位。
载荷最多 256 字节，且按位率计算的编码时间不超过 1 秒。
这里的“差分 Manchester”是编码名称，输出仍为单根 3.3 V 逻辑线。

### 红外 NEC 和 RC5

GP0 提供载波调制或纯正极性包络；GP1 始终提供正极性包络。
这与许多红外接收头输出的反相包络不同，示波器解码时按需要反相。
载波约 1/3 占空比，每个 mark 边界重新开始载波，相邻 mark 之间为低。
发射真实红外需要另接发射管及驱动电路。

NEC data 为 **地址一字节 + 命令一字节**，自动补地址反码和命令反码，LSB 优先。
时序为 9 ms mark、4.5 ms space、560 µs mark、560/1690 µs space，末尾 560 µs mark，
并追加 40 ms 静默。每次 SEND 为完整帧；不自动发送 NEC 长按 repeat 短帧，不支持扩展地址。
自增命令时每次重新生成对应反码。

基本 RC5 data 为 **大端 14 位原始帧**（两起始位必须为 1），范围 `3000..3fff`：
`S1 S2 Toggle Address(5) Command(6)`。半位 889 µs，MSB 优先，1=space/mark，0=mark/space，
帧尾追加 90 ms 静默。Toggle 位由载荷控制，重复发送不自动翻转；不支持 RC5X。
若通过 counter 改整个帧而越过起始位约束，下一次 SEND 会报错停止。

### WS2812

data 按线上顺序直接给出 **GRB 三字节一组**，1..85 个像素。
固定 800 kbit/s，每位 1.25 µs；0 高 0.375 µs，1 高 0.75 µs，其余时间为低。
事务前后均保持配置的 reset/latch 低时间，默认 300 µs。
这些参数按所列 WS2812B-V5/W 资料选取，不代表兼容所有 WS281x/SK6812 变种。
实际灯带供电与输入高电平门限需按具体型号核对；3.3 V 示波器测试无需灯带。

### Modbus RTU 报文发送

```text
signals mode modbus
signals modbus config 19200
signals modbus data 010600010000
signals counter set 4 2 be 1
signals modbus frame
signals modbus loop 100
signals modbus stop
```

data 为 **地址 + 功能码 + 原始 PDU 数据，不含 CRC**，2..254 字节。
允许地址 0..247（含广播）、非零功能码；PDU 内容由调用者提供，不按功能码自动构造或验证。
frame 命令回读下一完整报文，包括低字节优先 CRC16。每次 SEND 都根据当前载荷重算 CRC。
如 `01030000000a` 自动成为 `01030000000ac5cd`。

固定 8E1。发送前后都等待至少 3.5 个 11 位字符的静默时间；高于 19200 baud 时等待 2 ms，
其余向上取整到毫秒（1200=33 ms、9600=5 ms、19200=3 ms）。loop/WAIT 在此基础上额外等待。
本版是报文信号发生器，不等待响应、不实现请求/响应超时和重试、也不模拟被询问的从站。
`bytes_sent` 统计原始载荷字节，不含补充 CRC，wire_bytes 为实际上线长度。
连接真实 RS-485 总线需要外部收发器；当前 GP0 只输出 UART 逻辑。

### I²C 完整写帧，忽略 ACK

JSON 的 `protocol` 为 `i2c-write`，config 包含 `address`、`hz`、`ignore_ack: true` 和
`internal_pullups`（默认 false）。它是与原 `i2c` 硬件主机和 `i2c-scope` 地址诊断独立的生成模式。
原生命令例如：

```text
signals mode wave
signals wave config i2c-write 5000 336
signals wave data 0055aaff
signals wave loop 100
```

336 = 地址 0x50 + bit8 内部弱上拉。data 为原始写数据，不含地址字节；固件先发地址和 W=0，
再逐字节发出载荷，每字节都有第九时钟，最后 STOP。ACK 时隙 SDA 为输入/高阻，
没有从设备时线上读到的是 NACK，但生成器继续发送，不伪造 ACK。
支持 1..256 字节，且 `(字节数+1)*9+4 <= hz`，保证约 1 秒内完成。
不支持读取、重复 START、时钟拉伸、仲裁与错误恢复；需要处理真实应答时继续使用原硬件 I²C。

GP0/GP1 输出锁存始终为 0，PIO 通过方向切换实现拉低和释放，从不主动推高。
实际总线需要分别上拉到 3.3 V；内部弱上拉仅用于短线示波器测试，优先从 2～5 kHz 开始。
忽略 ACK 不能改善弱上拉的上升沿。每次发送前检查两线已高，若被持续拉低则报错停止。

### 1-Wire 写时隙，忽略 Presence

JSON 的 `protocol` 为 `onewire`，config 为 `reset`（默认 true）、`ignore_presence: true`、
`internal_pullups`（默认 false）。原生 `config onewire 14285 3` 表示 reset 与内部弱上拉都开。
GP0 为开漏 DQ，需要上拉到 3.3 V；开始前 DQ 被拉低时拒绝发送，停止后释放。

data 是 1..256 字节原始数据，LSB 优先。reset 拉低 480 µs，随后释放 480 µs，
包括留给从设备的 Presence 时段；不采样 Presence。每写位占 70 µs，
写 1 拉低 6 µs、释放 64 µs；写 0 拉低 60 µs、释放 10 µs。
ROM 指令、功能指令及设备所需 CRC 都由 data 提供，不自动构造；
不支持 ROM 搜索、读回、Overdrive 或寄生供电强上拉。例子中的 `cc4e...` 是原始命令序列。

### 经典 CAN 数据帧，忽略 ACK

JSON 的 `protocol` 为 `can`，config 为 `bitrate`、`extended`（默认 false）、`ignore_ack: true`。
data 为 **4 字节大端 ID + 0..8 字节数据**；ID 必须符合 11/29 位范围，DLC 由数据长度推导。
例如 `000001230055aaff` 是标准 ID 0x123、数据 `0055aaff`。
每次根据当前 ID/数据重新计算 CRC15，并在 SOF 至 CRC 序列末尾执行五同位反向填充，
随后发送 CRC delimiter、保持隐性的 ACK slot、ACK delimiter、EOF 和 intermission。

GP0 只输出收发器的 TXD 逻辑：0=dominant、1=recessive，空闲高。
它不是 CAN_H/CAN_L，连接真实 CAN 需要收发器。
不采样 ACK、仲裁、错误标志或总线忙闲，不自动重发，不支持 Remote/CAN FD。
没有 ACK 时也只计“波形编排发送完成”；这不能视为完整 CAN 控制器或总线交付成功。

### LIN header / 完整帧

JSON 的 `protocol` 为 `lin`，config 为 `baud` 和 `enhanced_checksum`（默认 true）。
data 为 **6 位 ID 一字节 + 可选 1..8 字节数据**，ID 0..61，PID 奇偶位自动添加。
只给 ID 时仅发送 header，不替从站填写响应；给了数据则生成完整帧和 checksum。
14 bit BREAK、1 bit delimiter、SYNC=0x55、PID，数据阶段为 8N1。
classic checksum 只含数据；enhanced 包含 PID，诊断 ID 60/61 始终使用 classic。
GP0 为普通 UART 极性的 TXD 逻辑，空闲高；实际 LIN 总线需要收发器。
本版不接收响应或碰撞检测，也不提供从站/调度表管理功能。

### DMX512

JSON 的 `protocol` 为 `dmx`，config 的 `channels` 为 1..512（默认 512）。
data 为 **start code + 顺序通道数据**，共 1..256 字节；未提供的已配置通道补零。
因此可输出完整 512 通道帧，但当前最多给前 255 个通道指定非零值。
帧为 176 µs BREAK、12 µs MAB、250 kbit/s 8N2 的 start code 和通道，
最后至少 1200 µs MARK；GP0 空闲高。默认示例 start code=0。
GP0 仅是 TXD 逻辑，实际 DMX 差分线路需要 RS-485 收发器。不实现 RDM 回复。

### DShot

JSON 的 `protocol` 为 `dshot`，config 为 `bitrate`（150000/300000/600000）与 `telemetry`（默认 false）。
data 为 **两字节大端 11 位值 0..2047**，不含 telemetry 和 checksum；
固件拼接 telemetry 位并自动生成四位 XOR checksum，MSB 优先。
每位高电平占比约为 0=3/8、1=6/8，帧后保持低至少 50 µs。
普通单向 DShot，GP0 空闲低；即使请求 telemetry 也不读取，不实现双向反相 DShot。
值 0 为停止，1..47 为协议命令，48..2047 为油门；默认示例固定发送 0。

## 时序、停止和验证边界

wave 使用 PIO1 的 4 条 EXEC/延时指令和一个状态机，普通路径使用一个 DMA 通道；
0.15.0 的 I²C-write 链式路径使用两个 DMA 通道，通道仍由 Zephyr 统一分配。
该路径为实验实现；最终批量版本尚待实板验收，不能沿用早期逐帧试验镜像的测量结果作为其验证结论。
0.14.0 使用两个各 20000 命令字的静态缓冲，每个 80000 字节，合计约 156.3 KiB。
当前帧通过 DMA 发送时，CPU 可在另一缓冲构建下一帧，不改写 DMA 正在读取的缓冲。
预构建只跨越无等待的流程指令；遇到正 WAIT、流程结束或预览扫描上限时回退到按需构建。
GPIO 电平切换由 PIO 执行，CPU 不逐边沿供数；GP3 只是帧标记，不是精密外部触发输入。
64 MHz PIO 目标时钟可能使用分数分频，各协议时长按周期取整，实际周期和边沿需测量。
FIFO 供数不足或 DMA 故障导致报错停发，不算完整成功帧。

单事务约 1 秒以内。普通路径 stop 等本次完整事务完成后停止；I²C-write 链式路径还会
排空当前批及已经交给硬件的一批后继。简单 SEND / STEP / JUMP 循环每批最多 16 帧，目标时长约 16 ms，
单帧较长时仅一帧；有限次数严格限制排队数量。链式供数避免每帧 CPU 重装间隔，仍保留 I²C 的 STOP / 总线空闲，
正 WAIT 会断开链。CPU 供数不及时报告欠载停发，不静默重发旧数据。其他路径的事务之间
仍有 MCU 调度/编排间隔。计数修改后若载荷越界，
下一次发送会拒绝/报错停止，不截断或静默限制数量。

状态报告 `backend=pio-wave`、`protocol`、`rate`、`option`、`wave_sm`、`wave_dma`、
`wave_words`、`wave_cycles`；后两项是最近一次启动缓冲的命令数和理论周期数，
批量链式路径描述整批，不能替代仪器读数。
另有 `wave_buffers=2`、`wave_completion=pio-irq`、`wave_prefetch_ready` 和 `wave_prefetch_hits`，
分别说明缓冲数量、完成通知方式、成功预构建数及匹配复用数；计数自本次启动累计。
0.15.0 另有 `wave_chain=on|off`、`wave_dma2`、`wave_chain_links` 和 `wave_chain_underruns`，
表示实际链式开关、第二 DMA、成功连接数及欠载累计数。停止时可用 `signals wave chain on|off` 切换；
这不改变 JSON 协议、载荷或流程定义，重新上电恢复默认开启。
Modbus 报告 `backend=pio-modbus`、实际载荷/线上长度、baud 和 silence_ms。
I²C-write、1-Wire、CAN 另报告 `response=ignored`，其中 `open_drain_mask`
说明实际开漏引脚，`internal_pullups` 说明是否启用弱上拉。

主机模型检查生产 C 编排代码的位序、相位、理论时长、帧格式和 CRC；
实板检查完成状态、停止、计数、独立运行和资源切换。
外部示波器解码、实际频率/占空比、带负载边沿和真实器件接收需分别验收。

协议参考：[NXP I²S](https://www.nxp.com/docs/en/user-manual/UM11732.pdf)、
[Modbus 串行指南](https://www.modbus.org/file/secure/modbusoverserial.pdf)、
[Worldsemi WS2812B-V5/W](https://www.world-semi.com/web/userfiles/productfile/WS2812B_V5WDatasheet_V6.1_EN.pdf)、
[Arduino-IRremote NEC](https://github.com/Arduino-IRremote/Arduino-IRremote/blob/master/src/ir_NEC.hpp)、
[Arduino-IRremote RC5](https://github.com/Arduino-IRremote/Arduino-IRremote/blob/master/src/ir_RC5_RC6.hpp)。

0.9.0 参考：[NXP I²C UM10204](https://www.nxp.com/docs/en/user-guide/UM10204.pdf)、
[Analog Devices 1-Wire 时序](https://www.analog.com/en/resources/technical-articles/2022/07/16/06/39/1wire-communication-through-software.html)、
[NXP CAN 协议与 CRC](https://www.nxp.com/docs/en/reference-manual/BCANPSV2.pdf)、
[TI LIN](https://www.ti.com/lit/an/sdaa220a/sdaa220a.pdf)、
[ESTA DMX512 指南](https://tsp.esta.org/tsp/documents/docs/DMX512-A_Guide_%288x10%29_ESTA.PDF)、
[Betaflight DShot](https://betaflight.com/docs/development/API/Dshot)。
