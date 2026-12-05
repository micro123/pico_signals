# 构建、安装与在线升级

## 开发环境

复用现有 `~/Zephyr` 工作区：Zephyr tag `v4.5.0`、west `1.5.0`、SDK `1.0.0`。
Pico HAL、Infineon HAL 和 MCUboot checkout 与该版本 manifest 一致。
构建脚本不更新工作区、不修改用户 shell 配置；构建结果和缓存写入本项目的 `build/`、`.cache/`。
工作区可以用 `ZEPHYR_WORKSPACE` 覆盖；SDK 由现有 CMake registry 查找，也可通过
`ZEPHYR_SDK_INSTALL_DIR` 指定。Wi-Fi 所需 Infineon blobs 已在本机就绪；新工作区需要
执行 `west blobs fetch hal_infineon`。

主机工具使用工作区 Python venv，依赖 `pyserial`、`cbor2`、`intelhex` 和 MCUboot 的
`imgtool` 依赖。本机这些依赖已经存在。

## 构建与签名

```sh
./tools/build.sh
~/Zephyr/.venv/bin/python tools/package_factory.py
```

sysbuild 目标为 `rpi_pico2/rp2350a/m33_0/w`，同时生成 MCUboot 和应用：

| 文件 | 用途 |
| --- | --- |
| `build/ota/factory.uf2` | 合并 MCUboot 与签名应用，供首次 BOOTSEL 安装 |
| `build/ota/firmware/zephyr/zephyr.signed.bin` | USB 和 Wi-Fi 使用的签名在线升级包 |
| `build/ota/firmware/zephyr/zephyr.elf` | 应用调试符号 |
| `build/ota/firmware/zephyr/.config`、`zephyr.dts` | 应用最终配置 |
| `build/ota/mcuboot/zephyr/` | 引导程序及最终配置 |

首次构建生成 `local/signing.pem`，权限为 0600；后续沿用同一密钥。
**请备份私钥。** 已安装引导程序只接受对应公钥的签名镜像，更换私钥需要重新安装引导程序。
工厂包不包含 NVS 中的 Wi-Fi 口令。`local/`、构建输出和缓存均受 `.gitignore` 忽略。

当前采用 ECDSA P-256、swap using offset、双槽布局。两个镜像槽各 832 KiB，
应用实际可用区域还扣除交换和 trailer 开销；引导程序分区 64 KiB。

## 接线与首次安装

1. 按住 BOOTSEL，用 Micro-USB 数据线连接 Pico 2 W，将 `factory.uf2` 复制到 RP2350 盘。
2. 等待自动重启，按产品名 `Signals development` 识别 CDC 端口；本机曾枚举为
   `/dev/ttyACM1`，端口编号可能变化。当前使用开发 VID/PID `2fe3:0004`。
3. UART1 日志从 GP8 TX 输出，GP9 RX 预留，115200、8N1。外部转换器使用 3.3 V 逻辑并共地。
4. USB 控制口需要 DTR；可用串口终端执行 `signals info` 和 `signals status`。
5. 首次工厂安装后查询镜像；如果 active 镜像未确认，确认运行正常后执行 `tools/update.py confirm`。

USB 和 UART1 独立工作。后台日志只走 UART1；USB 返回 Shell 命令结果和 SMP 响应。
UART1 当前没有交互 Shell 或 MCUboot serial recovery。0.3.0 使用 UART0 经 GP0 发送，
其驱动延后到配置命令时初始化，GP1～GP3 预留，详见 [UART 命令](uart.md)。
USB CDC 的 115200 是虚拟串口设置，不限制 USB 总线速率。
固件启动和 LED 心跳不等待主机打开 USB。

## USB 在线升级

关闭占用同一 CDC 的终端，在项目根目录执行：

```sh
~/Zephyr/.venv/bin/python tools/update.py list
~/Zephyr/.venv/bin/python tools/update.py update build/ota/firmware/zephyr/zephyr.signed.bin
```

默认按产品名自动查找唯一设备；也可以显式指定 `--port /dev/ttyACM1`。
`update` 先要求当前镜像已确认，然后上传到备用槽、比较镜像哈希、标记试启动、复位、
等待重新枚举、比较 active 镜像哈希和版本，最后确认并回读确认状态。
如果指定镜像已经是 active 且已确认，工具直接报告无需更新。
应用不会自行确认镜像。若主机在新镜像启动后退出，可先用 `list` 检查，确定运行正常后执行 `confirm`。

其他操作：

```sh
# 只上传并验证备用槽，不切换运行镜像
~/Zephyr/.venv/bin/python tools/update.py upload build/ota/firmware/zephyr/zephyr.signed.bin
# 试启动后保持未确认；下一次复位应回退
~/Zephyr/.venv/bin/python tools/update.py --test-only update <另一版本的签名bin>
~/Zephyr/.venv/bin/python tools/update.py reset
~/Zephyr/.venv/bin/python tools/update.py list
```

升级工具查询设备 MCUmgr 缓冲容量，USB 默认最高 2048 字节数据分块；
0.2.2 及更早的基础固件不支持参数查询，使用其已知的 1024 字节缓冲容量，数据分块 896 字节。
Wi-Fi 最高 1024 字节数据分块，使 SMP 数据报能放入 1280 字节 UDP 接收缓冲，避免普通局域网 MTU 分片。
`--chunk-size N` 可降低分块以测量或排查，工具会打印上传耗时、有效吞吐、请求数、重试数，
并单独打印重启重连耗时。上传阶段不包含 MCUboot 镜像交换和重连时间。

CDC 配置中的 `hw-flow-control` 用于虚拟 UART 的阻塞背压，防止 SMP 逐字节输出时丢弃数据，
不需要外接 RTS/CTS。SMP Shell 分片、Shell RX ring 和 CDC RX FIFO 同时扩容；
主机串口解码支持一行响应被多个 USB 包和多次 read 分割。

## Wi-Fi 配置和 OTA

在本地创建 `local/wifi.json`，格式为 `{"ssid":"<SSID>","password":"<口令>"}`，权限设为 0600。
不要将口令放进 shell 命令行、源码或文档。然后执行：

```sh
~/Zephyr/.venv/bin/python tools/wifi_setup.py
```

工具通过 USB 写入 Zephyr Wi-Fi credentials/NVS 并连接现有接入点，不在标准输出打印口令。
设备地址保存到 `local/device.json`，也可通过 `signals status` 查询。
凭据保存在独立 storage 分区，应用启动时自动读取、连接并请求 DHCP。

```sh
~/Zephyr/.venv/bin/python tools/update.py --host <设备IPv4地址> list
~/Zephyr/.venv/bin/python tools/update.py --host <设备IPv4地址> update build/ota/firmware/zephyr/zephyr.signed.bin
```

无线与 USB 使用同一签名文件和镜像管理逻辑。UDP 端口固定 1337，当前没有 DTLS 或管理端身份认证，
只在可信局域网开放。签名校验保护可启动的固件，不限制谁能查询、上传或复位。
`signals ota off/on` 关闭/打开本次运行的 UDP 入口，重启后默认开启。
一次只运行一个升级任务，不要同时通过 USB 和 Wi-Fi 写备用槽。
升级后若 DHCP 地址改变，需要从 USB 查询新地址再继续连接。

## 心跳、恢复与验证边界

`signals status` 返回 `heartbeat_ticks`、`led_error`、`confirmed`、`swap_type`、`ota_enabled`
和 `wifi_ipv4`。板载 LED 经无线芯片 GPIO 控制，每 500 ms 翻转；完整亮灭周期约 1 s。
计数与驱动成功不能代替肉眼或仪器检查亮灭周期。

`signals reboot` 经过 MCUboot 复位；`signals bootsel` 可在应用能运行时软件进入 ROM BOOTSEL。
应用无法启动时，仍使用实体 BOOTSEL 或 SWD 恢复。未确认回退需要再次复位触发；
当前没有配置看门狗，不保证新固件挂死后自动复位。
尚未验证断电恢复、错误签名拒绝和 UART1 外部接收；UART 115200 8N1 的示例数据已由用户示波器解码确认，
其他 UART 格式、SPI 外部解码及 I²C 从设备事务尚待验收。

主机协议回归检查：

```sh
~/Zephyr/.venv/bin/python -m unittest discover -s tools -p test_update.py -v
```

构建会出现上游 vreg/powman 地址重复的设备树警告，未修改上游文件。
实板升级与性能记录见下方记录；构建、协议单元检查、USB/无线实板升级和外部时序测量分别记录。

## 2026-12-03 实板记录

- 初次安装 MCUboot 后，通过 USB 完成 0.2.1 → 0.2.2 升级、版本与哈希回读及确认。
  首次脚本在重连时清空串口输入遇到 EIO；现已移除该操作，后续完整升级自动重连成功。
- 0.2.2 → 0.2.3：USB 自动完成上传、备用槽哈希检查、试启动、版本/哈希回读和确认。
- 0.2.3 → 0.2.2：使用 `--test-only` 试启动且保持未确认；再次复位后实测回到已确认的
  0.2.3，active 哈希与本地签名镜像一致。
- 0.2.3 → 0.2.4：Wi-Fi OTA 自动完成上传、备用槽哈希检查、试启动、无线重连、
  版本/哈希回读和确认。NVS 凭据保留，新固件自动连接原接入点并通过 DHCP 获取地址。
  无线镜像交换、启动和联网重连合计 26.09 s，与 USB 的重新枚举耗时分开看待。
- 最终 USB 和无线回读都确认 0.2.4 active 且 confirmed，哈希匹配本地签名包；
  两次 USB 状态查询心跳计数递增，`led_error=0`、控制和日志设备 ready。
  重复指定同一镜像时工具直接返回无需更新。状态记录在 `build/final-status.txt`、`build/wifi-final.json`。

| 测试 | 有效数据分块 | 签名文件大小 | 上传耗时 | 有效吞吐 | 请求 / 重试 |
| --- | --- | --- | --- | --- | --- |
| USB 原方案，上传 0.2.1 备用槽 | 384 B | 524,335 B | 37.08 s | 13.8 KiB/s | 1366 / 0 |
| USB 旧固件接收 0.2.3 | 896 B | 524,442 B | 18.52 s | 27.7 KiB/s | 586 / 0 |
| USB 扩容后接收 0.2.2 | 2048 B | 524,334 B | 10.79 s | 47.5 KiB/s | 257 / 0 |
| Wi-Fi OTA 接收 0.2.4 | 1024 B | 524,444 B | 11.78 s | 43.5 KiB/s | 513 / 0 |

USB 完整试启动的镜像交换与重新枚举另用约 17.4 s，不计入上传速度。
扩容前后为同一块 Pico 2 W、同一主机和接线、约相同大小的有效签名镜像，
上传约快 3.4 倍；这是本次实测，不代表 USB 总线带宽上限。
计时原始记录保存在本地 `build/usb-baseline.txt`、`build/usb-upgrade-0.2.3.txt`、
`build/usb-fast-test-0.2.2.txt`。

0.2.4 构建记录：应用 Flash 524,292 B、RAM 155,856 B；签名升级包 524,444 B，
合并工厂 UF2 1,112,064 B。UF2 文件大小不等于 Flash 占用。
主机协议回归检查共 11 项通过，覆盖 CRC、分片和 USB 包边界、响应关联、SMP 错误、
缓冲协商、UDP 数据报大小与镜像头校验。未执行断电破坏测试。

## 0.3.0 UART 实现与验证

已通过 USB 安装并确认 0.3.0，增加 GP0 UART TX 配置、单发、循环、完整帧停止和高阻释放。
命令边界、硬件 FIFO 排空计数、USB 断开停止、USB/无线镜像写互斥、部分上传超时和
完整上传释放均已实板检查。详见 [UART 命令与验收记录](uart.md)。
此阶段初次验证未接外部接收器；之后用户通过示波器确认 UART 115200 8N1 的 `00 55 AA FF` 解码正确。
其他参数与精密时序不由该次观察覆盖。

## 0.4.0 多协议与动态载荷

已通过 USB 安装并确认 0.4.0，增加固定 GP0～GP3 的 SPI 主机和 I²C 主机写入、
互斥模式切换及 1～4 字节字段自增/自减。实板命令/驱动检查记录见
[多协议与动态载荷](protocols.md)，I²C 仅配置未发事务，SPI 解码留待外部示波器验收。

## 0.4.1 I²C 无从设备探测

已在线安装确认 0.4.1。用户仅连接示波器时，通过显式开启内部弱上拉，
执行 100 kHz、0x50 地址无应答尝试，验证错误停止和计数不推进；
详细证据边界及重复探测方法见 [I²C 地址探测](protocols.md)。
真实从设备 ACK、完整载荷与电气时序尚未验收。

## 0.4.2 低速 I²C 地址捕获

针对内部弱上拉条件下波形难捕获，增加独立的开漏 GPIO 地址诊断后端和 GP2 触发标记。
已在线安装确认 0.4.2，并实板检查持续 NACK、错误/数据统计隔离、停止与硬件模式恢复。
详见 [捕获改进与验证边界](protocols.md)。该诊断不使用 PIO，不替代带外部上拉和真实从设备的硬件 I²C 验收。

0.4.3 保留上述诊断，并修复 LED 心跳因单次无线 GPIO 写入错误退出的问题，改为告警后重试。

## 0.4.4 MCU 独立循环

增加 `signals standalone on/off`，明确控制 USB 会话断开是否停止。
发送、间隔和载荷计数一直由 MCU 负责；启用后控制程序可以退出。
工具 `run_output.py --standalone` 配置成功即关闭控制口，不留下保持进程。
该开关与协议配置不持久化，断电重启仍为空闲；它不提供用户程序或 PIO 指令下载。

USB 在线安装并确认 0.4.4，541,311 B 签名包上传 11.44 s、46.2 KiB/s、265 次请求、
0 重试，重启重连 17.89 s。应用 Flash 541,160 B、RAM 161,120 B。
`tools/check_standalone.py` 实板通过 UART、SPI 和 I²C 地址诊断的关闭控制口后继续计数、
重连停止、运行时策略修改拒绝、镜像擦除/复位互斥，以及长间隔停止唤醒；
同时验证默认关闭独立模式时仍断开停止。原有 12 项主机检查通过。
记录为本地 `build/standalone-check-0.4.4.txt`、`build/usb-upgrade-0.4.4.txt`。
这些检查不替代外部示波器的字节、频率和电气时序验收。

## 0.5.0 可下载的 MCU 协议流程

增加 64 条指令的板端程序表，支持 SEND、WAIT、STEP、JUMP 和等长 DATA。
上位机 JSON 工具下载、逐条回读检查并启动后退出，由 MCU 独立维护程序位置、
有限跳转计数和载荷，不需要 PC 保持 USB 控制会话。
协议切换清除旧程序，程序和配置仍仅保存在 RAM，复位后不自动输出。
接口、限制和示例见 [MCU 协议流程程序](program.md)。

USB 在线安装并确认 0.5.0，签名包 544,208 B，上传 11.83 s、44.9 KiB/s、266 次请求、
0 重试，重启重连 17.94 s。应用 Flash 544,056 B、RAM 178,800 B，工厂 UF2 为 1,151,488 B。

实板 `check_program.py` 检查有限循环准确发送 10 帧、重跑重置循环、显式字段加减、
DATA 切换但 SEND 不自动加减、PC 关闭控制口后继续、重新连接停止、
长 WAIT 和无发送死循环可停止、64 条边界、非法跳转/载荷/7 位数据拒绝、
SPI 流程及 I²C 地址 NACK 诊断，以及运行中禁止修改程序和管理擦除/复位。
完整上位机工具还实测 64 条指令、256 B 载荷的下载、逐条回读和自然结束。
原有 check_standalone、check_protocols、check_uart、check_i2c_scope 实板回归通过。

主机共 15 项检查通过，新增直接编译实际 C 程序内核，检查有限/无限/嵌套/向前跳转、
重置、指令上限和非法指令，以及 JSON 输入边界。嵌套跳转证据来自该原生逻辑检查，
实板程序和计数回读不替代引脚波形、实际频率与外部设备接收验收。

本地记录：`build/program-check-0.5.0.txt`、`build/program-max-readback-0.5.0.txt`、
`build/check_*-0.5.0.txt`、`build/usb-upgrade-0.5.0.txt`。
最终用 `examples/i2c-address-loop.json` 启动独立地址诊断，过程保存在
`build/i2c-program-output-0.5.0.txt`。没有保留主机输出保持进程。

## 0.6.0 I²C 地址诊断迁移至 PIO

地址诊断后端从逐位 GPIO 调用改为 PIO1 + Zephyr DMA。保留 GP0 SDA、GP1 SCL、GP2 标记、
scope 命令和 JSON 流程接口。一次完整事务编排为 56 个指令/延时字，DMA 送入 4 条指令的
PIO EXEC 引擎；PIO 负责开漏方向切换、1 ms 标记提前量、位时钟、实际 SCL 高电平等待、
地址位与 ACK 采样和 STOP。CPU 等待结果，不在边沿间供数。
PIO0 仍由 Wi-Fi 使用，UART、SPI 和普通硬件 I²C 数据事务继续使用原外设。
程序 WAIT/JUMP 与多次 SEND 间隔仍由 MCU 调度。

状态后端为 `pio-address-scope`，并报告 `scope_pio=1`、`scope_sm`、`scope_dma`。
stop 保留资源和空闲引脚；重新 config、release 或模式切换归还状态机、指令空间和 DMA 通道。
整次地址事务有 20 ms 超时，超时/失败后停止 DMA，等待异步 abort，清除 PIO 等待并释放两线。
诊断继续区分真实 ACK/NACK 与其他总线错误，不增加完整数据成功数或推进载荷计数。

最终构建退出码 0，MCUboot imgtool 用本地签名密钥验证通过，镜像版本为 0.6.0，
镜像哈希 `57fc3778ede86d82cc1cb5a77b88610137c9e08d0918c182e0a715c547b65780`。
USB 在线安装、启动后版本/哈希回读及确认通过：547,664 B 签名包上传 12.23 s、43.7 KiB/s、
268 次请求、0 重试，重启重连 18.22 s。Flash 547,512 B、RAM 179,640 B，工厂 UF2 为 1,158,656 B。

实板检查通过：

- 预期 NACK 持续增加，错误计数为零，数据帧/字节数及载荷计数不推进。
- 2/5/20 kHz 参数、运行时修改和升级互斥、停止、DTR 撤销停止。
- 重复切换并重新进入诊断后仍分配相同 SM/DMA，恢复硬件 I²C 后端后可重新尝试事务。
- check_program、check_standalone、check_protocols 回归通过，覆盖可下载流程、脱离 PC 运行、
  UART/SPI 模式切换及载荷加减规则。

18 项主机检查通过：实际命令编排 C 代码在原生总线模型中检查位序、计算时钟周期、
START/STOP、触发提前、真实采样结果解析；实际 PIO/DMA 包装 C 代码在故障注入模型中检查
资源不足、ACK/NACK/错误结果、DMA 配置/启动/回调失败、卡住 WAIT 的超时清理与恢复和资源回收。
这些模型不替代真实 DMA 仲裁、线路卡低故障注入、实际频率、边沿和示波器解码测量。
当前仅接示波器和内部弱上拉，真实从设备 ACK/完整数据和外部上拉电气验收尚未完成。

本地记录为 `build/pio-final-build-0.6.0.txt`、`build/usb-upgrade-0.6.0.txt`、
`build/i2c-pio-check-0.6.0.txt` 和 `build/check_*-0.6.0.txt`。
最终恢复 `examples/i2c-address-loop.json` 的 5 kHz、10 ms WAIT 独立程序，下载工具退出；
过程记录在 `build/i2c-program-output-0.6.0.txt`。

## 0.7.0 UART TX 和 SPI 迁移至 PIO

UART TX 与 SPI 均改为 PIO1 + Zephyr DMA，关闭原 UART0/SPI0 节点，USB 控制、UART1 日志和
Wi-Fi 使用方式不变。UART 仍为 GP0，SPI 仍为 GP0 MISO、GP1 CS、GP2 SCK、GP3 MOSI。
原命令、完整载荷、计数字段和 JSON 流程接口保留，新增 SPI 自增 JSON 示例。

UART 用 6 条 PIO 指令和 TX DMA，每个字节预编码 START、7/8 数据位、N/E/O 校验、1/2 STOP，
每位 8 个 PIO 周期，最后一个完整停止位之后报告 IRQ。字节间有 PULL/循环开销。
SPI 用 8 条指令、TX/RX DMA，支持四种 CPOL/CPHA、8 位 MSB 和整帧 CS，每位 5 个 PIO 周期；
高低半周期分别占 2/3 或 3/2 个周期，不承诺 50% 占空比。CS 释放后报告 IRQ。
只有线路完成 IRQ 与所需 DMA 均完成后才累计成功，FIFO 饥饿/阻塞和 DMA 错误导致停发。
配置和释放时同步等待 DMA abort，再归还通道、PIO 程序空间和状态机。
状态后端为 `pio-uart`、`pio-spi`，报告 `serial_sm`、`tx_dma`、`rx_dma`。

最终构建退出码 0，imgtool 签名验证通过。0.7.0 镜像哈希为
`2d0608e28b72dd6d4f8d823884bd1e49a03080a95c290a9c9234d335a83a3cfd`。
USB 在线安装、版本/哈希回读与确认通过：547,630 B 签名包上传 11.41 s、46.9 KiB/s、
268 次请求、0 重试，重启重连 18.06 s。Flash 547,480 B、RAM 181,464 B，工厂 UF2 为 1,158,656 B。

`tools/check_serial_pio.py` 实板通过重复 UART/SPI 切换后的资源回收、UART 全部帧格式在
1200/1000000 baud 参数端点发送、SPI 四种模式在 10 kHz/8 MHz 参数端点的 256 B TX/RX，
以及两种协议的自增进位、自减借位和其他字节不变。回读确认实际后端与 SM/DMA 分配。
该检查只确认完成状态、接收长度和计数，不证明 MISO 数据正确，也不证明实际频率。
check_uart 还通过最长 1200 baud 256 B 8E2 完整帧停止；check_protocols、check_program、
check_standalone 和 check_i2c_scope 回归通过。

21 项主机检查通过，新增直接使用生产 PIO 指令编排 C 代码的原生指令模型，
验证 UART 所有格式的数据、奇偶校验、位间周期与末尾停止位时长，以及 SPI 四种模式的
位序、采样边沿、完整帧边沿数、计算周期和 CS 建立/保持。它们不代替物理波形测量。
当前无外部串口接收器或 SPI 从设备，旧硬件 UART 的示波器确认不能沿用为新 PIO 后端验收。

记录为本地 `build/serial-pio-check-0.7.0.txt`、`build/check_*-0.7.0.txt`、
`build/pio-final-build-0.7.0.txt` 和 `build/usb-upgrade-0.7.0.txt`。
最终用 `examples/spi-counter-loop.json` 启动 SPI 模式 0、100 kHz、四字节载荷、
前两字节小端自增 1、每次发送后 STEP 和 WAIT 100 的独立程序，下载工具退出。
运行记录为 `build/spi-program-output-0.7.0.txt`；实际起始周期包含指令调度和事务开销。

## 0.8.1 无需从设备应答的数字输出

增加 PWM/有限脉冲串、STEP/DIR、编码器 A/B/Z、I²S、Manchester、差分 Manchester、
NEC、基本 RC5、WS2812 和 Modbus RTU 报文发送。引脚表、参数、载荷格式和十个 JSON 示例
见 [数字输出说明](outputs.md)。它们不等待外部应答；保留原 UART、SPI 与 I²C。

九种 wave 协议使用 PIO1 的 4 条 EXEC/延时指令、一个状态机和一个 DMA 通道，
每次先编排完整事务到 20000 字的静态缓冲。PIO 执行边沿，CPU 不在边沿间供数。
GP3 是事务标记，未使用引脚为高阻；Modbus 复用 PIO UART，以 8E1 发送并自动重算 CRC16，
事务前后保留按波特率计算的静默时间。Wi-Fi 继续使用 PIO0。
PIO 完成 IRQ 和 DMA 完成均到达后才计成功，FIFO 饥饿、DMA 故障和超时导致停止。
停止等当前有限事务完成，配置/释放/切换归还 SM、程序空间与 DMA。

复用原 MCU 流程内核、计数字段和 USB 下载工具，支持 SEND、STEP、WAIT、DATA、JUMP。
配置更换清空旧载荷和流程表；主机及 MCU 在边界检查协议载荷，计数后越界会在下次发送时停止。
频率、占空比、方向属于配置参数，不会随载荷自增自动改变；PWM/STEP 的计数字段是脉冲数量。
流程只保存在 RAM，断电后不保留。I²S 为有限样本突发，无 MCLK，不保证跨 SEND 时钟连续。
0.8.1 将 I²S 的 WS 空闲设为高，首个左声道 MSB 前有明确的 WS 下降沿和一位边界 dummy bit；
差分 Manchester 的空闲和首位前电平与 option 一致，保证初始高电平时首位 0 也有边界跳变。

最终构建退出码 0，imgtool 验签通过，镜像版本为 0.8.1，MCUboot 镜像哈希为
`4e18bca7f34b221128a56d5e8a67715c1b659fe56706bd3291d82caa1883b8dc`。
USB 在线安装、启动后版本/哈希回读和确认通过：554,059 B 签名包上传 11.59 s、46.7 KiB/s、
271 次请求、0 重试，重启重连 18.02 s。Flash 553,908 B、RAM 261,800 B，
工厂 UF2 为 1,171,456 B；两份发布文件保存于本地 `build/releases/0.8.1/`。

29 项主机检查通过。新增直接编译生产 C 编排代码，验证脉冲数量/占空比、DIR/使能建立、
A/B 相序与 Z、I²S 字序和 WS 提前一位、两类 Manchester 编解码、NEC 反码与位序、
RC5 双相包络、WS2812 高低时长/reset、Modbus 已知 CRC 向量及载荷改变后重算，
并检查最大缓冲和 JSON 载荷边界。原有流程、I²C/串行 PIO 模型检查也通过。
这些模型只验证编排结果，不替代实际引脚频率、带负载边沿或外部解码器验收。

本地构建与检查记录为 `build/outputs-final-build-0.8.1.txt`、
`build/usb-upgrade-0.8.1.txt` 和 `build/host-tests-0.8.1.txt`。

原功能的 `check_protocols`、`check_program`、`check_standalone`、`check_i2c_scope`
实板回归通过，记录为 `build/check_*-0.8.1.txt`。
最终镜像启动后的 Wi-Fi SMP/UDP 只读回查通过，版本、哈希和 confirmed 与 USB 一致，
记录为 `build/wifi-readback-0.8.1.txt`；该检查不代表无线长期稳定性测试。

最终镜像的 `tools/check_outputs.py` 实板通过全部十种模式：单发完成、JSON 流程、
关闭 USB 控制口后继续、运行时修改/升级互斥、停止稳定和模式切换后的资源回收。
检查 PWM 脉冲数自增/自减与越界停止、长事务停止、非法参数与布局拒绝、Modbus CRC 自动更新；
参数端点包括 100 kHz PWM/STEP/编码器、4096 周期缓冲、48 kHz I²S 三种字长和最大载荷、
1 Mbit/s Manchester、红外载波范围、85 像素 WS2812，以及 1200 baud 的 256 字节线上 RTU 报文。
记录为 `build/outputs-check-0.8.1.txt`。这些结果证明完成状态和控制行为，
不证明实际引脚频率、边沿质量、示波器解码或外部器件接收。

最终用 `examples/encoder-loop.json` 启动 GP0 A、GP1 B、GP2 Z、GP3 帧标记的独立程序，
A/B 每通道目标 1 kHz，每组 100 周期，每 25 周期一个 Z，组后 WAIT 100 ms。
下载工具已退出，两次独立打开/关闭控制口的回查中 frames_sent 从 480 增至 494，
backend=pio-wave、protocol=encoder、standalone=on、error=0、led_error=0。
同时 Wi-Fi SMP 可回读正确的最终镜像哈希。记录为
`build/encoder-program-output-0.8.1.txt` 和 `build/encoder-independent-0.8.1.txt`。

本轮较早一次连续检查后，Wi-Fi 曾保持关联但 `wifi_ipv4=none`，UDP 回查超时；
重新启动后恢复，最终独立输出运行中的回查通过。原因未定位，尚未完成无线长期稳定性验收；
不将这次短时回查等同于该现象已修复。早期观察保存在 `build/wifi-status-0.8.1.txt`。

## 0.9.0 可忽略应答的协议生成

增加 I²C 完整写帧、标准速率 1-Wire 写时隙、经典 CAN 标准/扩展数据帧、
LIN header/完整帧、DMX512 和单向 DShot150/300/600。全部复用 PIO1 EXEC/DMA 后端、
计数字段、JSON 下载和板端流程。参数、载荷、接线、八份新增示例及协议参考见
[数字输出说明](outputs.md)。原硬件 I²C ACK 处理及 PIO 地址诊断保留。

I²C-write 和 1-Wire 使用实际开漏：输出锁存为零，SET PINDIRS 决定拉低或释放，
GP3 仍为推挽帧标记。配置、停止/异常和释放时将开漏线释放，开始前检查线路为高。
内部弱上拉可选，默认关闭；示波器示例明确开启并使用低速 I²C。
I²C 每字节保留第九时钟且释放 SDA，忽略真实 ACK/NACK 后继续发送全部数据及 STOP；
不支持读回、时钟拉伸或仲裁。1-Wire reset/Presence 时段释放，不采样响应，
仅发原始字节写时隙，不自动拼 ROM 指令或器件 CRC。

CAN 根据原始 BE32 ID 与 0..8 字节载荷生成 DLC、CRC15 与五同位填充，ACK slot 隐性，
不执行仲裁、总线监测、错误帧或重发。LIN 自动补 PID、classic/enhanced checksum，
诊断 ID 60/61 强制 classic；仅 ID 时只生成 header。
DMX 自动生成 BREAK/MAB/8N2，可将未提供通道填零扩展到完整 512 通道；
当前只能指定前 255 个通道的值。DShot 从 BE16 的 0..2047 值自动拼 telemetry 位和四位校验。
CAN/LIN/DMX 为 3.3 V TXD 逻辑，未包含对应总线收发器。
这些协议计数只表示输出事务完成，不能代表从设备应答或总线交付成功。

构建退出码 0，imgtool 验签通过，MCUboot 镜像哈希
`ff539892e30285d2d5352a5e5998fca6ad38fa31a23e8964685827f3ac7c319a`。
USB 在线安装、版本/哈希回读与确认通过：555,799 B 上传 11.58 s、46.9 KiB/s，
272 次请求、0 重试，重启重连 18.38 s。Flash 555,648 B、RAM 261,800 B。
工厂 UF2 1,175,040 B。发布文件和 SHA256SUMS 保存在本地 `build/releases/0.9.0/`。
构建和升级日志为 `build/outputs-build-0.9.0.txt`、`build/usb-upgrade-0.9.0.txt`。

36 项主机检查通过，新增检查生产 C 编排流中的开漏方向及“不主动推高”约束、
I²C 完整地址/载荷/ACK 释放与 START/STOP、1-Wire reset/Presence 释放和 LSB 时隙、
CAN 标准/扩展帧去填充和完整码字独立多项式除法、LIN PID 与两种 checksum、
DMX 512 通道零填充与 8N2、DShot 三档位率/telemetry/校验。
包括最大载荷缓冲、主机/固件拒绝非法输入、JSON 示例和旧逻辑回归。
记录为 `build/host-tests-0.9.0.txt`。这些模型不证明真实电气时序或外部设备兼容性。

`tools/check_outputs.py` 在实际 Pico 2 W 上通过全部 15 种 wave 协议和 Modbus RTU：
单发、循环流程、USB 控制口断开后继续运行、运行时修改/镜像写入互斥、停止和资源复用。
本轮新增边界包括 2 kHz I²C 的 220 B、100 kHz 的 256 B、1-Wire 256 B、
10 kbit/s 标准 CAN 和 1 Mbit/s 扩展 CAN 的 8 B、LIN 1/20 kbaud 及 header-only、
DMX 1/512 通道、DShot 三档位率与 telemetry 位，以及非法地址/ID/布局/速率拒绝。
记录为 `build/outputs-check-0.9.0.txt`。这些检查确认完成状态和流程行为，
实际外部上拉、频率、边沿、应答存在时的线路行为及示波器解码仍需分别验收。

Wi-Fi SMP/UDP 只读回查返回正确的 0.9.0 版本、镜像哈希与 confirmed，
记录为 `build/wifi-readback-0.9.0.txt`，不表示无线长期稳定性已验收。

`check_program`、`check_i2c_scope`、`check_protocols` 实板回归通过，分别记录在
`build/check_program-0.9.0.txt`、`build/check_i2c_scope-0.9.0.txt`、`build/check_protocols-0.9.0.txt`。
最终下载并启动 `examples/i2c-write-loop.json` 后工具退出：GP0 SDA、GP1 SCL、GP3 标记，
地址 0x50，5 kHz，内部弱上拉、完整四字节载荷、前两字节小端自增、SEND/STEP/WAIT100/JUMP。
两次独立打开/关闭 USB 控制口，发送计数从 1155 增至 1181，next 从 0x55a3 增至 0x55bd，
standalone=on、response=ignored、error=0、led_error=0，Wi-Fi SMP 回查最终哈希也通过。
记录为 `build/i2c-write-program-output-0.9.0.txt` 和 `build/i2c-write-independent-0.9.0.txt`。
当前没有外部上拉/从设备或仪器数据回读，完整帧的物理波形和解码尚未验收。

## 0.10.0 九类协议发送扩展

增加 SENT、PS/2 设备侧发送、Microwire、SMBus PEC 写事务、SBUS、CRSF、HDLC 风格同步帧、
JTAG TAP/IR/DR 和 SWD 请求波形。全部复用 PIO1 EXEC/DMA、20000 字静态事务缓冲、
MCU 流程和计数字段。参数、引脚、九份主示例及其他操作示例见
[协议发送扩展](outputs-extra.md)。

SENT 使用推荐增广 CRC4，支持状态和 1..6 数据 nibble、pause；PS/2 自动奇校验，
设备侧产生时钟并使用实际开漏；Microwire 支持可变地址位、8/16 位字、读/写/控制波形。
SMBus Byte/Word/Block 每次根据地址及完整载荷重算 PEC；SBUS/CRSF 自动打包 16 路 11 位通道，
分别生成反相 8E2 和 8N1 帧。CRSF 另支持原始 type/payload 加外层 CRC。
HDLC 自动 FCS16、五个 1 后填零，支持 NRZ/NRZI 和单独 CLOCK。
SENT 与通道例子使用有限内循环后 DATA 恢复初值，避免字段无界加数后越界停发。

JTAG 每次先 TAP Reset/Idle，再按 raw 或指定 IR/DR 位数执行，不读 TDO。
SWD 支持 line reset、可选 SWJ switch、DP/AP 读写请求；主机阶段推挽，
在 TA/ACK/RDATA 时段释放 SWDIO，停止时也释放。不采样 ACK/RDATA，不处理 WAIT/FAULT/重试。
SWD 的方向释放在首个 TA 下降沿之前完成；边界高/低半周期转移 5 个 PIO 周期，完整位周期不变。
生成完成不等于真实调试事务、EEPROM 编程或远端接收成功。

最终构建退出码 0，imgtool 验签通过，版本 0.10.0，MCUboot 镜像哈希为
`5211b944e429da59154b29d194b0995dbfbae1145cd86c193fe0a0493903276d`。
USB 上传、启动版本/哈希回读及确认通过：558,871 B，11.85 s、46.1 KiB/s、273 次请求、0 重试，
重启重连 18.47 s。Flash 558,720 B（66.23%），比 0.9.0 增加 3072 B；
RAM 261,800 B（49.17%）保持不变。工厂 UF2 为 1,181,184 B。
镜像及 SHA256SUMS 保存于本地 `build/releases/0.10.0/`，
构建和升级日志为 `build/outputs-build-0.10.0.txt`、`build/usb-upgrade-0.10.0.txt`。

47 项主机检查通过。新增直接编译生产 C 编排代码，检查 SENT 周期与增广 CRC、
PS/2 开漏与奇校验、Microwire 操作/地址/字长/READ 额外时钟、三种 SMBus 的地址覆盖 PEC、
SBUS 通道解包/flags/反相/偶校验、CRSF 通道与原始帧的 length/CRC、
HDLC flag/去填充/NRZI 和已知 FCS 向量及 residue、JTAG 状态序列/非字节移位、
SWD 请求/数据校验、方向所有权和 reset/switch。
另将真实 C 流程内核与生产载荷检查联合运行，验证 SENT 及 SBUS/CRSF 示例两个完整计数循环，
DATA 恢复后所有 SEND 的字段都在合法范围内。
包括旧协议回归、主机/固件非法输入拒绝、最大缓冲以及所有 JSON 示例。
记录为 `build/host-tests-0.10.0.txt`，不代替物理边沿和外部设备验收。

`check_outputs.py` 实板通过全部 24 种 wave 协议和 Modbus RTU 的单发、JSON 流程、
断开 USB 控制口后继续、运行时修改/镜像操作互斥、停止与资源回收。
新增端点包括 SENT 90 µs tick/768 tick pause、PS/2 256 B 及最高时钟、
Microwire 地址/字长/操作、SMBus 32 B Block 与 Byte、SBUS 正相与最大通道/flags、
CRSF 64 B 线上帧、HDLC 低速与 1 Mbit/s NRZI/最大载荷、JTAG raw/2048-bit/4-bit IR、
SWD 1 kHz reset/SWJ switch 与 1 MHz read/原始 write，以及非法参数/布局拒绝。
记录为 `build/outputs-check-0.10.0.txt`。脚本在单发与流程检查间恢复载荷/计数初值，
避免单发先推进计数字段后使有界示例从错误初值开始。

本轮再次出现 Wi-Fi 关联仍为 COMPLETED、但 IPv4 为 none、UDP 查询超时的既有现象。
通过已保存凭据 disconnect/auto_connect 后恢复 IPv4，未改凭据、未写静态地址，
记录为 `build/wifi-status-0.10.0.txt`、`build/wifi-reconnect-0.10.0.txt`；
该恢复不代表无线长期稳定性问题已修复。

恢复 IPv4 后 ICMP 可达，但 UDP SMP 查询仍超时；通过 `signals ota off/on` 重开监听后，
USB/UDP SMP 均回读正确的 0.10.0 版本、哈希和 confirmed。
证据为 `build/wifi-ota-reopen-0.10.0.txt`、`build/wifi-readback-0.10.0.txt`。
这是人工恢复结果，未新增自动恢复机制，也未定位长期断网原因。

`check_program`、`check_protocols`、`check_i2c_scope` 实板回归均通过，
记录为 `build/check_*-0.10.0.txt`，覆盖旧 UART/SPI、字段加减、MCU 流程和地址诊断。

最终启动 `examples/sent-loop.json` 后下载工具退出：GP0 SENT、GP3 标记，tick=3 µs、
pause=100 tick，状态 0、6 个数据 nibble，首数据 0..15 循环自增，CRC 自动更新，
每次 SEND/STEP 后 WAIT 100 ms，内循环 16 次后 DATA 恢复初值再外循环。
两次关闭控制口后重连，发送计数从 2499 增至 2538，program=running、standalone=on、
error=0、led_error=0，心跳继续递增；USB/UDP SMP 回读最终哈希一致。
记录为 `build/sent-program-output-0.10.0.txt` 和 `build/sent-independent-0.10.0.txt`。
无外部接收器和仪器数据回读，本轮仍未验收实际频率、边沿、示波器解码和真实设备接收。

## 0.11.0 固定 8 路采集与 PyQt6 上位机

2026-12-04 完成 PIO2 采集：CH0～CH7 固定为 GP10～GP17，独立于 PIO1 的 GP0～GP3 输出。
支持 13 个固定采样率档位（1 kS/s～10 MS/s），有限长度 4～65536 点、立即 / 双边沿方向触发、
触发超时和内部输入偏置。采集期间检测 RX FIFO stall / DMA 错误，不发布含时间缺口的成功记录。
采集线程空闲时等待信号量，不进行周期轮询。

采样后在板端选择无损 RLE8 或 RAW8，保存原始 CRC32，通过同一 USB CDC 上的 SMP 组 0x5343
分块读取。`.sigcap` 包含采样参数、GPIO 映射和原始压缩数据，使用 ZIP/DEFLATE 保存。
当前不是 USB 无限实时采样流，压缩不延长有限采样窗口。完整格式和命令见 [采集说明](capture.md)。

上位机从 GTK4 重写为 PyQt6，默认启动器仍为 `tools/gui.sh`，新增 Windows `tools/gui.cmd`。
保留 29 种输出模式、流程编辑、自增减、USB 监视与升级、独立 UART 日志；新增设备采集读取、
离线 `.sigcap` 打开 / 保存、8 路原始波形、缩放、平移和 A / B 游标。
Linux 实测，Windows / macOS 尚未做安装和硬件验收。使用方法见 [上位机说明](gui.md)。

最终构建和 imgtool 验签通过，FLASH 563728 / 843626 B（66.82%），
RAM 395560 / 532480 B（74.29%）。版本 0.11.0，MCUboot 镜像哈希：

```text
18213f9aa9a1d7c1dcc85a69373b0f4c0cb506ee1d1491d81041a19c3317583f
```

USB 在线安装后，最终回读 active 镜像版本 / 哈希与本地一致，confirmed=true。
签名文件及 factory UF2 保存在 `build/releases/0.11.0/`，附 SHA256SUMS；签名私钥未导出。

验证证据：

- `build/capture/host-tests.log`：67 项检查通过，包含实际 C RLE 编解码边界、RAW 回退、CRC、文件往返和固定档位校验。
- `build/capture/final-hardware-check.log`：全部 13 档实板采集通过，MCU 拒绝任意采样率。
  GP0 → GP10 物理回环中，1 kHz PWM 在 10 kS/s、100 kS/s、1 MS/s、10 MS/s 下分别得到约
  5、50、500、5000 点半周期；CH1～CH7 检查内部弱下拉静态输入。
  同时覆盖压缩 / RAW、CRC / 文件往返、输出 / 采集独立停止、触发超时恢复和升级门控。
- `build/gui/qt-hardware-check.log`：68 次协议 / 示例表单往返，实际 Qt 控件验证下载回读、单发、自减、
  断开后继续输出、停止释放、采集启动 / 读取、文件读取、缩放平移、游标和日志错误恢复。
  通过相同镜像的升级跳过路径检查集成，未额外写入不同版本。
- `build/capture/final-device.txt`：最终版本、板端状态和镜像回读。
- `build/gui/qt-*.png`：实际 PyQt6 浅色 / 深色、正常 / 紧凑窗口截图。

测试开始时板端为停止的 I²C-write 配置（50 kHz、地址 0x50、内部弱上拉、两字节小端自增），
测试结束恢复该配置和当前载荷，保留“已配置、未运行”，没有擅自重新开始输出。
捕获记录保留在板端及本地文件。回环验收覆盖 CH0 的时序与其余通道静态状态，
不代表 CH1～CH7 的独立动态输入或外部接口电气兼容性已逐路验收。

## 0.12.0 环形连续采集验收（2026-12-04）

- PIO2 固定 8 路输入，新增两个 DMA 通道以 CHAIN_TO 硬件交替运行。
  64 × 2048 B 环形区共 128 KiB，与高速单次模式的两块 64 KiB 缓冲复用。
  完整块经主机确认后才释放；满缓冲停止并保留完整前缀，不覆盖未读数据。
- 连续档位为 1、2、5、10、20 kS/s，默认 10 kS/s。GUI 后台读取、追加 `.sigstream`，
  按约 10 Hz 更新最近 65536 点。保留 13 档高速单次采集与 `.sigcap` 快照。
- 最终构建 RAM 399680 / 532480 B（75.06%），FLASH 566372 / 843626 B（67.14%）。
  签名应用 566524 B；active 镜像摘要
  `db0d1b50882cdd5caeae2f5f4bdc5412a1eceab17ed5a6b76458d59db7db0303`。
  USB 上传 12.00 s、46.1 KiB/s、277 请求、0 重试；重启重连 18.71 s，0.12.0 已确认。
  在线包与工厂 UF2 中的应用摘要一致，分别通过签名验证；独立签名的 TLV 可以不同。
- 主机单元测试 79 项通过，包括实际 C 槽所有权算法跨 10000 次块切换、满缓冲停止、
  重复 ACK、CRC / 序号 / 时基拒绝、文件完整历史及中断恢复、磁盘失败和断连清理。
  `compileall` 通过。既有 PyQt 68 个协议 / 示例表单往返检查通过。
- GP0 → GP10 物理回环：最终固件五档连续记录均完成，输出并行，块边界周期检查通过。
  停止消费后恰好保留 63 个完整块，首块重复读取一致；单次 1 MS/s 65536 点回归通过。
  上升沿触发首样本为 1、下降沿首样本为 0，均实测通过；触发超时释放资源且输出继续。
  Zephyr `ETIMEDOUT` 数值为 116。
- 密集变化 RAW 长测：20 kS/s 持续接收 30.02 s，完整记录 620544 点，错误 0，
  最大观察积压 10 块；50 kS/s 约 8.83 s 后报告 ENOBUFS（105），故最终固件不开放该连续档。
  这属于一次本机实测，不代表任意 PC / 系统负载下的无限时长保证。
- 物理回环源为每帧 1000 周期的 PWM 输出，源程序每秒重装一帧时本身有间隔；
  验收区分源帧间隔与 DMA 块边界，不能把源暂停当作采集停顿。
- PyQt 实板连续记录超过 65536 点，停止后排空完整块，文件重读总点数与接收端一致，
  浅色 / 深色 / 980×680 紧凑视图检查通过。界面只显示文件最近窗口，不支持任意历史区间浏览。
- 测试后恢复原先停止状态的 I²C-write 配置。CH1～CH7 仍只验证静态下拉，
  不代替各通道动态信号与电气验收。没有新增预触发、条件组合触发或协议触发。

证据：`build/ring-build-final.log`、`build/ring-update-final.log`、`build/ring-host-tests.log`、
`build/ring-hardware-final.log`、`build/ring-soak.log`、`build/ring-qt-check.log`、
`build/ring-qt-stream-hardware.log`、`build/capture/ring-final-device.txt`。
发布文件与校验和保存在 `build/releases/0.12.0/`。
最终只读状态复查见 `build/capture/ring-current-state.txt`；桌面原生 Qt 已限时打开并加载实测文件，
截图为 `build/gui/qt-ring-live.png`。检查后关闭窗口并释放 USB 控制口，当前输出和采集均未运行。

## 0.13.0 连续覆盖与预触发（2026-12-04）

- 连续记录改为满缓冲覆盖最旧块，采样不因主机跟不上而停止；两个 DMA 预留槽排除在可读区外，
  复制完整块时与 DMA 重装中断串行，避免读取正在复用的槽。实际 PIO / DMA 故障仍报错。
- SMP 连续响应新增相对请求 ACK 的 `lost` 块数及板端 `overwritten` 未确认覆盖计数。
  主机按实际相邻块序号计算缺失样本与死区，板端未确认数不直接用作主机丢点数。
- `.sigstream` 新写版本 2：缺口与后继块在一帧内提交，结束帧保存时间轴、实收和缺失统计。
  继续支持旧版本 1 文件。快照保存缺失掩码，GUI 缺口留空标红，游标提示缺失，禁止补成低电平。
- 新增 10% / 50% 预触发单次采集。PIO / 双 DMA 始终先采样填历史，MCU 在采样数据内寻找边沿，
  触发后收齐指定点数并冻结；原始环形区旋转到精确窗口后再压缩。
  65536 点的 10% 对齐到前 6552 点、后 58984 点；50% 为前后各 32768 点。
  GUI 以触发索引为 T=0，前段显示负时间，文件保留比例、索引和实际时基。
- 预触发仅开放 1 kS/s～1 MS/s 十个固定档位，普通无预触发单次仍可到 10 MS/s。
  10 MS/s / 65536 点实测曾因所需历史被覆盖而报 EOVERFLOW，当前不开放这个预触发档。
  超时从历史填满后按样本位置计算；CPU 检查完整块带来报告延迟，不改变窗口内的时间轴。
  跨圈回环测试等待参数改为 15 秒，以容纳 USB 控制调用本身约 2.5 秒的启动返回时间；
  原先 5 秒参数在测试发出输出启动命令之前已经接近超时，不是预触发位置错误。
- 构建 RAM 399736 / 532480 B（75.07%），FLASH 568100 / 843626 B（67.34%）。
  签名在线镜像 568250 B，镜像摘要
  `e5ec7c6d61ea8091aca5164a01809797d0ca2cace0f6b976ab087560cc2cac0f`。
  最终 USB 上传 12.07 秒、46.0 KiB/s、278 请求、0 重试；重启重连 18.73 秒，0.13.0 已确认。
- 92 项主机测试通过：实际 C 环形队列持续覆盖、旧 ACK、跨 10000 次切换；CRC / 序号 / 缺口声明校验；
  大缺口内存有界、缺口文件与快照往返、旧文件读取；实际 C 预触发边沿、跨块边界、填充与超时、
  环形旋转精确窗口和参数校验。Python compileall 通过。
- GP0 → GP10 回环：预触发各正式档位边沿定位通过；1 MS/s / 65536 点的 10% / 50%、
  上升沿 / 下降沿都检查了触发索引前后电平。跨环形区一圈后才启动输出，仍正确保留触发前低电平历史。
  最终固件复验 1 MS/s 完整窗口、跨圈历史、历史填满后的触发超时与手动停止释放两个 DMA。
- 实际 PyQt 界面验证 10% / 50% 控件、T=0、深色紧凑布局、实测覆盖缺口文件及缺失区间游标。
  原有 68 个协议 / 示例表单往返与单次采集界面回归通过；离线连续滚动回归通过。

证据：`build/pretrigger-build-final.log`、`build/pretrigger-update-final.log`、
`build/pretrigger-host-tests.log`、`build/pretrigger-hardware.log`（初次测试含高档位及等待时间边界）、
`build/pretrigger-hardware-final.log`、`build/overwrite-hardware-final.log`、
`build/pretrigger-qt-features-hardware.log`、`build/pretrigger-qt-regression.log`。
发布文件位于 `build/releases/0.13.0/`。

最终覆盖验收在 0.13.0 上暂停主机读取 15 秒和 8 秒，采集持续运行且错误为 0。
恢复后记录缺口分别为 229376 点（11468.8 ms）与 190464 点（9523.2 ms）；
结束文件统计时间轴 550912 点、实际接收 131072 点、缺失 419840 点，共 2 段，
实际接收与缺失之和等于时间轴点数。正常停止后排空所有完整块并通过文件重读校验。
最终实机回读见 `build/capture/pretrigger-final-device.txt`：镜像哈希正确且已确认，
输出恢复到已配置但未运行状态，采集 stopped、两个 DMA 均已释放，USB 控制口已关闭。
工厂 UF2 内嵌镜像和在线包分别通过签名校验，版本及载荷摘要一致。

### GUI 自动读取单次结果（2026-12-04）

修复单次 / 预触发完成后只刷新状态、仍要求点击“读取结果”的缺口。
完成状态触发同一 I/O 工作线程下载、CRC 校验和波形显示；本次连接每个采集编号仅自动尝试一次，
防止状态轮询反复下载并重置游标。重连读取板端已有结果，失败保留手动重试入口；
采集未完成、出错和连续模式不走单次读取。模拟设备改为递增编号并正确区分 finite / scope。

验证：92 项 Python 单元测试、compileall、68 项 Qt 协议 / 示例往返及原有波形操作回归通过。
`tools/check_capture_auto_gui.py` 验证自动完成读取、下一编号、去重、重连、CRC 失败后手动重试、
活动 / 停止 / 错误 / ring 排除、忙时延后以及 50% 预触发显示。
实机 `--hardware` 在 0.13.0 上完成两次 1 MS/s、16384 点采集并自动读取，重复状态不下载、
断开再连接自动读取同一结果。板上原有 #10 预触发 10% 结果已在测试前自动读取并保存至
`build/capture/before-auto-read-check.sigcap`。测试不改变输出配置或运行状态。
截图 `build/gui/qt-auto-read-demo.png`、`build/gui/qt-auto-read-hardware.png`。

### GUI 从设备读取发送流程（2026-12-04）

输出编辑区增加“从设备读取”，通过现有 Shell 查询将 29 种输出模式的参数、当前载荷、
计数器及完整指令表转成草稿。wave rate / option 反向转换后重新编译比对，避免静默丢失参数位。
UART 非 8N1 格式、空流程、缺失 / 不完整字段等明确报错，失败保留原草稿。
只读取配置和指令，不恢复 PC、等待进度、跳转剩余次数或最初的计数器种子；
重新下载从指令 0 开始。模拟设备保留最近下载的程序，支持回读和界面验证。

验证：98 项单元测试通过，覆盖全部协议 / 示例参数往返、备选打包选项、负步长 / 大端计数器、
当前载荷、64 条最大指令表及 256 字节 DATA、损坏回复和只读查询约束；compileall 通过。
原有 Qt 68 项协议 / 示例与波形回归通过。
`tools/check_program_readback_gui.py` 离线验证 29 种协议载入、JSON 导出、跨协议草稿保留、
失败保留原编辑内容和连接 / 忙碌按钮状态。
实机 `--hardware` 只执行 `signals program list`、`signals status`、`signals program status`，
读回正在运行的 50 kHz I²C-write、0x50 地址、当前四字节载荷、前两字节 LE +1 计数器及
SEND / STEP / JUMP 0,0 三条指令，重复读取及 JSON 导出通过。
读前 / 读后输出和流程均为 running，发送计数继续增加，没有下载、停止或重启指令。
导出样本 `build/readback-current.json`；截图 `build/gui/qt-program-readback-hardware.png`、
`build/gui/qt-program-readback-compact.png`。本次只更新上位机，固件保持 0.13.0。

## 0.14.0 双缓冲发送与指令延时移除

移除流程解释器对每条指令施加的约 1 ms 等待；显式 WAIT 保持，连续 256 条无 I/O / 正等待
指令后才让出约 100 µs，避免纯跳转空循环占满 CPU。预览游标与载荷独立于实时状态，
提前构建不会提交 STEP / DATA / JUMP，遇到正 WAIT 或预览上限时回退到按需构建。
下一帧载荷不合法时，不阻止当前合法帧发送；实际执行到下一 SEND 才报错。

PIO wave 新增第二个 80000 字节缓冲。启动当前帧的 DMA / PIO 后，CPU 构建下一帧；
实际载荷匹配时复用预构建结果。一个 PIO SM 和一个 DMA 通道保持，PIO 帧尾 IRQ0 唤醒发送线程，
DMA 回调单独确认源数据搬运结束；ISR 只屏蔽该 IRQ 源，保留 IRQ WAIT，在线程停 SM 后清除，
避免帧尾提前恢复执行造成 FIFO 停顿。状态新增缓冲数、完成方式及预构建 / 命中累计计数。
这仍是 CPU 交接，未实现 DMA 链式无缝切换，不承诺固定微秒帧间隔。

构建：FLASH 569336 / 843626 B（67.49%），RAM 479808 / 532480 B（90.11%）。
保留 128 KiB 采集缓冲，双缓冲不侵占它。Zephyr sysbuild / MCUboot ECDSA-P256
生成签名镜像，bin / hex 均通过 imgtool 签名验证，载荷摘要为
`31c7bab5d6ec78a5a187011cfad711a025f82004f9b18226d4519bbc4fe622f1`。
USB 上传 12.07 s、46.1 KiB/s、279 请求、0 重试，重启重连 18.76 s，0.14.0 镜像已确认。
在线包与工厂 UF2 位于 `build/releases/0.14.0/`，含 SHA256SUMS。

验证：

- 99 项单元测试通过，包括真实 C 游标与预览、有限嵌套跳转、数据隔离、进位 / 借位、WAIT 屏障和空循环有界预览。
- GP0 → GP10，1 MS/s、65536 点回环，按固定 0x50+W 地址的 SDA 边沿特征识别相邻 START。
  升级前 15 个 START，中位重复间隔 4496.5 µs（4408～4512 µs）；升级后 60 个 START，
  中位 1096 µs（1041～1129 µs）。这是 START 到 START 的采样测量，不是独立 SCL / STOP 电气验收。
  每帧理论命令周期 62208 / 64 MHz = 972 µs，余下仍有 CPU 交接开销。
- 真实板端预构建命中计数增加。有限 10 帧、自增 / 自减、大小端、DATA、正 WAIT、长 WAIT / 空循环停止，
  以及未来 DShot 载荷越界时只完成当前一帧后报错，均符合原流程语义。
- 全部 24 种 wave 协议和 UART / SPI / Modbus 各完成精确 4 帧有限程序，错误为 0。
- 五档连续采集与 PWM 输出并行通过，完整记录分别为 4096 / 8192 / 22528 / 45056 / 90112 点，
  错误均为 0；满缓冲覆盖、单次回归、触发超时不停止输出均通过。
  本次只验收回环 CH0。初次旧测试错误要求其余未回环七路也为 0，观察到背景位为 0xB6，
  已按实际接线仅比较 CH0 的 PWM 边沿，其余七路不作动态信号正确性结论。
- GUI 29 种协议回读、JSON 导出与按钮状态回归通过。

证据：`build/pipeline-build.log`、`pipeline-update.log`、`pipeline-host-tests.log`、
`pipeline-before.log`、`pipeline-hardware.log`、`pipeline-protocols.log`、`pipeline-capture.log`、
`pipeline-qt.log`；原始回环保存在 `build/capture/pipeline-before.sigcap` 和 `pipeline-after.sigcap`。
测试前程序保存于忽略目录 `local/pipeline-before.json`，验收后恢复其配置及运行状态。

## 0.15.0 I²C-write 硬件链式发送

I²C-write 分配第二个 DMA，通过 CHAIN_TO 自动连接两个已准备的波形缓冲，帧尾改为不阻塞的
IRQ SET。其他协议继续使用原单通道 / IRQ WAIT 发送。停止时支持排空已交给硬件的内容，
正 WAIT 及有限流程末尾断开链。停止状态下 `signals wave chain on|off` 可切换，DMA 不足回退到原路径。
状态新增链式开关、第二 DMA、链接和欠载累计计数；不及时供数会报错，不重发旧缓冲。

实机首轮发现状态查询持有 state_lock 向 USB 输出，能阻塞下一帧准备。改为先在锁内格式化到
独立文本缓冲，再释放发送锁输出；载荷也先拷贝再输出。发送线程优先级由 7 调整为 2。
修正后的逐帧链式试验镜像在 50 kHz / 4 字节配置下，同版本 chain off 的 START 重复间隔
中位 1080 µs（1059～1143），chain on 为 972 µs（972～973），后者记录 68 个 START。
GP0 → GP10、1 MS/s 回环数据解出 67 个连续 LE +1 值，地址 0x50 和 AA FF 尾字节正确。
1 / 2 / 3 / 10 / 101 帧、两个计数方向、DATA、正 WAIT、重复停止、2 kHz 和 100 kHz、
256 字节帧检查通过，见 `build/chain-hardware-final.log`。

但逐帧版本在 20 kS/s 环形采集、频繁状态查询并行时仍出现欠载，不能作为并行稳定性通过：
一次主机覆盖缺口由测试错误当作故障，后续分开统计后又观察到真正的输出欠载 -32，见
`build/chain-soak.log`、`build/chain-soak-final.log`。

因此最终实现为简单 SEND → [STEP] → JUMP 0 循环及无间隔普通 loop 批量预构建，
每批最多 16 帧、目标时长约 16 ms；单帧较长时仅一帧。有限 JUMP 剩余次数限制批次长度，
批内每帧仍保留各自的 START / STOP、自增载荷和帧标记。复杂 DATA / 嵌套流程保持逐帧方式。
波形缓冲总大小不变。实时状态按批次完成提交，GUI 监视标签改为“载荷游标”，
不声称它是当前线上字节的快照。停止需要排空当前批和已排队后继批；当前配置两批理论合计约 31.1 ms。

最终构建：FLASH 573756 / 843626 B（68.01%），RAM 481912 / 532480 B（90.50%），
128 KiB 采集环形缓冲保留。101 项单元测试通过，包括实际 C 批量波形与逐帧命令流对比、
进位 / 借位、批内空闲和非阻塞帧尾；compileall、git diff --check 通过。
签名 bin / hex 均通过 MCUboot imgtool 校验，摘要
`1aaf0c987ca126dac306794c9d5fc553426259586b60a6cdd86b7d5e7d92392b`。
USB 上传 12.17 s、46.0 KiB/s、281 请求、0 重试，重启重连 18.80 s，镜像已确认。
发布文件在 `build/releases/0.15.0/`，含 SHA256SUMS。

截至本记录，最终批量版本的设备验收调用被自动审批拒绝，理由是当前执行策略不允许提升设备访问权限；
不能将前述逐帧版本结果扩大为最终批量版本的实机验收结论。
待权限恢复后运行 `tools/check_chain.py verify`、`tools/check_chain.py soak` 及协议回归，
再从 `local/chain-before.json` 恢复原程序 / 运行状态并连接 GUI。
最终批量镜像已在线启动，但原输出配置因重启已清空，尚未执行最后恢复操作。
用户确认继续后再次请求设备访问，仍被自动审批以禁止提权为由拒绝；测试进程未启动。
本地重新执行 101 项测试全部通过，记录为 `build/chain-host-tests-continued.log`。
最终界面离线回读回归通过，覆盖 29 种协议、当前载荷、跨协议草稿保留、失败保留编辑内容、
JSON 导出和紧凑 / 深色界面，记录为 `build/chain-qt-readback-continued.log`。
发布文件 SHA256SUMS 再校验通过；GUI 已重新打开并保持未连接，未恢复或更改板端输出。

## 通信协议文档补充（2026-12-05）

新增 `docs/communication.md`，以应用 0.15.0 的命令 handlers、Python 客户端及工作区 Zephyr 4.5
MCUmgr 实现为依据，集中说明连接 / DTR、Shell 命令与状态、流程下载、SMP 头 / 串行封装、
采集 CBOR / RAW / RLE / CRC、连续 ACK / 覆盖缺口、升级和超时恢复。
README、设计、流程、采集、GUI 文档增加入口；纠正旧停止说明和批量 wave 统计的单位。
101 项现有单元测试通过（`build/communication-host-tests.log`）；两组文档中的 SMP / USB
向量与现有编码器逐字节一致，本地链接和代码块围栏检查通过。
本次只改文档，没有修改固件、上位机行为、设备配置或进行新的实板验收。
