# 固定引脚、多协议与载荷计数

0.5.0 可把发送、等待、字段加减和跳转组成指令表，通过 USB 下载后由 MCU 独立执行，
详见 [MCU 协议流程程序](program.md)。下文的普通 send/loop 命令继续保留。

0.4.0 在原有 UART TX 上增加 SPI 主机、I²C 主机写入和载荷自增/自减。
所有模式复用同一组引脚，一次只运行一个协议，使用 3.3 V 逻辑：

| 模式 | GP0 | GP1 | GP2 | GP3 |
| --- | --- | --- | --- | --- |
| UART | TX | 释放 | 释放 | 释放 |
| SPI 主机 | MISO，输入 | CS，低有效 | SCK | MOSI |
| I²C 主机 | SDA | SCL | 释放 | 释放 |

模式不是并行通道：SPI 的 CS、时钟和数据由同一次硬件传输配合产生，
I²C 的 SDA、SCL 由同一个硬件控制器管理，不用独立线程逐根翻转。
UART1 GP8/GP9 日志、USB 控制和板载 Wi-Fi 保持独立。

## 模式选择

```text
signals mode spi
signals mode i2c
signals mode uart
signals mode none
```

`mode` 等当前事务完整结束、停止循环、释放 GP0～GP3，再选中新模式；
随后必须执行新模式 config 和 data。模式切换会清除载荷、SPI RX 结果和计数规则，
防止上一协议的数据被下一协议误发。`none` 停止并释放全部协议引脚。
驱动延后到首次配置时初始化，不在上电时占用协议引脚。

从 mode none 开始也可直接使用某协议的 config 命令认领引脚。
一旦已选择其他模式，跨协议 config/data/send 会拒绝，必须显式切换 mode。
同模式重新配置要求先 stop。各协议的 stop/release/status 都作用于当前唯一发生器，
release 释放全部引脚、清除配置、载荷与计数规则。

## SPI

```text
signals mode spi
signals spi config 100000 0
signals spi data 0055aaff
signals spi send
signals spi status
signals spi rx
signals spi loop 100
signals spi stop
```

`config <频率Hz> <模式0..3>` 支持请求 10 kHz～8 MHz、8 位、MSB 优先，
CS 固定低有效。模式编号对应 CPOL/CPHA：0=0/0，1=0/1，2=1/0，3=1/1。
一个 1～256 字节载荷对应一次完整事务，CS 在整个载荷期间保持有效，事务后撤销。
0.7.0 起 SPI 使用 PIO1 + 双路 DMA，替换原 PL022 SPI0 后端，命令、引脚、载荷和计数规则不变。
PIO 以每位 5 个时钟周期执行四种模式；TX DMA 发送、RX DMA 接收，最后的 SCK 归空闲、
CS 撤销后报告完成。检测 FIFO 饥饿/阻塞或 DMA 错误会停发，不累计成功帧。
状态为 `backend=pio-spi`，另显示 `serial_pio=1`、`serial_sm`、`tx_dma`、`rx_dma`。
stop 保留当前模式配置；重新 config、release 或 mode 切换归还 SM、指令空间和 DMA 通道。
loop 参数是事务结束后再等待的毫秒数，0～60000，不能视为精密起始周期。
该频率范围是参数边界，具体输出频率和高速连续性仍需逐档测量。

MISO 同时采样，`spi rx` 返回最近一次成功事务的接收字节，
`rx_bytes` 与本次载荷长度相等。没有连接从设备时 MISO 值不具备意义，
不能将采到的 00/FF 当成从设备正常应答。当前不提供从机模式、LSB 优先、可变字长或多路 CS。

示波器检查模式 0 的示例：CS 接 GP1，SCK 接 GP2，MOSI 接 GP3，共地；
UART 解码应切换为 SPI 解码、100 kHz、8 位、MSB 优先、CS 低有效。
MOSI 每个事务应解码为 `00 55 AA FF`。

## I²C

```text
signals mode i2c
signals i2c config 100000 50
signals i2c data 001122
signals i2c send
signals i2c status
```

`config <100000|400000 Hz> <7位地址十六进制>`，地址范围 08～77；示例 `50` 表示 0x50，
不是左移后的总线地址字节。一次 send 发 START、地址+写方向、1～256 字节载荷和 STOP，
所有地址和数据阶段必须收到 ACK 才计为成功。读、重复 START、组合事务和从机模式暂未提供。

SDA/SCL 由硬件按开漏协议驱动，板级配置默认不启用内部上拉。
必须使用外部上拉到 3.3 V 并连接真实从设备；未接从设备通常在地址阶段 NACK，
不能要求硬件忽略 ACK 继续发送完整载荷。
事务超时配置为 100 ms；失败会停止循环、保留驱动错误、不增加成功计数，也不更新载荷计数器。
不将每个驱动错误都解释为 NACK，错误也可能来自总线忙或超时。
尚未接线测试 I²C ACK、地址、数据及电气时序。

### 仅接示波器的地址探测

0.4.1 增加可显式开关的内部弱上拉，保持 I²C 开漏复用功能：

```text
signals mode i2c
signals i2c config 100000 50
signals i2c pullups on
signals i2c data 0055aaff
signals i2c send
signals i2c status
```

`status` 返回 SDA/SCL 当前输入电平与 `internal_pullups=on/off`。
只能在已配置 I²C 且停止发送/升级时修改；重新 config、release、mode 切换或重启会关闭它。
内部弱上拉仅供短线示波器检查，不代表 100 kHz 上升时间符合规范，不替代真实总线的外部上拉。
也不要从软件读到高电平推断电气波形合格。

无从设备时，预期只出现 START、地址字节和 NACK，再结束事务，完整数据不会发送。
7 位地址 0x50 加写方向在线上编码为 0xA0；示波器若显示 7 位地址，应为 `0x50 W`，
若按原始 8 位显示则是 `A0`。第 9 个 SCL 周期 SDA 释放为高是 NACK，后面应有 STOP。
驱动错误本身不能单独证明 NACK，需要示波器确认地址和第 9 位。

为了重复捕获，可用主机工具在每次失败后重新发起单次事务；固件的正常 loop 仍保持遇错停止：

```sh
~/Zephyr/.venv/bin/python tools/probe_i2c.py --address 50 --hz 100000 \
    --data 0055aaff --internal-pullups --interval 0.5
```

`--interval` 是结果回读后再等待的秒数，不是精密帧周期；`--count 3` 可只试三次。
工具在开始前检查两根线均为空闲高电平，分别记录尝试和成功，不把失败算成 ACK。
Ctrl-C/SIGTERM 会停止并释放引脚；无穷探测会保持控制口打开。
若之后接入真实从设备，应先停止探测，确认型号/地址及载荷含义再测试，避免示例数据写入设备寄存器。

## 无外部电阻时的低速捕获

0.4.2 增加专用地址诊断模式，0.6.0 将原 GPIO 软件序列迁移为 PIO1 + DMA。
正常的硬件 I2C0 数据事务保持独立：

```text
signals mode i2c
signals i2c config 100000 50
signals i2c pullups on
signals i2c scope 5000 10
signals i2c status
signals i2c stop
```

`scope <请求频率2000..20000 Hz> <事务后间隔5..1000 ms>` 在板端重复地址阶段。
GP0 SDA、GP1 SCL 通过 PIO 方向位实现开漏，只拉低/释放；每次释放 SCL 后 PIO 等待实际高电平。
整次事务有 20 ms 超时，卡住后停止 DMA、清除 PIO 的等待并释放线路，避免无限等待。
它发送真实地址+写方向，释放 SDA 读取 ACK/NACK，
不伪造 ACK、不发送载荷。NACK 后仍继续下一次诊断；总线忙/超时等其他错误会停发。
参数频率用于计算 4 MHz PIO 时钟下的半周期，按最接近的 PIO 周期取整；
释放 SCL 后等待实际升高可能延长事务。实际频率和上升时间需测量。
它不具备多主机仲裁能力，只用于当前无从设备、短线示波器检查。

GP2 是 3.3 V 推挽触发标记，START 前约 1 ms 置高，STOP/失败后置低；
GP3 不参与。没有额外通道时可在 SCL 下降沿触发，有第三通道时用 GP2 上升沿。
可先用约 500 µs/div、1.65 V 边沿触发、20% 预触发、DC 耦合、1 MΩ 输入和 ×10 探头，
同时保持探头衰减设置与示波器一致。示波器 I²C 解码无需另设固定波特率。
预期地址是 `0x50 W`，原始字节 `A0`；第九位 SDA 高为 NACK，随后 STOP。

状态中的 `backend=pio-address-scope`、`scope_hz` 区分诊断与硬件发送；
`scope_nacks`、`scope_acks` 和 `scope_errors` 单独统计。
`scope_pio=1`、`scope_sm` 和 `scope_dma` 显示实际资源分配。PIO0 保留给 Wi-Fi。
诊断不增加成功数据帧/字节数，不推进载荷计数器。
stop 后仍保留诊断引脚配置；重新执行 I²C config 恢复硬件后端并释放 GP2，
再按需要启用内部上拉。release/mode none 释放全部协议引脚。
重新 config 或 release/mode 切换也会归还 PIO 状态机、4 条指令空间和 DMA 通道。
一次地址诊断预先生成 56 个 DMA 命令字，由 PIO 执行；CPU 不在位时钟间供数。
PIO 采样实际地址位与 ACK，读回地址不匹配会报错，而不是算作成功 NACK。
NACK 才继续重复；该模式仍只做地址诊断，不具备多主机仲裁或完整数据事务。

保持 USB 打开的工具示例：

```sh
~/Zephyr/.venv/bin/python tools/run_output.py i2c-scope --address 50 \
    --scope-hz 5000 --gap-ms 10 --internal-pullups
```

板端重复间隔不再受 PC 每次发命令和状态轮询影响；主机工具每 2 s 查询健康状态。
上述默认模式下 USB DTR 撤销、Ctrl-C 或 SIGTERM 会在本次地址诊断结束后停止。
这项诊断仍不能证明内部弱上拉的上升时间满足正式 I²C 规范。

## 数据自增/自减

先配置协议和初始载荷，再指定其中一个连续字段：

```text
signals spi data 0000aa55
signals counter set 0 2 le 1
signals spi loop 100
signals counter status
```

命令形式为 `signals counter set <起始字节偏移> <长度1..4> <le|be> <带符号步长>`。
偏移从 0 开始，字段必须完整位于当前载荷中，步长是非零 int32。
初始值直接取载荷字段；每成功发完一个事务后更新，第一次发出的仍是初始载荷。
字段按其位宽做模运算，超出最大值回到 0，低于 0 回到最大值，其余字节保持不变。

| 初始载荷与规则 | 依次发送 |
| --- | --- |
| `0000aa55`，`set 0 2 le 1` | `0000aa55`、`0100aa55`、`0200aa55`… |
| `0000aa55`，`set 0 2 be 1` | `0000aa55`、`0001aa55`、`0002aa55`… |
| `0000aa55`，`set 0 2 le -1` | `0000aa55`、`ffffaa55`、`feffaa55`… |

`signals counter status` 中 `next` 和 `next_data` 表示下一帧，
正在循环时它们可能继续变化。`signals counter off` 停用更新，保留当时的载荷。
修改规则和关闭计数都要求先 stop；重新执行协议 data 命令会关闭旧计数规则。
UART 计数仅支持 8 数据位，避免 7 位字段溢出后出现静默截断。

## 状态与升级

`attempts` 累计已开始事务，`frames_sent`/`bytes_sent` 仅累计成功完整事务，
跨模式累计到重启为止。异步 send 返回 accepted，实际结果必须查询 status。
事务失败会停发并保留 `error`，下一次成功启动清除旧错误。
默认 USB DTR 撤销后等当前事务结束再停止；若使用 PC 工具启用循环，工具继续保持控制口打开。

0.4.4 起支持独立运行：在启动前执行 `signals standalone on`，然后使用原有 loop/scope 命令。
板端循环忽略 DTR 断开，主机可以关闭程序；错误停止、显式 stop、mode none 和升级互斥规则仍有效。
重连后可查询 `standalone=on` 和运行计数并停止。`signals standalone off` 恢复默认策略，
两种设置都要求先停止，不能在升级期间修改。该策略跨 mode 切换保留，复位后关闭；
协议配置和载荷不保存，上电仍为空闲。

升级互斥沿用 UART 规则，覆盖所有协议：发送时拒绝镜像写和 SMP 复位，
升级上传期间拒绝新配置、模式切换、载荷和计数规则修改。只在可信局域网使用当前 OTA 管理入口。

## 检查工具与证据范围

```sh
~/Zephyr/.venv/bin/python tools/check_protocols.py
```

脚本会驱动 GP0～GP3，检查 SPI 四种模式、参数边界、最长帧和 RX 长度、
模式所有权、运行时停止切换、镜像写互斥，以及各字段宽度/端序的进位、借位和回绕。
I²C 只检查配置，不发起总线事务；最后切换为 none 并释放引脚。
软件状态和硬件驱动完成不替代示波器解码，也不替代 I²C 从设备应答验收。

保持循环运行的主机工具：

```sh
~/Zephyr/.venv/bin/python tools/run_output.py spi --hz 100000 --spi-mode 0 \
    --data 0000aa55 --gap-ms 100 --counter-offset 0 --counter-width 2 \
    --counter-order le --counter-step 1
```

该工具保持 USB DTR，避免命令执行后关闭控制口而立即停止循环。
Ctrl-C 或 SIGTERM 等当前事务完成并切换 mode none；进程信息保存在受忽略的
`local/generator-session.json`，同一时间只允许一个工具占用 CDC。

工具加 `--standalone` 后配置并检查运行状态，关闭控制口后直接退出；成功路径不发送停止命令，
中途失败仍会尝试停止并释放。该模式不创建保持进程或周期状态文件。例如：

```sh
~/Zephyr/.venv/bin/python tools/run_output.py i2c-scope --address 50 \
    --scope-hz 5000 --gap-ms 10 --internal-pullups --standalone
```

重新连接执行 `signals i2c stop` 保留配置，或 `signals mode none` 释放全部协议引脚。

## 0.4.0 验证记录

- 已通过 USB 从 0.3.0 在线安装到 0.4.0，检查备用槽/active 哈希、版本并确认；
  538,759 B 签名包上传 11.19 s、47.0 KiB/s、264 次请求、0 重试，重启重连另用 17.76 s。
- `check_protocols.py` 实板通过：SPI 模式 0～3、10 kHz/8 MHz 参数端点、256 字节事务、
  RX 长度、连续多次改配置后发送、跨模式命令拒绝、发送中切换模式并清除旧载荷，
  以及 SPI 运行时上传/擦除/复位互斥。
- UART 字段计数的 1～4 字节、大小端、正负步长、进位、借位和 32 位回绕通过 next_data 回读检查；
  SPI 的两字节小端递减同样通过，计数区域之外字节保持原样。
  停用规则后数据不再变化；重新 data 或切换模式清除旧规则；UART 7 位模式拒绝启用规则。
- I²C 只检查 100/400 kHz、7 位地址参数、载荷和计数规则配置，没有执行事务，未声称 ACK/数据成功。
- 原有 UART 实板回归通过：参数边界、单发计数、循环停止、最长慢帧排空、7 位载荷拒绝、
  USB 断开停止与升级互斥，记录在 `build/uart-regression-0.4.0.txt`。
- 测试结束后为 mode none。原始记录在本地 `build/protocols-smoke.txt`、`build/usb-upgrade-0.4.0.txt`。

0.4.0 应用 Flash 使用 538,608 B、RAM 使用 161,088 B，工厂 UF2 为 1,140,736 B。
UART 先前已有用户示波器解码确认；本版 SPI 多线时序和动态载荷尚需用户示波器检查。

## 0.4.1 无从设备检查

已通过 USB 安装并确认 0.4.1，签名包 539,204 B 上传 11.29 s、46.6 KiB/s、264 次请求、
0 重试，重启重连 17.85 s。新增内部弱上拉开关、线电平回读和地址探测主机工具。

在用户仅连接示波器、无外部上拉或从设备的条件下检查：

- 初次无内部上拉时 SDA/SCL 读为低；开启后两根均读为高。开关、重新 config、
  跨模式后重新配置的上拉状态符合预期；不在 I²C 配置下不能修改上拉。
- 100 kHz、地址 0x50 的三次尝试均返回驱动错误 -5，固件 loop 每次失败后停止，
  成功帧/字节数不增加，载荷计数器和 `next_data` 不变化，结束后两根线仍读为高。
- 有限三次主机探测出现驱动错误 -116；随后持续探测回读 -5，均无成功事务。
  不仅凭这些错误码判断线路 NACK，也未证明完整数据、ACK 或上升时间合格，
  地址与第 9 个时钟的 NACK 需用户示波器确认。

原始记录保存在本地 `build/i2c-no-target-check.txt`、`build/i2c-probe-finite.txt`、
`build/i2c-scope-output.log`、`build/usb-upgrade-0.4.1.txt`。应用 Flash 539,052 B、RAM 161,088 B。

## 0.4.2 捕获改进记录

用户随后报告 100 kHz、弱上拉条件下难以捕获波形；原主机探测每次只发短地址阶段，
USB 命令和等待导致重复很稀疏。内部弱上拉与探头负载可能影响上升沿，尚无仪器测量可确定其贡献。
另观察到一次无目标条件下的驱动成功计数，进一步说明驱动结果不等于可靠线路验收。
因此此前用户的正面反馈只保留为当时的观察，不扩展为 I²C 电气质量验收。

安装 0.4.2 后，地址诊断改为板端开漏 GPIO 软件序列，5 kHz 请求、每次结束后等 10 ms，
加入 GP2 触发标记。原有硬件 I²C 数据发送仍使用原驱动，未宣称其电气问题已修复。
实板 `check_i2c_scope.py` 检查 NACK 重复累计、完整数据/载荷计数不变、
运行时改配置/升级拒绝、停止后计数稳定、DTR 撤销停止，以及重新配置恢复硬件后端。
恢复后的硬件尝试在无目标条件下返回超时，检查使用状态轮询等待异步完成。

主机原生总线模型编译了实际 `i2c_scope.c`，检查 A0 位序、START/STOP、
真实 ACK/NACK 采样、触发提前 1 ms 和线卡低的有界清理，连同原协议工具共 12 项回归通过。
这是序列逻辑检查，不能作为实板频率、上升时间或示波器解码证据。

升级包 540,707 B，USB 上传 11.33 s、265 次请求、0 重试，重启重连 17.67 s；
active 0.4.2 已回读确认。Flash 540,556 B、RAM 161,112 B。
实板记录为 `build/i2c-scope-check.txt`；持续会话记录为 `build/i2c-low-speed-output.log`，
最新诊断状态保存在受忽略的 `local/generator-status.json`。

持续检查还发现原有心跳在一次 CYW43 GPIO 错误后直接退出，0.4.3 改为记录限频告警、
500 ms 后重试，成功时才增加心跳计数。`led_error` 仍保留最近一次结果，不掩盖错误。
此修复不代表已经定位无线 GPIO 瞬态错误的根因；需通过持续状态回读观察恢复。
