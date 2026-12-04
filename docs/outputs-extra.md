# 0.10.0 协议发送扩展

本版增加 SENT、PS/2、Microwire、SMBus PEC、SBUS、CRSF、HDLC 风格同步帧、JTAG 和 SWD。
它们使用 `signals mode wave`、PIO1 EXEC/DMA 和同一份 20000 字事务缓冲，
复用 SEND/STEP/WAIT/DATA/JUMP，不等待外部反馈。一次运行一种模式，配置及流程只保存在 RAM。
成功计数表示编排事务输出结束，不代表目标接收、EEPROM 写入或调试读写成功。

## 固定引脚

所有信号为 3.3 V，GP3 是高有效事务标记，未使用引脚为输入/高阻，示波器与板子共地。

| 模式 | GP0 | GP1 | GP2 | GP3 |
| --- | --- | --- | --- | --- |
| sent | SENT | 未用 | 未用 | 标记 |
| ps2 | DATA 开漏 | CLOCK 开漏 | 未用 | 标记 |
| microwire | DI | CLK | CS，高有效 | 标记 |
| smbus | SDA 开漏 | SCL 开漏 | 未用 | 标记 |
| sbus | 串行数据 | 未用 | 未用 | 标记 |
| crsf | UART TX | 未用 | 未用 | 标记 |
| hdlc | DATA | CLOCK，接收侧上升沿采样 | 未用 | 标记 |
| jtag | TCK | TMS | TDI | 标记 |
| swd | SWDIO，推挽/三态 | SWCLK | 未用 | 标记 |

JTAG 不接 TDO、不采样返回；Microwire 不接 DO。PS/2 和 SMBus 不主动推高，需上拉到 3.3 V；
短线示波器例子明确启用内部弱上拉，SMBus 使用 5 kHz，不能代替外部上拉电气验收。
SWDIO 在主机发送期间推挽，在换向、ACK 和读回阶段为高阻；它不是开漏。

## 下载和切换

```sh
~/Zephyr/.venv/bin/python tools/program.py run examples/sent-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/ps2-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/microwire-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/smbus-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/sbus-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/crsf-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/hdlc-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/jtag-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/swd-loop.json
~/Zephyr/.venv/bin/python tools/program.py status
~/Zephyr/.venv/bin/python tools/program.py stop
```

run 会完整校验 JSON，停止并释放旧模式，下载配置/载荷/流程、回读比较、再启动并退出。
随后 MCU 独立执行，保持供电即可。运行中先 stop 才能修改。
各模式载荷布局不同，切换 config 会清空旧载荷、计数规则和流程表。

另有 `microwire-enable-loop.json`、`microwire-read-loop.json`、`smbus-block-loop.json`、
`crsf-raw-loop.json`、`hdlc-nrzi-loop.json`、`jtag-dr-loop.json`、`jtag-raw-loop.json`、
`swd-read-loop.json` 和 `swd-reset-loop.json` 展示其他操作。JTAG/SWD 的“读”只留时钟/返回时隙，
不回传目标数据；Microwire READ 也不采样 DO。

## SENT fast channel

config：`tick_us` 为 3..90（默认 3），`pause_ticks` 为 0 或 12..768（默认 0）。
data：**STATUS 一字节 + 1..6 个 DATA nibble，每个 nibble 各占一字节且必须为 0..15**。
例如 `00070408070408` 为状态 0、数据 7/4/8/7/4/8；不包含 CRC。

GP0 空闲高。每个脉冲低 5 tick，周期为同步 56 tick、状态/数据/CRC 各 12+nibble tick。
CRC 使用推荐的 J2716 增广方法：seed=5、poly=0xD，只含数据不含状态，额外处理一个零 nibble。
可选 pause 使用配置的周期。最后补一个低 5 tick/高 7 tick 的终止脉冲，
其下降沿确定前一个 CRC/pause 周期终点；下一 SEND 从新的同步脉冲开始，跨事务不连续。
不支持 slow channel 消息管理、SPC、传感器专用 CRC 变种。

示例对首个数据 nibble 自增 0..15，有限内循环后 DATA 恢复初始值，再外循环。
计数器本身按字节/整数字段回绕，不自动按四位回绕；直接加至 16 后再 SEND 会报错停止。

## PS/2 设备到主机发送

config：`hz` 为 10000..16700（默认 12000），`internal_pullups` 默认 false。
data：1..256 字节原始扫描码/数据。
发送前 CLOCK/DATA 释放至少 100 µs；每字节为 start=0、8 位 LSB、奇校验、stop=1，
设备侧由板子产生 CLOCK，数据在下降沿采样，字节后释放 100 µs。
发送前两线被拉低时拒绝启动，停止后两线释放。
不接收主机命令，不执行运行中的 inhibit/重发协商；不是完整 PS/2 键鼠设备栈。
示例 `1c f0 1c` 是按下/释放的原始扫描码序列。

## Microwire / 93Cxx 命令波形

config：`hz` 10000..1000000（默认 100000）、`address_bits` 6..9（默认 6）、
`word_bits` 为 8 或 16（默认 16）。data 为：

```text
opcode(一字节0..3) + address(BE16) + 可选数据字（8位一字节，16位BE16）
```

自动发 Start=1、两位 opcode、配置位数的地址，均 MSB 优先，CS 高有效。
opcode 1 为 WRITE，必须附数据；opcode 2 为 READ，追加一个 dummy 及一个字的数据时钟，
不采样 DO；opcode 3 为 ERASE；opcode 0 按地址最高两位选择：00 EWDS、01 WRAL、10 ERAL、11 EWEN。
WRAL 必须附数据，其余控制命令不附数据。地址必须放得下配置位数。
完成后先拉低 CLK，再撤销 CS；不等待 Ready/Busy，不自动 EWEN，不代表 EEPROM 已写入。
例如 6 地址位、16 位数据下 `0100011234` 为 WRITE 地址 1、数据 0x1234。

## SMBus 写事务与 PEC

config：`hz` 2000..100000（默认 5000）、`address` 8..0x77（默认 0x50）、
`transaction` 为 `byte`/`word`/`block`（默认 word）、`internal_pullups` 默认 false、`ignore_ack: true`。

| transaction | data（不含地址和 PEC） |
| --- | --- |
| byte | command + 一字节值，共 2 B |
| word | command + 原始小端字，共 3 B |
| block | command + count(1..32) + 对应 count 字节，共 3..34 B |

每次发送根据 address+W 和全部 data 重算 CRC8 PEC（poly=0x07、seed=0），
最后将 PEC 作为额外一字节发送。每字节保留第九时钟、释放 SDA，忽略 ACK/NACK，完整结束 STOP。
不处理 clock stretching、仲裁、读取、Alert/Host Notify；是写帧生成模式，不是完整 SMBus 主机。
示例 `10 00 10` 表示 command 0x10、word 原始值 0x1000，小端自增。

## SBUS

config：`inverted` 默认 true；固定 100000 baud、8E2。
data：**16 路小端 uint16 通道值（每路 0..2047）+ flags 一字节（0..15）**，总长 33 B。
flags bit0/1 是数字通道 17/18，bit2 frame lost、bit3 failsafe。
自动封装 0x0F、22 字节 11-bit 通道打包、flags、0x00，生成普通 SBUS 的 25 B 帧。
默认反相，空闲低；`inverted: false` 时空闲高。每帧后保留 3 ms 空闲，WAIT/loop 额外增加间隔。
不实现 SBUS2 遥测与返回处理；通道为原始数值，不自动映射为微秒。
示例从 992 起自增通道 1，1024 次后 DATA 恢复初值，避免越过 2047。

## CRSF

config：`address` 0..255（默认 0xC8）、`channels` 默认 true；固定 420000 baud、8N1、空闲高。
channels=true 时 data 为 **16 路小端 uint16 通道值（每路 0..2047）**，总长 32 B；
自动生成 type=0x16 的 22 B 通道打包及完整 26 B 帧。
channels=false 时 data 是 **type + 原始 payload**，总长 1..61 B。
固件补 address、length 和覆盖 type/payload 的 CRC8-DVB-S2（poly=0xD5），线上最长 64 B。
扩展帧目标/源、特定命令的内层校验与语义由原始 payload 提供，固件不构造或验证。
帧后至少 100 µs 空闲；不接收遥测、不协商链路速率、不实现完整遥控链路。
默认通道示例同 SBUS，通过有限内循环及 DATA 恢复避免越界。

## HDLC 风格同步帧

config：`bitrate` 100..1000000（默认 100000），`encoding` 为 nrz（默认）或 nrzi。
data 是 1..256 B 原始帧体，不含 flag/FCS，地址、control、protocol 等由调用者提供。
自动计算 CRC16/X25：seed=0xFFFF、反向 poly=0x8408、末尾取反，低字节先发。
前后加 0x7E，所有字节 LSB 优先；帧体和 FCS 内连续五个 1 后插入 0，flag 不填充。
NRZI 使用 0 翻转、1 保持，每次 SEND 从 DATA=1 开始；CLOCK 在上升沿采样，帧末回低。
按最坏填充量限制单事务约 1 秒以内。只提供同步封装，不做 PPP/LCP、重传、接收或 FCS32。
多次 SEND 之间时钟停止，不作为连续链路的帧间填充时钟源。

## JTAG 发送

config：`hz` 1000..1000000（默认 100000）、`mode` raw/ir/dr（默认 dr）、`bits` 0..2048（默认 0）。
每次 SEND 均先发送 TMS=1 六个时钟，进入 Test-Logic-Reset，再 TMS=0 进入 Run-Test/Idle。

- mode=raw：data 每字节是一个周期的 TMS/TDI 对，bit0=TMS、bit1=TDI，值 0..3；bits 必须为 0。
- mode=ir/dr：data 为 LSB 优先位流；bits=0 时发送全部字节，非零时 data 长度须等于 ceil(bits/8)，
  最后一字节未用高位必须为 0。自动进入 Capture/Shift，最后一位 TMS=1 退出，再 Update 并回 Idle。

例如 mode=ir、bits=4、data=`0a`，发送四位 IR；mode=dr、bits=32 可发送一个四字节寄存器位流。
不采样 TDO，不管理多器件链和器件专用指令；不实现调试器、烧录器或指令结果验证。
每次 SEND 的复位会清除前一事务的 TAP 状态，要保留 IR 后执行 DR 等连续序列应在一个 raw 帧内编排。
单事务按时钟数限制约 1 秒内完成。

## SWD 请求波形

config：`hz` 1000..1000000（默认 100000）、`mode` write/read/reset（默认 write）、
`line_reset` 默认 true、`swj_switch` 默认 false、`internal_pullups` 默认 false、`ignore_ack: true`。
data 的 descriptor 为 `(APnDP & 1) | ((寄存器地址 >> 2) << 1)`，只能为 0..7，
对应 DP/AP 的地址 0/4/8/12。

| mode | data |
| --- | --- |
| write | descriptor + LE32 原始值，共 5 B |
| read | descriptor，共 1 B |
| reset | 固定 00 占位，共 1 B |

自动构造 Start/APnDP/RnW/A2/A3/Parity/Stop/Park 八位请求，LSB 优先。
line_reset 发送 56 个 1 和 8 个 0；swj_switch 会在两段 56 个 1 之间插入 0xE79E 的 16 位 JTAG-to-SWD 序列。
reset 模式始终发送复位序列。write 模式释放 1 TA + 3 ACK + 1 TA，再发送 32 数据位/偶校验和 8 个空闲 0。
read 模式释放 1 TA + 3 ACK + 32 RDATA + parity + 1 TA，再发送 8 个空闲 0；不采样任何返回。
方向释放在首个 TA 下降沿之前完成；该边界时钟高/低半周期有 5 个 PIO 周期的转移，位周期总长保持。
事务结束/停止后 SWDIO 释放，SWCLK 低；主机驱动阶段为推挽，不能将其当开漏线强制拉低。
无目标时 ACK/RDATA 可能为全 1，不伪造 OK，也不报告返回寄存器值。
忽略 ACK 不处理 WAIT/FAULT、target reset、AP posted read 或重试；不保证真实调试事务有效。

## 原生 config 参数对应

使用 `signals wave config <name> <rate> <option>`：

| name | rate | option |
| --- | --- | --- |
| sent | tick_us，3..90 | pause_ticks，0 或 12..768 |
| ps2 | CLOCK Hz | 0/1，内部弱上拉 |
| microwire | CLK Hz | 地址位数 6..9，bit8=16 位字（否则 8 位） |
| smbus | SCL Hz | address，bit8=弱上拉，bits9..10=byte0/word1/block2 |
| sbus | 固定 100000 | 0=正相，1=反相 |
| crsf | 固定 420000 | address，bit8=通道模式 |
| hdlc | bit/s | 0=NRZ，1=NRZI |
| jtag | TCK Hz | raw0/ir1/dr2，bits8..19=位数，0 表示完整字节 |
| swd | SWCLK Hz | write0/read1/reset2，bit8=弱上拉，bit9=line reset，bit10=SWJ switch |

例如 `signals wave config swd 100000 768` 与默认 write/line_reset/内部弱上拉配置一致。
全部时序由目标 64 MHz PIO 时钟按周期取整，分数分频、引脚负载和实际频率需仪器测量。
主机模型验证编排，实板检查完成/停止/独立运行，均不代替示波器解码和真实设备接收验收。

参考：[TI SENT](https://software-dl.ti.com/msp430/esd/MSPM0-SDK/2_10_00_04/docs/english/middleware/sent/doc_guide/doc_guide-srcs/Users_Guide.html)、
[Microchip SENT CRC](https://onlinedocs.microchip.com/oxy/GUID-04B5982F-17EC-4A6E-B7FE-72DF0A5463B9-en-US-3/GUID-23F22D39-15E3-4B81-A752-CC095EE469F1.html)、
[Microchip PS/2](https://ww1.microchip.com/downloads/en/DeviceDoc/00002622A.pdf)、
[Microwire](https://ww1.microchip.com/downloads/en/devicedoc/21712B.pdf)、
[SMBus](https://smbus.org/specs/SMBus_3_3_20240512.pdf)、
[SBUS 实现参考](https://github.com/ArduPilot/ardupilot/blob/master/libraries/AP_RCProtocol/AP_RCProtocol_SBUS.cpp)、
[CRSF 帧定义](https://github.com/ExpressLRS/ExpressLRS/blob/master/src/include/crsf_protocol.h)、
[RFC1662](https://www.rfc-editor.org/rfc/rfc1662.txt)、
[Arm ADI](https://documentation-service.arm.com/static/622222b2e6f58973271ebc21)。
