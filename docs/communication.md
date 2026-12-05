# 设备控制与通信协议（0.15.0）

本文面向自行编写 PC、MCU 或其他控制端的开发者，描述当前 Pico 2 W 固件的实际接口。
适用基线为应用 0.15.0、Zephyr 4.5.0；这是现有 Shell / SMP 接口的实现说明，
不是新增或承诺跨版本兼容的机器协议。后续固件应先查询能力，再使用对应功能。
本文不改变固件，也不扩大硬件验收范围；0.15.0 最终批量发送的待验收项见 [开发记录](development.md)。

## 1. 接口、连接与版本探测

| 接口 | 用途 | 当前约束 |
| --- | --- | --- |
| 板载 USB、单 CDC ACM | Shell 控制、SMP 采集读取、MCUboot 管理 | 一个控制端独占，所有请求串行执行 |
| UART1，GP8 TX / GP9 RX，115200 | 独立日志 | 3.3 V；没有交互 Shell 或串口恢复升级入口 |
| Wi-Fi、IPv4 UDP 1337 | SMP 管理，现有工具用于 OTA | 无文本 Shell、无流程下载入口；非加密、无会话认证 |
| GP0～GP3 | 被测数字协议输出 | 不是主机控制串口；一次一种输出模式 |
| GP10～GP17 | 固定 8 路采集输入 | CH0～CH7 对应位 0～7，0～3.3 V，与目标共地 |

USB 串口设置采用 115200、8N1、无流控；CDC 的波特率设置不等于 USB 总线吞吐。
打开后置 DTR=1，现有客户端等待约 300 ms 后开始交互。
Linux 端口可为 `/dev/ttyACM1`，Windows 可为 `COM5`，都只是示例，不能硬编码端口编号。
现有工具按 USB product `Signals development` 自动发现；零块或多块时要求显式指定端口。

连接顺序：

1. 独占打开 CDC，设置 DTR；不要同时打开 GUI、终端和升级工具。
2. 发送空命令 `\r`，消费到完整提示符 `signals> `，同步 Shell。
3. 查询 `signals info`，要求 `firmware=signals`，记录 `version`。
4. 检查所需能力，例如 `program_max=64`、`capture_channels=8`、
   `capture_stream_rates=...`、`capture_pretrigger=10,50`。
5. 查询 `signals status`；要取得载荷，再查询 `signals program status`。

连接和只读查询不启动或切换输出。普通 send / loop 默认在撤销 DTR 后停止，
可在停止状态下用 `signals standalone on` 改为独立运行。
`signals program run` 自动设置 standalone=on，关闭 PC 程序后继续运行。
发送配置、载荷和指令表只保存在 RAM，复位 / 断电清空；Wi-Fi 凭据单独通过 settings 保存。

Wi-Fi UDP 与 USB 共用已注册的 SMP handlers，没有按通道隔离自定义采集组；
已知编号的采集 READ 并未在固件中限制为 USB。现有 GUI / 采集工具仅实现并验证 USB 工作流，
不要据此假定存在无线启动采集或无线下载流程的接口。`signals ota off` 关闭整个 UDP SMP 监听，
不关闭 USB SMP；`ota on` 重新开启，仍需已联网。

## 2. Shell 文本格式与应答

### 2.1 请求和完成边界

请求为 ASCII 命令，以单字节 CR（`0D`，Python `b"\r"`）结束，例如：

```text
signals info\r
signals program status\r
```

上面 `\r` 是字节的可视表示，不发送反斜杠和字母 r。
一次只发送一条命令，等待提示符的完整字节序列 `b"signals> "` 后再发送下一条。
响应可能包含命令回显、CR/LF 和 ANSI 控制序列；解析前应去除 ANSI、统一换行，
并排除回显和提示符。固件 Shell 输入缓冲为 640 字节，客户端命令应短于这个长度；
256 字节 HEX 载荷加命令前缀可放入，不能把整个 JSON 文档写入串口。

Shell 没有统一的请求 ID、长度字段、CRC 或数值返回码封装。
提示符出现只代表该命令处理已返回，不能据此认定发送 / 采集已经完成。

| 回复 | 含义 | 后续操作 |
| --- | --- | --- |
| `accepted=send` / `accepted=loop` | 已启动异步发送 | 查询 output、error、发送计数 |
| `accepted=program standalone=on` | 已启动流程 | 查询 program；有限流程等待 done / error |
| `accepted=capture` | 已启动采集 | 查询 capture；完成后读取或持续轮询 SMP |
| `program_check=ok` | 静态检查通过 | 还未发送，需显式 run |
| `program=ready program_steps=N` | 已追加指令 | 核对 N，再下载下一条 |
| `... rejected: ...` / `Expected: ...` / 帮助或未知命令 | 参数、状态或命令错误 | 保留完整回复，修正后再操作 |

不同命令错误文字不完全统一，例如 `SPI is not selected`、`Protocol stop timed out`。
不能只搜索某一个错误词；应按命令检查成功标记、状态和范围，缺少预期字段视为失败。
Shell 错误中的负数通常是 Zephyr errno，不是后文的正数 SMP 错误码。

### 2.2 参数与状态解析约定

- 除明确标注 HEX 的字段外，命令整数使用十进制。HEX 数据为连续偶数位字符，不带空格或 `0x`。
- **硬件 I²C 的 address 参数是十六进制**，例如 `signals i2c config 100000 50` 表示地址 0x50。
  wave 的 rate / option 是十进制；I²C-write 的同一地址要写成 option=80，或启用弱上拉时 336。
- `key=value` 以空白分隔，可能跨多行；不要依赖行序、字段顺序或固定行数，忽略未知字段。
  值可为空，如尚无载荷时 `next_data=`。数值通常十进制，`address`、`next` 等可有 `0x` 前缀。
- 0/1 与 on/off 都存在；按各字段类型解析，不能将字符串 `"0"` 当作真值。
- 单次 `signals status` 的生成器、采集、网络信息也不是全局原子快照；
  `program list`、`status` 和 `program status` 多次查询之间，运行游标和载荷仍会变化。
  要取得一致且可重放的配置，先停止发送再读回；只观察时可以继续发送。

### 2.3 使用现有 Python 通信层进行只读查询

在项目根目录执行，关闭其他占用该串口的程序，并替换实际端口：

```sh
PYTHONPATH=desktop:tools .venv/bin/python - <<'PY'
from signals_app.device import Device

device = Device()
try:
    info, state = device.open('/dev/ttyACM1')
    print(info)
    print(state)
    print(device.shell('signals program list'))
finally:
    device.close()
PY
```

该例只查询状态与表，不下载、启动或停止发送。跨平台客户端可参考同一 Device 调用顺序，
自行实现本节文本收发和第 5 节 SMP 封装；不要求使用 PyQt。

## 3. 输出控制命令

以下命令均有前缀 `signals `。`P` 代表 uart、spi、i2c、wave、modbus 之一。
详细的协议引脚、载荷布局和参数位分别见 [基本协议](protocols.md)、
[数字输出](outputs.md)、[扩展输出](outputs-extra.md)。

### 3.1 公共和协议配置

| 命令（省略 signals 前缀） | 参数 / 回复 / 状态影响 |
| --- | --- |
| `info`、`status` | 只读能力 / 完整状态；status 不含 next_data |
| `mode <uart|spi|i2c|wave|modbus|none>` | 等待旧输出停止、释放资源，清空载荷、计数规则和指令表；none 释放全部输出 |
| `uart config <baud> <bits> <parity> <stop>` | 1200～1000000、7/8、N/E/O、1/2；无流控 |
| `spi config <hz> <mode>` | 10000～8000000 Hz、mode 0～3；8 位、MSB first、CS 低有效 |
| `i2c config <hz> <address HEX>` | 100000 / 400000 Hz、08～77；真实 ACK 必需 |
| `wave config <protocol> <rate> <option>` | protocol 从 info 的 wave_protocols 选；参数表见输出文档；清空旧载荷、counter、流程 |
| `modbus config <baud>` | 1200～115200，固定 8E1，自动 CRC 和静默期 |
| `P data <HEX>` | 通用长度 1～256 字节，各协议另有限制；成功回复 frame_bytes；清除原 counter 规则 |
| `P send` | 一次有限事务；回复 accepted=send |
| `P loop <gap_ms>` | 重复有限事务，间隔 0～60000 ms；回复 accepted=loop；普通循环成功后自动 STEP |
| `P stop` | 停止当前唯一输出，保留配置 / 表；返回生成器状态 |
| `P release` | 要求已停止且非升级中，释放资源并清空配置 / 表 |
| `P status` | 返回当前唯一生成器状态 |
| `spi rx` | 最近一次成功 SPI 事务的 rx_bytes、rx HEX；不是连续接收队列 |
| `modbus frame` | 只读 wire_bytes、next_wire（含自动生成的 CRC） |
| `standalone <on|off>` | 停止状态修改，控制 DTR 撤销后的发送行为 |
| `wave chain <on|off>` | 停止状态修改；开启要求已配置 I²C-write 且已分配第二 DMA |
| `i2c pullups <on|off>` | 硬件 I²C 已配置且停止时，设置内部弱上拉 |
| `i2c scope <hz> <gap_ms>` | 地址诊断，2000～20000 Hz、5～1000 ms；只发地址并采样 ACK，不发载荷 |
| `reboot`、`bootsel` | 先停止采集和发送，再复位 / 进入 ROM USB 恢复；USB 将断开 |
| `ota <on|off>` | 开关 Wi-Fi UDP SMP 监听；不改变 Wi-Fi 凭据或 USB 控制 |

修改配置 / 载荷 / counter / 指令表前须停止发送，升级期间也拒绝。
从 mode none 可直接 config 认领模式；跨模式 config 不会自动切换，须先 mode。
mode 即使切到相同模式也有清空副作用，不能用作只读同步。
发送和采集可以并行，停止一个不会停止另一个；镜像写入和 SMP reset 与两者执行状态互斥。

普通事务 stop 等待当前事务结束；0.15.0 I²C-write 链式 stop 还排空当前批与已交给硬件的后继批。
因此 stop 不是立即切断 GPIO。当前 50 kHz / 四字节简单循环每批最多 16 帧，
两批理论约 31.1 ms；长事务可能等更久。此时序仍须实板验收。

### 3.2 计数与流程

| 命令 | 范围 / 回复 |
| --- | --- |
| `signals counter set <offset> <width> <le|be> <step>` | offset 0～255，width 1～4，非零有符号 32 位 step；字段必须落在载荷内；UART 要求 8 数据位 |
| `signals counter off` | 关闭修改规则，保留载荷 |
| `signals counter status` | 生成器状态＋next_data HEX |
| `signals program clear` | 清表，program=empty program_steps=0 |
| `signals program add send` | 发送当前载荷 |
| `signals program add step` | 按 counter 修改，按字段宽度模运算；要求 counter 已启用 |
| `signals program add wait <ms>` | 0～60000 ms，可停止 |
| `signals program add jump <target> <count>` | target 0～63，check 时要求目标在表内；count 0～65535，0=无限，否则表示跳转次数 |
| `signals program add data <HEX>` | 长度须与当前帧长相同，替换载荷，保留 counter |
| `signals program list` | 每行 `索引 指令 参数`，最后 program_steps=N |
| `signals program check` | 检查当前配置 / 载荷 / 表，成功 program_check=ok |
| `signals program run` | 从 0 开始、重置跳转计数 / executed、启用独立运行；不恢复初始载荷 |
| `signals program stop` | 停止，保留配置；也可停止非程序 loop |
| `signals program status` | 生成器状态＋next_data；可以运行时查询 |

最多 64 条指令，索引从 0 开始；执行到表末尾自然 done。程序 SEND 不自动 STEP，
必须显式添加。`send → step → jump 0 9` 总共发 10 帧。失败后不执行后续 STEP。
多条命令下载不是原子事务；客户端先完整检查输入，再下载、逐条回读比较、check，最后 run。
失败时不要运行残表。流程语义与 JSON 示例见 [program.md](program.md)。

### 3.3 完整下载和只读回读示例

下面是 UART 115200 8N1、前两字节 LE 自增、10 帧的完整下载顺序。
每行独立发送 CR 并等待提示符，不能把代码块作为一个 Shell 请求。

```text
signals mode uart
signals uart config 115200 8 N 1
signals uart data 0000aaff
signals counter set 0 2 le 1
signals program clear
signals program add send
signals program add step
signals program add jump 0 9
signals program list
signals program check
signals program run
signals program status
```

list 的预期有效内容（不含回显 / 提示符）：

```text
0 send
1 step
2 jump 0 9
program_steps=3
```

check 成功后才 run；status 轮询到 program=done 且 error=0，核对 frames_sent 相对启动前增加 10，
而不是等于 10。计数统计可能包括本次上电以来的旧任务。
只读恢复编辑文档使用 list → status → program status，不发送 mode / config / run。
读回的是当前载荷和指令，不包含最初种子、跳转剩余计数、WAIT 剩余时间或可恢复执行上下文。

## 4. 状态字段

未配置协议时部分字段不出现。计数可在复位时清零，有限宽度计数也可能回绕；
不要将跨复位的差分解释为实际发送 / 丢失量。

| 字段 | 类型 / 单位与语义 |
| --- | --- |
| firmware、version、features | 固件名称、应用版本、逗号分隔的能力 |
| uptime_ms、heartbeat_ticks、led_error | 毫秒；心跳成功翻转次数；最近 LED 操作 errno |
| output | idle / configured / running / updating |
| mode、protocol、backend | 顶层模式、wave 协议名、实际实现后端；protocol 并非所有模式都有 |
| frame_bytes、frames_sent、bytes_sent、attempts | 载荷长度、成功事务数、成功载荷字节累计、尝试次数；不是目标接收成功证明 |
| error | 最近输出 errno，0 表示无错误；不能只凭 output 已停止判断成功 |
| program | empty / ready / running / done / stopped / error |
| program_steps、program_pc、program_executed | 表长、取指游标、已取出指令数；不是已完成物理帧数 |
| counter、offset、width、order、step、next | counter 开关、字节偏移 / 宽度、大小端、步长、当前字段值 |
| next_data | program / counter status 附加的当前载荷 HEX；可以为空 |
| baud、bits、parity、stop、hz、spi_mode、address | 当前协议参数，按协议解释，address 为 7 位 HEX |
| rate、option、wave_words、wave_cycles | wave 配置与最近启动缓冲的命令数 / 理论时钟周期；批量时描述整批 |
| wave_chain、wave_dma2 | 实际链式方式及第二 DMA 编号，未分配为 -1 |
| wave_chain_links、wave_chain_underruns | 成功链接数、排队失败累计数；另须检查 error，不能单凭欠载计数为零断言连续 |
| wave_prefetch_ready、wave_prefetch_hits | 预构建完成及复用次数；批量时不是帧计数 |
| scope_acks、scope_nacks、scope_errors | 地址诊断统计，和有效载荷成功帧数不同 |
| confirmed、swap_type | MCUboot 当前镜像确认状态和交换类型 |
| ota_enabled、wifi_ipv4 | UDP 监听开关，当前 IPv4 或 none；监听开启不代表网络可达 |

0.15.0 链式批量模式中，PC、frames_sent 和载荷游标按批完成提交，
硬件可能已开始发送后续预构建内容；next_data 不是“此刻线上的字节”或下一物理帧的精确快照。
即使非批量模式，多次状态查询之间也可能发生变化。需要验证线上内容时必须使用实际采样。

## 5. SMP 报文和 USB 封装

### 5.1 SMP 头（8 字节）

所有多字节头字段为大端；其后紧跟一个 CBOR map，CBOR bytes 与文本必须区分。
当前客户端使用 SMP v2，版本编码为 1 放在 bit 3 起的位置，即首字节带 `0x08`。

| 偏移 | 长度 | 字段 |
| --- | --- | --- |
| 0 | 1 | 低 3 位 op：0=READ 请求、1=READ 回复、2=WRITE 请求、3=WRITE 回复；版本位另编码 |
| 1 | 1 | flags，当前发送 0 |
| 2 | 2 | CBOR 载荷字节数，不含 8 字节头 |
| 4 | 2 | group |
| 6 | 1 | seq，每次请求递增，255 后回到 0 |
| 7 | 1 | command ID |

现有客户端请求首字节是 READ=`08`、WRITE=`0A`。
响应核对低 3 位 op=request op+1、group、seq、command、flags=0 和实际长度。
响应的版本位不能误当作 op。一个连接只保留一个在途请求，seq 不是持久事务 ID，也不自动去重写操作。

### 5.2 USB 串行分行编码

设 P 为“8 字节 SMP 头＋CBOR”：

```text
CRC = CRC16/XMODEM(P)，多项式 0x1021，初值 0，无反射，无最终异或
body = BE16(len(P) + 2) || P || BE16(CRC)
首行 = 06 09 || Base64(body 的第一段) || 0A
续行 = 04 14 || Base64(body 的后续段) || 0A
```

前缀 `06 09` 和 `04 14` 是原始字节，不是十六进制文本；只有各段内容做 Base64。
现有发送器将 body 按最多 93 字节分段，每行最多 124 个 Base64 字符；每段独立编码。
接收端逐行识别前缀，首段取出 BE16 总长度，累计还原 P＋CRC，长度足够后校验 CRC。
对 P＋CRC 再计算同算法结果应为 0。长度前缀本身不参与 CRC。
忽略不属于 SMP 的 Shell 回显 / 提示符行，但不能并发发送 Shell 请求。
现有客户端重组上限 4096 字节，单条不完整行也限制为 4096 字节。

离线测试向量：读取镜像列表，group=1、command=0、seq=0、CBOR 空 map：

```text
P HEX: 08 00 00 01 00 01 00 00 A0
USB 字节表示: \x06\x09AAsIAAABAAEAAKCvAQ==\n
```

另一个离线向量：group=0x5343、command=0、seq=1，请求 `{id:1, off:0, len:2048}`：

```text
P HEX: 08 00 00 11 53 43 01 00 A3 62 69 64 01 63 6F 66 66 00 63 6C 65 6E 19 08 00
USB 字节表示: \x06\x09ABsIAAARU0MBAKNiaWQBY29mZgBjbGVuGQgAv+0=\n
```

这些向量由现有编码器生成，不是实板回复。CBOR map 键顺序可变，等价编码不要求字节完全相同。

### 5.3 UDP 和错误

UDP 每个数据报直接传 P，不加串行长度、Base64、串行 CRC 或 Shell 提示符。
设备监听 IPv4 UDP 1337；当前配置 MTU=1280，升级数据分块最高 1024 字节。
USB 升级分块最高 2048 字节，实际还要通过 group 0 command 6 的 buf_size 协商。

CBOR 回复可能包含通用 `rc`，或 SMP v2 的 `err: {group, rc}`。
成功可能省略 rc；任一非零都必须处理，group 错误不能套用通用码解释。

| 通用 rc | 名称 | 含义 |
| --- | --- | --- |
| 0 | EOK | 成功 |
| 2 | ENOMEM | 内存 / 编码空间不足 |
| 3 | EINVAL | 参数、编号、偏移或状态不符合此接口要求 |
| 4 | ETIMEOUT | 超时 |
| 6 | EBADSTATE | 状态不允许 |
| 7 | EMSGSIZE | 回复过大 |
| 8 | ENOTSUP | 不支持命令 |
| 10 | EBUSY | 正在执行互斥操作 |

完整标准组语义采用工作区 Zephyr 4.5 的 MCUmgr 实现；本文列出本项目使用的命令。
SMP 头／串行校验与错误规范的源码入口见文末。

## 6. 采集控制与数据读取

### 6.1 Shell 启动和时基

```text
signals capture start <rate> <samples> <immediate|rising|falling> <channel> <timeout_ms> <none|up|down>
signals capture scope <rate> <samples> <10|50> <rising|falling> <channel> <timeout_ms> <none|up|down>
signals capture stream <rate> <immediate|rising|falling> <channel> <timeout_ms> <none|up|down>
signals capture status
signals capture stop
```

| 参数 | 当前范围 |
| --- | --- |
| rate | Hz，固定档位 1000、2000、5000、10000、20000、50000、100000、200000、500000、1000000、2000000、5000000、10000000 |
| start samples | 4～65536，4 的倍数 |
| scope samples | 8～65536，4 的倍数，计算后的预触发点数须在 1～samples-1 |
| scope rate | 上述档位中不高于 1000000 |
| stream rate | 1000、2000、5000、10000、20000 |
| channel | 0～7；immediate 不使用边沿通道，建议仍传 0 |
| timeout_ms | 100～60000；不是连续记录总时长；等待触发和各模式完成超时逻辑见 capture.md |
| pull | 全部输入的内部偏置 none / up / down |

状态 capture 为 idle、prefill、armed、sampling、done、stopped 或 error。
scope 先 prefill，再 armed，触发后采满窗口变 done；普通单次完成后 done。
连续模式停止后为 stopped，仍可排空已完成块；没有一个可用 command 0 读取的完整单次结果。
主动中止普通单次不提供部分结果。新采集会改变 capture_id，覆盖旧结果；编号不是跨复位唯一 ID。

核心元数据为 capture_id、capture_mode（finite / scope / ring）、capture_error、
capture_samples、capture_bytes、capture_codec、capture_crc、capture_rate、capture_clock、
capture_div256、capture_cycles（固定 3）、capture_trigger、capture_trigger_channel、capture_pull。
scope 还返回 capture_pre_percent、capture_trigger_index；环形状态还含 produced / consumed / queued / overwritten 计数。
它们在 Shell 上均以 `capture_` 前缀输出。

实际采样周期不能只用请求 rate 反推，应计算：

```text
T = capture_div256 × capture_cycles / (capture_clock × 256) 秒
实际采样率 = 1 / T
预触发样本 i 的相对时间 = (i - capture_trigger_index) × T
pre_points = floor((samples × percent + 200) / 400) × 4
```

预触发点数按 4 点取整，界面使用返回的 trigger_index，不假定百分比恰好整除。
原始一个字节代表一个采样时刻，bit0=GP10 / CH0，…，bit7=GP17 / CH7。

### 6.2 编码与 CRC

- `raw8`：每样本一个字节；长度等于点数。
- `rle8`：每条 3 字节 `[value:u8, count:u16 little-endian]`，count 为 1～65535。
  展开点数必须等于目标点数；相同值超过 65535 时拆成多条。固件只在更短时选 RLE，否则 RAW。
- CRC 为解压后原始字节的 CRC32/IEEE，与 Python `zlib.crc32(raw)` 一致，按 unsigned 32-bit 比较。
  CRC 不覆盖 CBOR、压缩流或 Shell 元数据。测试向量 `123456789` 的 CRC32 为 `CBF43926`。
- 单次先拼接全部压缩字节再解码，SMP 分块可能切断 RLE 条目；连续模式每块独立编码和校验。

### 6.3 单次读取：group 0x5343（21315），command 0，READ

先用 Shell 等待 capture=done、capture_error=0，保存元数据，再分块读取。

| 方向 | CBOR 字段 | 约束 |
| --- | --- | --- |
| 请求 | id:u32 | 等于 capture_id |
| 请求 | off:u32 | **编码结果**的字节偏移，0 ≤ off < capture_bytes |
| 请求 | len:u32 | 1～2048，设备截短到结果末尾 |
| 成功回复 | id:u32、off:u32、data:bstr | 校验编号 / 偏移一致，data 非空且不超请求长度 |

活动采集期间返回 EBUSY；非 done、旧 id 或越界 off 返回 EINVAL。
直到累计 capture_bytes，解码并核对点数、CRC。结果仍保留时同 id/off 可重读；
换采集或复位后不可把剩余片段拼进旧结果。

### 6.4 连续读取：group 0x5343，command 1，READ

启动 stream 后用返回 capture_id，客户端初始化 `ack=0`。
请求严格包含 `{id:u32, ack:u32}`；**ack 是下一块想读取的序号，同时累计确认之前的块**，
不是上一块序号，也不是 SMP 头 seq。

| 回复字段 | 类型 | 含义 |
| --- | --- | --- |
| id | u32 | 采集编号 |
| seq | u32 | 本次返回或下一待读的块序号 |
| first | u64 | seq × 2048，采集开始后的绝对样本序号 |
| lost | u32 | seq - 请求 ack，已覆盖而跳过的块数 |
| overwritten | u32 | 板端覆盖的未确认块累计数，不能直接等同主机实际丢失 |
| data | bstr | 编码块；无完整块时为空；非空解码后固定 2048 点 |
| codec | tstr | raw8 / rle8，每块可以不同 |
| crc | u32 | 本块原始 2048 字节 CRC32；空块为 0 |
| clock、div256、rate | u32 | 实际时基参数和请求速率；每点周期为 div256×3/(clock×256) |
| state | tstr | armed / sampling / stopped / error |
| error | i32 | 采集 errno，0 无错；与 SMP rc 不同 |
| queued | u32 | 本次响应快照中可读完整块数，含返回块；0～62 |

接收算法：

1. 校验 SMP 匹配、id、seq ≥ ack、lost=seq-ack、first=seq×2048。
2. data 非空时要求 queued>0；解码、校验 2048 点和 CRC，检查时基与本次记录一致。
3. 若 lost>0，插入 lost×2048 个样本的**缺失区间**，不补成真实低电平。
   校验并保存本块后，才将 ack 设为 seq+1。
4. data 为空时应有 queued=0、lost=0。armed / sampling 时稍后再读；
   stopped / error 时排空结束，检查 error 并保留记录终止原因。
5. 超时或校验失败不得推进 ack。重复同 ack 时，块仍保留则返回相同块；
   若已经覆盖，会返回较新 seq 并说明 lost，这不是相同内容的重试保证。

固件只接受旧 ack（会定位到当前保留最旧块）或从当前 consumed 推进一块；
未来 ack、跳跃确认或错误 id 返回 EINVAL。新客户端可从 0 请求并接收明确的覆盖缺口。
一个采集只使用一个逻辑消费者，多个客户端会共同推进同一个 consumed。
环形区 64×2048 字节，两槽供 DMA 预留，至多保留 62 个完整待读块。
stop 后继续读到终止空块；最后不足 2048 点的尾部不作为完整块返回。
长期连续记录的序号当前为 u32，不承诺跨回绕恢复；需要在回绕前另起记录。

例如请求 ack=7，回复 seq=10、lost=3、first=20480，表示块 7、8、9 已不可读取；
缺失 6144 点，缺失时长=6144×T，成功处理块 10 后请求 ack=11。

## 7. MCUboot 管理和升级

| group / command | 操作 | 请求 / 使用的回复 |
| --- | --- | --- |
| 0 / 6 | READ | `{}` → buf_size 等传输参数 |
| 1 / 0 | READ | `{}` → images 列表，使用 slot、version、hash:bstr、active、confirmed 等字段 |
| 1 / 1 | WRITE | `{off, data:bstr}`；首块加 len、sha:bstr、image=0 → off |
| 1 / 0 | WRITE | `{hash:bstr, confirm:false}` 标记试启动；`{confirm:true}` 确认当前镜像 |
| 0 / 5 | WRITE | `{}` 请求复位，要求发送、采集和上传均已停止 |

现有升级顺序：

1. 停止发送与采集并确认；当前活动镜像应已 confirmed。
2. 读取签名 `.bin`，解析版本和 MCUboot 镜像摘要。UF2 不用于 SMP 上传。
3. 询问 buf_size；数据块取 min(USB 2048 或 UDP 1024, buf_size-128)。
   旧固件查询返回通用 ENOTSUP=8 时，现有工具回退 buf_size=1024。
4. 从 off=0 上传；第一块 sha 是**整个上传文件** SHA256，len 是文件总字节数。
   每块只按设备回复 off 推进，检查 offset < new_off ≤ 文件长度。
5. 读取 images，确认 secondary slot=1 的 hash 与本地 MCUboot 镜像摘要相同。
   该摘要是镜像头＋主体＋protected TLV 的 SHA256，不一定等于整个 `.bin` 文件 SHA256。
6. WRITE 1/0 标记 hash、confirm=false；WRITE 0/5 复位。
7. 关闭旧连接，重新发现设备；现有工具最多等 90 秒，核对 active hash 和 version。
8. 默认 WRITE 1/0 `{hash:目标摘要, confirm:true}`，再读回 confirmed；`--test-only` 保留未确认状态。

只有签名镜像可通过 MCUboot 验证，密钥和 Wi-Fi 密码不属于控制协议或发布文件。
设备上传门控在无活动 Flash 操作且上传静默约 30 秒后可释放；这不是整个升级事务已经成功。
上传中禁止启动发送 / 采集。失败后应先查状态和镜像槽，不能用 reset 掩盖未知状态。

## 8. 超时、重试和互斥

| 情况 | 客户端处理 |
| --- | --- |
| Shell 未收到提示符 | 停止追加请求，保留接收缓冲并等到边界；必要时重连、空命令同步，再查询状态 |
| add / run / send / mode 超时 | 不盲重发；add 会重复追加，run 会重新开始，mode 会清空配置；先回读判定实际结果 |
| 模式下载失败 | 不启动残表；查询是否仍运行，必要时显式 stop；重新 clear 后完整下载 |
| SMP 读取超时 | 在同一逻辑 id/off 或 id/ack 下重试；重新校验；串行流可能有迟到回复，seq 不匹配应丢弃 / 重新同步 |
| 升级分块超时 | 现有工具最多尝试 3 次同 off；核对返回 off，不将 SMP seq 当作写操作去重凭据 |
| EBUSY | 查输出、采集、升级状态；显式停止冲突任务后再操作，不主动抢占别的任务 |
| USB 断开 / 复位 | 丢弃未完成响应和旧采集拼接；重新 info/status；不要自动恢复输出 |
| 采集 CRC / 序号错误 | 不发布该块、不推进 ACK；报告错误；需要停止时只停采集 |
| 连续覆盖 | 按 lost / first 标记缺口，继续记录；不同于 DMA / PIO 硬件错误 |

现有 Shell 交互默认超时 10 秒，Wi-Fi 配置部分命令更长；SMP exchange 默认 8 秒。
这是工具策略，不是设备响应时间的硬保证。普通停止可等待长事务，链式停止可等待已排队后继。
关闭现有 GUI 的 Device 对象时，会停止它持有的活动连续采集并关闭文件；
独立运行的发送流程不因此停止。自写客户端须明确区分设备行为与客户端清理行为。

## 9. 实现入口与检查

| 文件 | 职责 |
| --- | --- |
| [firmware/src/main.c](../firmware/src/main.c) | info/status、重启、BOOTSEL、UDP 监听命令 |
| [firmware/src/generator.c](../firmware/src/generator.c) | 输出 / counter / program 命令与升级互斥 |
| [firmware/src/capture.c](../firmware/src/capture.c) | 采集 Shell、0x5343 两个 SMP READ handlers |
| [firmware/src/capture_codec.c](../firmware/src/capture_codec.c) | RAW / RLE 选择 |
| [desktop/signals_app/device.py](../desktop/signals_app/device.py) | 单 I/O worker 控制、下载回读和清理 |
| [desktop/signals_app/readback.py](../desktop/signals_app/readback.py) | 状态 / 指令表反向恢复编辑文档 |
| [tools/wifi_setup.py](../tools/wifi_setup.py) | Shell 收发、提示符、ANSI 处理 |
| [tools/update.py](../tools/update.py) | SMP 头、USB / UDP transport、CBOR、CRC、升级 |
| [tools/capture.py](../tools/capture.py) | 单次 / 连续读取、校验、缺口与文件格式 |
| [tools/program.py](../tools/program.py) | JSON 验证、wave option 打包和流程编译 |

标准 SMP 的本地依据为 `~/Zephyr/zephyr/include/zephyr/mgmt/mcumgr/mgmt/mgmt_defines.h`、
`include/zephyr/mgmt/mcumgr/smp/smp.h`、`subsys/mgmt/mcumgr/transport/src/serial_util.c`；
它们随工作区 Zephyr 版本变化。输出协议的所有 rate / option 位表维护在 outputs.md 和 outputs-extra.md，
本文不另复制一套，以免出现不一致。

不接设备的回归可运行：

```sh
~/Zephyr/.venv/bin/python -m unittest discover -s tools -p 'test_*.py'
```

该检查验证生产代码模型、客户端封装和解析，不代表 USB / OTA / 实际信号电气验收。
