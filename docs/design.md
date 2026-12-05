# 数字协议发生器设计基线

## 范围与当前状态

目标硬件为官方 Raspberry Pi Pico 2 W，目标软件为 Zephyr v4.5.0，使用 Cortex-M33 单核。
设备通过固定 GPIO 接口模拟 3.3 V 数字协议和脉冲时序，通过 USB 接收控制，支持有线固件升级和 Wi-Fi OTA。
本项目不包含 DAC、模拟电压波形输出或外部工业总线收发器。

本文件记录已确认的接口方案和待实现的行为。
当前固件已实现 USB CDC Shell、UART1 日志、LED 心跳、MCUboot 双槽签名启动、
USB 在线升级和 Wi-Fi SMP/UDP OTA，并通过目标板构建。
0.3.0 进一步实现 GP0 UART TX 的配置、载荷、单发、循环、停止、释放引脚和升级互斥。
0.4.0 加入 SPI 主机、I²C 主机写入、显式互斥模式切换，以及载荷字段的自增/自减。
现有工作区为 `~/Zephyr`，Zephyr checkout 为干净的 v4.5.0，west 位于工作区的 `.venv/bin`。
SDK 为已有的 Zephyr SDK 1.0.0；构建输出、编译缓存和 Python 缓存放在本项目目录。
MCUboot 和应用已通过 BOOTSEL/UF2 安装，USB 枚举、info/status、在线升级及确认已通过实板验证。
更详细的升级、网络和回退验收记录见 development.md。UART1 外部日志接收和协议时序仍未验证。

## 硬件与软件基线

- 官方 Pico 2 W：RP2350A、520 KB SRAM、4 MB Flash、板载 Micro-USB。
- Zephyr 固定为 v4.5.0；固件集成时锁定模块版本，避免以 latest 文档代替该版本行为。
- 普通应用板名：`rpi_pico2/rp2350a/m33_0/w`。
- 使用 sysbuild 同时构建应用和 MCUboot；MCUboot 的 console/pinmux 由项目 overlay 配置。
- 无线使用前需获取 Infineon 固件：`west blobs fetch hal_infineon`。
- MCUboot 和应用使用同一份 Flash 分区定义；不能只修改其中一方。

## 接口分工

| 接口 | 固定用途 | 说明 |
| --- | --- | --- |
| Micro-USB，单 CDC ACM | 控制、状态查询、有线固件上传 | 上位机独占打开；控制命令和升级传输使用明确的协议分流 |
| UART1 GP8 TX、GP9 RX | 日志，预留维护输入 | 当前无交互 Shell；USB 转 UART 模块使用 3.3 V 逻辑，TX/RX 交叉连接并共地 |
| Wi-Fi | OTA | 初期连接已有接入点；网络参数不写入受版本管理的源码或文档 |
| GP0～GP3 | 协议口 | UART、SPI 主机、I²C 主机共用；一次一种模式 |
| SWD、BOOTSEL | 开发调试、初次烧录和现场恢复 | 保留物理接入能力 |

原生 UART 日志不依赖 USB 枚举或 DTR；PC 不打开 USB 控制口时，固件也能完成初始化。
UART 日志使用有限缓冲和延后输出，不因日志接收端阻塞协议任务。
GP0/GP1 不再承担 Zephyr 默认控制台，避免日志进入被测协议。

## 固定协议口

| 模式 | GP0 | GP1 | GP2 | GP3 |
| --- | --- | --- | --- | --- |
| UART | TX | RX，可选 | 预留 | 预留 |
| SPI 主机 | MISO，可选 | CS | SCK | MOSI |
| I²C 主机 | SDA | SCL | 预留 | 预留 |
| PIO 时序 | CH0 | CH1 | CH2 | CH3 |
| STEP/DIR | STEP | DIR | 可选使能 | 预留 |
| 编码器模拟 | A | B | 可选 Z | 预留 |

硬件复用支持 GP0/GP1 上的 UART0、I²C0，以及 GP0～GP3 上的 SPI0。
这些是本项目拟配置的映射，并非上游所有外设的默认引脚。
PIO 模式中的信号含义由任务定义。
I²C SDA/SCL 采用开漏释放方式，并确认总线有上拉到 3.3 V；不将其配置为推挽高电平。

当前已实现 UART、SPI 主机及 I²C 主机写入，命令和状态语义见 [UART 命令说明](uart.md)
和 [多协议说明](protocols.md)。0.6.0 的 I²C 地址诊断已迁移为 PIO1 + DMA；
0.7.0 进一步将 UART TX、SPI 迁移到 PIO1 + DMA，普通 I²C 数据事务继续使用 I2C0，
通用 PIO 时序任务后续按需要增加。
SPI/I²C 从机模拟需要处理对端请求和应答，不属于首个发送版本。

模式切换必须串行执行：停止当前任务，等待硬件停止，将旧引脚释放，再配置下一种外设及其空闲状态。
上电默认不主动发送，未使用引脚保持高阻。
运行中的 stop 使用当前模式配置的空闲电平；停止后切换模式才释放旧引脚。
高阻不能保证外部电路处于高或低，需要确定空闲电平的输入由接线侧提供适当偏置。

## USB 控制与升级复用

当前接口的完整命令索引、报文格式和客户端恢复规则见 [设备控制与通信协议](communication.md)。

单 CDC 使用 Zephyr Shell 承载文本控制命令，通过 `CONFIG_MCUMGR_TRANSPORT_SHELL` 接收带串行封装的 SMP 升级数据。
Shell 负责输入分流，不另注册一个直接竞争同一 CDC 接收回调的解析器。
使用原始二进制 SMP transport 时不能混入文本 Shell 或日志，因此本方案不在共享 CDC 上采用 raw UART SMP。
设备日志写到 UART1，USB 仅返回命令结果和管理协议响应。

当前控制命令覆盖能力查询、版本、状态、模式切换、UART/SPI/I²C 配置、帧数据、
单发、循环发送、停止、释放与指定载荷字段计数。
Shell 使用 `key=value` 返回状态，异步发送命令返回 accepted，必须再查询完成计数；
后续稳定机器协议需要独立版本约定，当前终端提示符只供 Shell 工具交互。
第一版由同一个上位机程序管理 CDC，升级期间独占该通道，不让两个 PC 进程同时操作同一串口。

UART1 作为日志和维护口；首版不要同时实例化两个相互争用接收输入的串行 Shell backend。
若将来需要 UART1 上的交互 Shell 或 MCUboot serial recovery，应单独验证接收所有权、进入方式和日志共存行为。

## 输出执行

控制请求先完成参数检查，再交给协议任务执行。
UART TX、SPI 和 I²C 地址诊断由 PIO1 执行并通过 DMA 供数；普通 I²C 数据事务使用硬件 I2C0。
USB 和网络请求不能直接承担逐位翻转 GPIO 的工作。
对帧间隔有严格要求的模式也需要硬件定时；普通周期性报文可由线程调度。
具体速率上限、最短脉宽和多通道偏差由实板测量后公布。

若使用 Wi-Fi，板级配置已使用 PIO0 连接无线芯片。
发生器优先分配其他 PIO 模块，并在实现时统一记录状态机、指令空间、DMA 和引脚占用，避免直接占用无线驱动资源。

当前地址诊断占用 PIO1 的一个动态分配状态机、4 条共享指令空间和一个 Zephyr DMA 通道。
CPU 预编排完整事务的 56 个指令/延时字，DMA 供入 PIO 的 EXEC 引擎；
PIO 改变 SDA/SCL 输出方向、产生 GP2 标记、等待 SCL 高并采样地址和 ACK。
CPU 只等待最终结果，整次事务超过 20 ms 则停止 DMA 和 PIO、释放两线。
stop 保留资源和空闲配置；重新配置、release 或切换模式归还资源。
高层程序 WAIT/JUMP 和多次发送间隔仍由 MCU 调度。

0.8.0 的无应答数字输出复用 PIO1 的 EXEC/延时引擎，以 64 MHz 目标时钟从 DMA 执行完整事务，
覆盖 PWM/脉冲串、STEP/DIR、编码器、I²S、Manchester/差分 Manchester、NEC/RC5 和 WS2812。
一次事务预编排为最多 20000 个指令字，使用 80 KiB 静态缓冲，限制约 1 秒内完成，
通过板端循环重复有限事务，组间不保证无缝。Modbus RTU 复用 PIO UART，按每次载荷重算 CRC，
发送前后加入静默时间；无响应处理。参数、接线与实际限制见 [数字输出说明](outputs.md)。

0.9.0 在同一 EXEC/DMA 引擎上增加 I²C-write、1-Wire、经典 CAN、LIN、DMX 和 DShot。
开漏模式使用 SET PINDIRS 注入指令，GP0/GP1 锁存保持零，释放时为输入，GP3 标记仍为推挽。
配置、完成/异常清理和停止均将开漏线释放；开始前线路为低则拒绝发送。
ACK/Presence 时隙保留但不采样，I²C 不等待时钟拉伸；CAN 只编排 TXD，不做仲裁或错误处理。
各模式保持真实帧字段和校验，发送完成只表示该事务输出结束，不表示外部设备交付成功。

0.10.0 在同一后端增加 SENT、PS/2、Microwire、SMBus PEC、SBUS、CRSF、HDLC、JTAG/SWD，
仍只保留一个波形事务缓冲。SWD 另有双向输入掩码：配置/停止时释放 SWDIO，
主机发送时推挽驱动，换向/ACK/读回时段三态；不采样返回，不执行调试握手或重试。
PS/2 仅设备侧主动发送，不接受主机命令；Microwire/JTAG 只输出，不读 DO/TDO。

UART TX 使用一个 PIO1 状态机、6 条指令和 TX DMA，每个字节预编码 START/数据/奇偶校验/STOP，
最后完整停止位后报告完成。SPI 使用一个状态机、8 条指令和 TX/RX 两路 DMA，
CS、SCK、MOSI 和 MISO 采样统一由 PIO 执行，整帧 CS 结束后报告完成。
上层一次一个协议，模式切换归还旧资源；Wi-Fi 仍使用 PIO0。

输出状态至少包括 idle、configured、running 和 updating。
启动要求配置和数据完整；升级进行时拒绝新的发送启动请求和模式切换。
默认各协议在 USB DTR 撤销后等待当前事务结束，停止循环并保持当前协议的空闲状态。
0.4.4 增加显式 `signals standalone on/off`：停止时启用后，循环不依赖控制会话保持连接。
板端负责重复、间隔和载荷计数；主机可退出，重连后可停止。上电仍默认空闲，配置不持久化。
停止不释放引脚；显式 release/mode none 回到 idle 并将 GP0～GP3 释放为高阻。

0.5.0 增加下载式协议流程：主机通过 USB 写入最多 64 条 SEND/WAIT/STEP/JUMP/DATA 指令，
板端检查后由现有发送线程执行。程序启动自动启用独立运行；主机退出不停止。
程序计数器、有限跳转计数和载荷都由 MCU 维护。每个程序使用一个已配置协议，
错误、停止和升级互斥复用原发生器规则。具体语义和使用方式见 [流程程序](program.md)。

## 固件升级

升级由 MCUboot 管理启动镜像，应用通过 MCUmgr 管理上传和镜像状态。
有线通道使用上述 USB Shell/SMP，OTA 可使用 Zephyr 的 SMP over UDP。
两种传输复用镜像管理逻辑；使用 IMG mutex 串行化镜像操作，上位机应一次只启动一个上传任务，
目前没有按来源绑定整段上传会话的排他锁。
当前 OTA 使用 UDP 1337，无 DTLS 或管理端身份认证，应在可信局域网使用。
MCUboot 使用 ECDSA P-256 校验启动镜像签名；签名校验不限制网络管理命令的调用者。
可用 `signals ota off` 关闭 UDP 入口，`on` 重新打开；此开关只影响当前运行，重启默认开启。

升级流程：

1. 用户先执行 `signals uart stop`，等待当前帧完整发送、硬件确认空闲；不静默截断发送。
2. 若仍在 running，USB/无线镜像写操作均返回 busy。接受上传后进入 updating，
   分块间也禁止配置、载荷修改和新发送；完整上传、失败或 30 s 无活动后释放入口。
3. 将签名固件上传到备用镜像槽，检查上传结果。
4. 标记待升级镜像并请求重启。
5. 使用 MCUboot swap using offset 模式进行试启动。应用不自行确认，主机重连后核对新镜像哈希及版本，
   再发确认命令并回读；这只覆盖管理通道可用，不代替未来协议外设的业务自检。
6. 使用 `--test-only` 保持新镜像未确认，下一次复位触发回退；实际验收情况单独记录。

Flash 擦写路径关闭中断，不能承诺擦写时仍能持续补充协议数据。
因此首版明确要求停止输出后才允许写升级镜像。
回退还需要使失败的新应用能够再次复位；若要覆盖启动挂死，应配置并验证看门狗。
首次烧录和恢复保留 BOOTSEL/UF2 或 SWD 路径；应用层 MCUmgr 无法在应用完全不能运行时自行提供恢复服务。

签名私钥、网络口令保存在本地受忽略的输入或外部发布环境，不放入源码、升级包、日志或设计文档。

### Flash 容量检查

Zephyr v4.5.0 的 `partitions_4M_sysbuild.dtsi` 默认布局：

| 分区 | 相对 Flash 偏移 | 大小 |
| --- | --- | --- |
| MCUboot | `0x000000` | `0x010000`，64 KiB |
| 主镜像槽 | `0x010000` | `0x0D0000`，832 KiB |
| 备用镜像槽 | `0x0E0000` | `0x0D0000`，832 KiB |
| storage | `0x1B0000` | `0x250000`，2368 KiB |

项目已采用此布局；应用和 MCUboot 都包含 `firmware/partitions.dtsi`。
当前应用约 526 KiB、MCUboot 约 31 KiB，均能放入对应分区；镜像槽还保留交换算法和 trailer 所需空间。
未来扩大镜像后需要重新检查容量，并通过初次安装方式同步更新引导程序和分区。
4 MB Flash 不等于应用拥有两个各 2 MB 的可用镜像槽。

## 实施与验收顺序

| 阶段 | 实现内容 | 完成证据 |
| --- | --- | --- |
| 1 | 固定 Zephyr 工作区和模块；USB CDC 控制入口；UART1 日志 | 构建成功，USB 枚举，USB 请求和 UART 日志可并行工作 |
| 2 | 固定 GP0～GP3；UART 组帧、单发、循环和停止 | 逻辑分析仪核对数据、速率和停止后空闲状态；被测设备识别 |
| 3 | MCUboot、签名、双槽和 USB 有线升级 | 新版本启动；上传中断、未确认回退和断电恢复分别验证 |
| 4 | Wi-Fi 与 OTA | 无线升级后重启、版本回读；与有线使用相同签名镜像 |
| 5 | SPI、I²C、PIO 脉冲等协议模式 | 各协议独立时序测量，模式切换无旧任务残留 |

构建、静态检查、USB 实板通信、逻辑分析仪时序、被测设备交互、升级和恢复属于不同证据层，分别记录。

## 已核对的上游资料

- [Pico 官方硬件说明](https://www.raspberrypi.com/documentation/microcontrollers/pico-series.html)。
- [Zephyr v4.5.0 Pico 2 W 板级定义](https://github.com/zephyrproject-rtos/zephyr/blob/v4.5.0/boards/raspberrypi/rpi_pico2/rpi_pico2_rp2350a_m33_0_w.dts)。
- [Zephyr v4.5.0 USB 和控制台定义](https://github.com/zephyrproject-rtos/zephyr/blob/v4.5.0/boards/raspberrypi/rpi_pico2/rpi_pico2_cpu0_common.dtsi)。
- [Zephyr v4.5.0 通用引脚复用](https://github.com/zephyrproject-rtos/zephyr/blob/v4.5.0/include/zephyr/dt-bindings/pinctrl/rpi-pico-pinctrl-common.h)。
- [Zephyr v4.5.0 MCUboot 变体](https://github.com/zephyrproject-rtos/zephyr/blob/v4.5.0/boards/raspberrypi/rpi_pico2/rpi_pico2_rp2350a_m33_0_w_mcuboot.dts)。
- [Zephyr v4.5.0 默认双槽布局](https://github.com/zephyrproject-rtos/zephyr/blob/v4.5.0/dts/vendor/raspberrypi/partitions_4M_sysbuild.dtsi)。
- [Zephyr v4.5.0 Shell/SMP 配置](https://github.com/zephyrproject-rtos/zephyr/blob/v4.5.0/subsys/mgmt/mcumgr/transport/Kconfig.shell)。
- [Zephyr v4.5.0 UDP/SMP 配置](https://github.com/zephyrproject-rtos/zephyr/blob/v4.5.0/subsys/mgmt/mcumgr/transport/Kconfig.udp)。
- [Zephyr v4.5.0 Flash 擦写实现](https://github.com/zephyrproject-rtos/zephyr/blob/v4.5.0/drivers/flash/flash_rpi_pico.c)。
- [MCUboot 与 Zephyr 集成说明](https://github.com/mcu-tools/mcuboot/blob/main/docs/readme-zephyr.md)，此链接为滚动文档，实施时以 Zephyr v4.5.0 west manifest 锁定的 MCUboot 版本为准。
