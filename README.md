# Signals

基于官方 Raspberry Pi Pico 2 W 和 Zephyr 4.5.0 的基础数字协议发生器。
输出为 3.3 V 数字逻辑，用于模拟协议发送和脉冲时序；不包含模拟任意波形输出。

当前已确认的接口分工：

| 接口 | 用途 |
| --- | --- |
| 板载 Micro-USB，单 CDC ACM | 上位机控制、状态查询和 MCUmgr 有线升级 |
| UART1：GP8 TX、GP9 RX、GND | 独立日志；串口交互和恢复升级尚未实现 |
| 板载 Wi-Fi | OTA 固件传输 |
| GP0～GP3、GND | 固定数字输出口，按所选协议复用，具体分配见数字输出说明 |

详细设计见 [设计基线](docs/design.md)，构建与上板步骤见 [开发说明](docs/development.md)。

PyQt6 上位机已提供协议参数表单、流程编辑、自增减、USB 控制、状态 / 日志及在线升级。
“从设备读取”可将板端协议、当前载荷、计数器和完整指令表载入草稿，并导出 JSON，保持板端运行状态：

```sh
./tools/gui.sh
# 离线演示
./tools/gui.sh --demo
```

使用方法、依赖与验证边界见 [PyQt6 上位机说明](docs/gui.md)。
自行开发控制端请从 [设备控制与通信协议](docs/communication.md) 开始，包含 Shell 命令、
SMP / USB 报文格式、采集字段、ACK / 覆盖处理、升级和超时恢复。

0.14.0 移除流程指令固定 1 ms 等待，并为 PIO wave 增加双缓冲预构建和帧尾 IRQ 完成通知。
CPU 可在当前帧发送时准备下一帧，保留显式 WAIT、自增减和停止语义；跨帧仍有 CPU 交接开销，
不承诺无缝输出。128 KiB 原始采集缓冲保留，详见 [流程时序](docs/program.md)。

0.15.0 为 I²C-write 增加双 DMA 硬件链式供数，已准备帧之间无需 CPU 重启 PIO；
简单循环在现有双缓冲中按批预构建，保留协议空闲时间、正 WAIT 和有限次数；停止时排空当前批及已排队后继批。
停止后可用 `signals wave chain off` 回退到原交接路径；其他协议保持原实现。
该链式路径当前为实验实现：最终批量镜像已完成构建、签名和在线启动，主机测试通过；
最终版本的实板时序、停止和输出 / 采集并行验收尚未完成，详见 [开发记录](docs/development.md)。

0.11.0 新增 PIO2 固定 8 路原始采集（GP10～GP17），支持 1 kS/s～10 MS/s 的 13 个固定采样率档位、
边沿触发、65536 点单次采集、无损 RLE / RAW 自适应存储和 `.sigcap` 文件。
当前使用 **128 KiB 环形连续记录**：双 DMA 硬件交替采样、USB 持续读取、逐块 CRC / 序号校验、
`.sigstream` 磁盘追加记录与 PyQt 滚动波形；满缓冲继续覆盖，界面与文件保留缺失区间和死区时长。GUI 默认连续模式，
保留高速单次模式。两种模式均可与 PIO1 输出并行。
0.13.0 还支持 10% / 50% 预触发单次窗口，先采历史再等待边沿，触发后采满停止，波形以 T=0 显示。
详见 [数字采集说明](docs/capture.md)。

当前 0.15.0 固件包含下述数字协议发送及载荷计数，USB CDC Shell、UART1 日志、板载 LED 心跳、MCUboot 签名双槽启动、
USB 在线升级和 Wi-Fi SMP/UDP OTA。首次安装 MCUboot 需要 BOOTSEL，之后使用签名
`.bin` 在线上传、重启并确认新镜像，无需反复按键。

USB 命令包括 `signals info`、`signals status`、`signals reboot`、
`signals bootsel`、`signals ota on/off`、`signals mode ...`、`signals uart/spi/i2c/wave/modbus ...` 和
`signals counter ...`、`signals standalone on/off` 和 `signals program ...`。LED 每 500 ms 翻转一次；
`signals status` 返回心跳计数、LED 错误、镜像确认状态和 Wi-Fi 地址。
控制回复使用 USB，后台日志独立从 UART1 输出。

```sh
./tools/build.sh
# USB 自动识别 Signals 设备；命令会完成上传、试启动、版本/哈希回读和确认
~/Zephyr/.venv/bin/python tools/update.py update build/ota/firmware/zephyr/zephyr.signed.bin
# 无线使用相同的签名文件，地址从 signals status 或 local/device.json 获取
~/Zephyr/.venv/bin/python tools/update.py --host <设备IPv4地址> update build/ota/firmware/zephyr/zephyr.signed.bin
```

Wi-Fi 凭据和签名私钥仅保存在受忽略的 `local/`，请保留签名私钥。
详细接线、初次安装、Wi-Fi 配置和实板验证记录见 [开发说明](docs/development.md)。

0.8.0 新增无需从设备应答的 PWM/有限脉冲串、STEP/DIR、编码器 A/B/Z、I²S、
Manchester/差分 Manchester、NEC/RC5 红外、WS2812 和 Modbus RTU 报文发送。
均可通过 JSON 下载流程后独立运行，接线、载荷布局、边界和示例见 [数字输出说明](docs/outputs.md)。
wave 协议由 PIO1 + DMA 执行，Modbus 复用 PIO UART 并自动生成 CRC；不需要外接目标完成发送。

0.9.0 新增 I²C 完整写帧（忽略 ACK）、1-Wire 写时隙（忽略 Presence）、经典 CAN
标准/扩展数据帧（忽略 ACK）、LIN header/完整帧、DMX512、DShot150/300/600。
I²C/1-Wire 为实际开漏，响应时隙释放线路；仅接示波器可选择内部弱上拉并降低速率。
CAN/LIN/DMX 输出 3.3 V TXD 逻辑，实际总线需对应收发器。
这些模式是发送信号生成，完成计数不代表从设备已接收，也不实现应答、仲裁或错误恢复。

0.10.0 增加 SENT、PS/2 设备侧发送、Microwire/93Cxx 命令、SMBus PEC 写事务、
SBUS、CRSF、HDLC 风格同步帧，以及基础 JTAG/SWD 波形。
支持通道自动打包、校验自动生成、任意 JTAG 移位位数和 SWD 三态返回时隙；不采样调试返回。
固定引脚、JSON 参数、载荷布局和局限见 [协议发送扩展](docs/outputs-extra.md)。

```sh
~/Zephyr/.venv/bin/python tools/program.py run examples/pwm-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/encoder-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/modbus-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/i2c-write-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/can-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/sent-loop.json
~/Zephyr/.venv/bin/python tools/program.py run examples/sbus-loop.json
```

协议流程可由上位机编辑 JSON 后下载，MCU 独立执行发送、延时、载荷替换、字段加减和循环/跳转。
下载后主机程序直接退出，无需重刷固件。程序最多 64 条指令，保存在 RAM，复位后清除。
使用示例与完整语义见 [MCU 协议流程程序](docs/program.md)：

```sh
~/Zephyr/.venv/bin/python tools/program.py run examples/uart-counter-loop.json
~/Zephyr/.venv/bin/python tools/program.py status
~/Zephyr/.venv/bin/python tools/program.py stop
```

UART TX 使用 PIO1 + DMA，经 GP0 输出，支持单发、循环、停止与释放引脚。终端中可执行：

```text
signals uart config 115200 8 N 1
signals uart data 0055aaff
signals uart send
signals uart loop 100
signals uart status
signals uart stop
signals uart release
```

循环参数为事务完成后的等待毫秒数；`stop` 等当前事务完整结束，`release` 将 GP0～GP3 释放为高阻并清除载荷。
默认 USB 控制口断开后停止循环；发送前执行 `signals standalone on` 后可关闭 PC 程序，板端继续输出。
独立开关只允许在停止时修改，复位后恢复默认关闭，输出配置也不保存。
升级上传期间拒绝启动发送；运行发送时拒绝镜像写入和 SMP 复位。
详细限制和验证方式见 [UART 命令说明](docs/uart.md)。

SPI 使用 GP1 CS、GP2 SCK、GP3 MOSI、GP0 MISO；I²C 使用 GP0 SDA、GP1 SCL，
需要外部上拉到 3.3 V 和从设备 ACK。用 `signals mode spi` 等命令先停止旧任务、释放引脚并切换。
例如设置两字节小端自增字段：

```text
signals mode spi
signals spi config 100000 0
signals spi data 0000aa55
signals counter set 0 2 le 1
signals spi loop 100
```

步长可为负数实现自减；字段支持 1～4 字节、大小端和回绕，成功发完一帧后更新，其他字节保持不变。
详见 [多协议与数据计数说明](docs/protocols.md)。

一次配置后退出 PC 程序的示例（当前示波器 I²C 地址诊断）：

```sh
~/Zephyr/.venv/bin/python tools/run_output.py i2c-scope --address 50 \
    --scope-hz 5000 --gap-ms 10 --internal-pullups --standalone
```

程序成功后关闭 USB 控制口并退出，板子在持续供电时自行重复输出。重新打开 USB 终端，
执行 `signals i2c stop` 停止，或 `signals mode none` 停止并释放引脚。
UART/SPI 也支持同一个 `--standalone` 参数；不加参数时工具保持控制口，Ctrl-C 停止并释放。
UART 115200 8N1 的 `00 55 AA FF` 已由用户示波器解码确认；其他 UART 格式、SPI 外部解码、
I²C 从设备事务和 UART1 外部日志接收仍需分别验收。

0.6.0 将 I²C 地址诊断迁移到 PIO1 + DMA：GP0 SDA、GP1 SCL、GP2 触发标记，
一次事务的边沿、时钟等待和 ACK 采样由 PIO 执行，CPU 等待结果，不逐位翻转。
JSON 流程和命令保持原用法，状态后端为 `pio-address-scope`。
0.7.0 进一步迁移 UART TX 和 SPI 至 PIO1 + DMA，完整载荷、自增减和 JSON 流程接口不变。
SPI 使用 TX/RX 两路 DMA、四种模式和整帧 CS；UART 保留 7/8 位、N/E/O、1/2 停止位。
发送完成由 PIO 在线路结束后报告，DMA 搬完本身不算成功。状态后端为 `pio-uart`、`pio-spi`。
普通 I²C 数据事务继续使用 I2C0；通用 PIO 程序下载尚未实现。
SPI 自增流程示例为 [spi-counter-loop.json](examples/spi-counter-loop.json)。
