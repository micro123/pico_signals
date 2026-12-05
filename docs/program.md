# MCU 协议流程程序

USB 连接、Shell 应答边界、SMP 和异常恢复的集中说明见 [设备控制与通信协议](communication.md)。

0.5.0 增加可从 USB 下载的指令表。PC 负责编辑、检查、下载和启动；MCU 保存程序并独立执行。
启动后 PC 程序关闭、USB 控制口撤销 DTR 都不影响流程。保持板子供电即可。
本版程序和协议配置保存在 RAM；断电或复位后清除，不自动恢复输出。

0.8.0 的流程工具还支持 PWM、STEP/DIR、编码器、I²S、Manchester、差分 Manchester、
NEC、RC5、WS2812 和 Modbus RTU。0.9.0 增加 I²C-write、1-Wire、CAN、LIN、DMX 和 DShot，
可忽略应答的模式同样使用 SEND/STEP 流程，不等待外部回复。每种协议的 JSON 参数、载荷含义和引脚见
[数字输出说明](outputs.md)。流程指令和独立运行方式相同。

0.10.0 增加 SENT、PS/2、Microwire、SMBus PEC、SBUS、CRSF、HDLC、JTAG/SWD，
见 [协议发送扩展](outputs-extra.md)。SENT 的 nibble 和 SBUS/CRSF 的通道值有范围限制，
示例用有限内循环、DATA 恢复初值、外循环实现持续加数，避免无界递增后越界停发。

## 下载和运行

主机工具接受 JSON，先完整检查文档，再停止旧输出并配置协议、载荷、计数规则和指令表。
上传后逐条回读比较，再让板端检查，通过后才启动。失败不会自动执行残缺程序。

```sh
# 下载并执行；命令成功后关闭 USB 口并退出
~/Zephyr/.venv/bin/python tools/program.py run examples/uart-counter-loop.json
# 只下载和检查，暂不执行
~/Zephyr/.venv/bin/python tools/program.py load examples/uart-counter-loop.json
# 查询当前位置、执行数与下一帧数据
~/Zephyr/.venv/bin/python tools/program.py status
# 重新连接后停止，保留配置和程序
~/Zephyr/.venv/bin/python tools/program.py stop
```

运行时先 stop，才能修改程序、协议参数、数据或计数规则。
`signals mode ...` 先停止并释放旧引脚，再切换协议，同时清除旧程序。
程序发送、镜像写入和管理复位互斥，升级前须停止。
当前下载通道为 USB；无线 SMP/UDP 仍只提供固件管理，没有协议流程下载入口。

## 指令和执行语义

最多 64 条指令，索引从 0 开始，执行到表末尾自然结束。
一个程序使用同一种已配置的协议、速率和固定帧长；0.7.0 起 UART TX 与 SPI 使用 PIO1 + DMA，
普通 I²C 数据事务使用 I2C0。完整载荷、自增减和指令语义保持不变。

| JSON 指令 | USB Shell 形式 | 行为 |
| --- | --- | --- |
| `{"op":"send"}` | `signals program add send` | 完整发送当前载荷，完成后继续；不自动推进计数字段 |
| `{"op":"wait","ms":100}` | `signals program add wait 100` | MCU 等待 0～60000 ms |
| `{"op":"step"}` | `signals program add step` | 按当前 counter 规则修改字段；正步长自增、负步长自减 |
| `{"op":"jump","target":0,"count":9}` | `signals program add jump 0 9` | 向索引 0 跳转 9 次，然后继续下一条；0 表示无条件跳转 |
| `{"op":"data","hex":"0055aaff"}` | `signals program add data 0055aaff` | 替换当前载荷；字节数必须等于初始配置帧长，保留 counter 规则 |

`STEP` 要求先配置 counter；字段边界和大小端规则与普通循环一致。
程序模式通过显式 STEP 控制变化时机；普通 `signals uart/spi/i2c loop` 仍在成功发送后自动推进。
正常协议事务失败会立即停止程序，不执行其后的 STEP。

例如 SEND → STEP → WAIT 100 → JUMP 0,9 共发送 **10 帧**，执行 10 次 STEP 后结束。
改为 JUMP 0,0 则持续循环。多条有限 JUMP 各自计数，内层耗尽后在外层再次进入时重新计数。
`program run` 每次从索引 0 开始，并重置跳转计数和执行统计，载荷保留停止时的值。
需要重跑时从初始值开始，可将 DATA 放在索引 0，并将循环跳转目标设在它之后。

0.14.0 移除了每条指令固定约 1 ms 的等待。SEND / STEP / DATA / JUMP 和 WAIT 0
不插入固定延时；显式 WAIT 仍以毫秒为单位等待，并可被停止命令打断。
只有连续执行 256 条无发送、无正等待的指令时，才让出约 100 µs，保持空循环可控制。

PIO wave 使用两个波形缓冲：发送当前帧时，以独立的 PC / 跳转计数 / 载荷预览下一次 SEND 并构建备用缓冲。
预览不改变实时状态，不跨越正 WAIT；当前帧成功后才按原流程实际执行 STEP / DATA / JUMP。
有限循环和溢出报错语义保持；非链式路径停止会丢弃未发送的预构建帧。
DMA 和 PIO 帧尾 IRQ 分别报告搬运及线上完成，发送线程通过事件唤醒，不再每 1 ms 轮询 wave 完成。

0.15.0 为 I²C-write 默认启用硬件链式发送，使用两个 DMA 通道轮流向同一个 PIO FIFO 供数，
帧边界用不阻塞的 IRQ 标记，接续帧无需等待 CPU 重装。正 WAIT 和流程末尾会断开链；
CPU 未能及时供给下一帧时报告欠载，不会静默重复旧缓冲。其他协议保持 0.14.0 的 CPU 交接路径。

简单 SEND → [STEP] → JUMP 0 循环及无间隔普通 loop 会在现有缓冲中批量预构建。
每批最多 16 帧，目标时长不超过约 16 ms；单帧本身较长时一批只有一帧，有限 JUMP 的剩余次数也限制批量。
复杂 DATA / 嵌套流程保持逐帧预构建。批内保留每帧 START / STOP 和独立载荷，不把多帧合成一个 I²C 事务。

链式模式停止会排空当前批和已经排入硬件的一批后继，不截断事务；
当前 50 kHz / 4 字节配置每批 16 帧，理论两批合计约 31.1 ms。长单帧仍可能需要等待至多两帧。
为匹配已发出的内容，必要的中间 STEP / DATA / JUMP 也会执行。尚未排入 DMA 的预构建结果丢弃。
停止命令返回后帧数保持不变。有限程序不会多排一帧，仍严格遵循配置次数。

实时帧数、PC 和载荷游标按批次完成提交，查询可能落后于已经开始输出的预构建内容；
这些字段用于观察程序进度，不能作为当前线上字节或下一物理帧的精确快照。

停止后可用 `signals wave chain off` 回到原交接方式，`signals wave chain on` 开启链式方式；
开关在本次启动期间保留，开启要求当前已配置 I²C-write 且分配到第二个 DMA。
DMA 不足时自动使用单通道路径，状态的 `wave_chain` 表示实际方式。

跨帧仍保留协议规定的 STOP / 总线空闲、帧标记和命令执行周期；不保证任意负载下 CPU 均能持续供数。
本版没有条件比较、外部事件等待、
协议模式在程序内切换或 PIO 指令下载。UART / SPI 原有外设传输等待与 Modbus 静默期保持各自实现。

## JSON 示例

[UART 自增示例](../examples/uart-counter-loop.json)：

```json
{
  "protocol": "uart",
  "config": {"baud": 115200},
  "data": "0000aa55",
  "counter": {"offset": 0, "width": 2, "order": "le", "step": 1},
  "steps": [
    {"op": "send"},
    {"op": "step"},
    {"op": "wait", "ms": 100},
    {"op": "jump", "target": 0, "count": 0}
  ]
}
```

第一帧 `00 00 AA 55`，下一帧 `01 00 AA 55`，依次递增。
把 step 改为 -1 可递减。SPI 使用 `"protocol":"spi"` 和 `"config":{"hz":100000,"mode":0}`。
可直接使用 [SPI 自增示例](../examples/spi-counter-loop.json)，同样下载后关闭 PC 工具继续运行。
硬件 I²C 使用 `"protocol":"i2c"` 和 `"config":{"hz":100000,"address":80}`，
JSON 地址为十进制 80，即 0x50；需外部上拉和真实从设备 ACK。

## 无从设备的 I²C 示波器诊断

另有 [地址诊断示例](../examples/i2c-address-loop.json)：

```sh
~/Zephyr/.venv/bin/python tools/program.py run examples/i2c-address-loop.json
```

0.6.0 起该模式使用低速开漏 PIO1 + DMA 地址后端：GP0 SDA、GP1 SCL、GP2 触发标记，
目标时钟 5 kHz，内部弱上拉，流程为 SEND → WAIT 10 → JUMP 0,0。
每次 SEND 只发 0x50 写地址，真实采样 ACK；无目标时 NACK 计数增加而继续。
总线错误仍停发，不伪造应答，不发送完整载荷，因此不支持 DATA/STEP。
设置后端时工具会短暂启动现有 scope 命令，立即停止，随后下载并运行程序。
一次 SEND 内的触发、START、位时钟、真实 ACK 采样和 STOP 由 PIO 完成；
流程 WAIT/JUMP 和多次 SEND 之间的间隔仍由 MCU 毫秒级调度，并未迁入 PIO。

## 状态与原生命令

`signals program status` 返回当前协议统计和：

- `program=empty/ready/running/done/stopped/error`：空表、已下载、运行、自然结束、显式停止或事务失败。
- `program_steps`：表长度。
- `program_pc`：下一条指令索引；当前事务执行期间已指向其后继指令。
- `program_executed`：本次运行已取出的指令数，包括 WAIT、JUMP、DATA 和 STEP。
- `next_data`：当前载荷；程序运行时可能继续变化。

原生 Shell 可直接使用，无需 Python 工具：

```text
signals mode uart
signals uart config 115200 8 N 1
signals uart data 0000aa55
signals counter set 0 2 le 1
signals program clear
signals program add send
signals program add step
signals program add wait 100
signals program add jump 0 0
signals program list
signals program check
signals program run
```

run 会自动启用独立运行策略，不需要另发 standalone on。clear/add/check/run 在发送或升级期间拒绝执行。
list/status 可在运行时查询；stop 等当前完整事务及链式模式已排队后继完成，再返回停止状态。
停止后可重新下载；不要求保留终端或 PC 进程。
