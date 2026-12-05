# 固定 8 路数字采集

独立客户端的 USB / SMP 封装、完整采集字段及 ACK / 重试规则见 [设备控制与通信协议](communication.md)。

0.13.0 支持 128 KiB 环形连续覆盖记录，以及 10% / 50% 预触发单次窗口；不提供协议解码。
PIO2 使用一个状态机，DMA 将 GP10～GP17 同时采样；PIO1 的 GP0～GP3 输出继续运行。
连续与预触发模式使用两个 DMA 通道，普通单次模式使用一个；采集模式互斥。

## 引脚与电平

| 通道 | GPIO | 排针物理脚 |
| --- | --- | --- |
| CH0 | GP10 | 14 |
| CH1 | GP11 | 15 |
| CH2 | GP12 | 16 |
| CH3 | GP13 | 17 |
| CH4 | GP14 | 19 |
| CH5 | GP15 | 20 |
| CH6 | GP16 | 21 |
| CH7 | GP17 | 22 |

输入范围按 0～3.3 V 数字电平使用，与目标共地。不带电平转换或外部保护前端。
GP8 / GP9 仍保留日志串口，GP0～GP3 保留输出。
可以选择全部采集输入的内部弱上拉、弱下拉或无上下拉。采集不主动驱动这些引脚。
停止后保留输入和所选偏置；复位后恢复默认。

## 环形连续记录（GUI 默认）

```text
PIO 持续采样 → DMA A / B 硬件交替 → 128 KiB 环形缓冲
                                      ↓
                      USB 分块读取 / 校验 → 文件追加 / 滚动显示
```

- 环形区为 64 × 2048 字节，总计 131072 字节，固定 8 路，每点一个字节。
- DMA A / B 使用 CHAIN_TO 硬件触发下一通道。完成中断只负责把空闲通道重新指向后续空槽，
  不靠工作线程停止再启动采集。PIO 以同一时基持续执行，不在块边界重新触发。
- 两个槽为 DMA 预留，最多同时保留 62 个完整待读块。缓冲满时覆盖最旧的未读块，
  不停止或重新启动采样。主机暂停后再次读取会跳到尚未覆盖的最旧完整块。
- 主机通过累计 ACK 推进读取位置；块还保留时，重复 ACK 返回同一块。若已覆盖，响应使用
  `lost` 明确返回相对请求 ACK 跳过的块数，块起始位置仍是采集启动以来的绝对样本编号。
- 板端 `capture_overwritten_blocks` 统计被覆盖的未确认块；它可能包括已收到但 ACK 尚未到达的块，
  因此主机按实际相邻块序号统计丢失，不能直接用这个板端计数计算死区。
- 未开启 PC 接收或 PC 长时间卡顿时，MCU 继续采样并覆盖旧数据。界面“死区”表示未能保存的缺失时段，
  时长由缺失点数 × 实际采样周期计算；它不表示 MCU 为等待主机暂停过采样。
- 每块独立 RLE8 / RAW8 编码、原始 CRC32，响应含采集 ID、块序号、绝对起始样本、实际时基和错误。
  FIFO RXSTALL / DMA 错误仍结束本段记录，保留此前完整块；缓冲满不属于这类故障。
- 正常停止会丢弃不足 2048 点的末尾，再读完所有已完成块并关闭文件；不会返回末尾不完整块。
  触发等待超时也结束记录，输出继续。连续模式不保存触发前历史；预触发用于下述单次模式。
- PC 接收在单独 I/O 线程执行，显示按约 10 Hz 更新，只保留最近 65536 点，横轴含流起始样本偏移。
  已接收的数据持续追加到磁盘，不随显示窗口滚出而删除；覆盖缺口单独保留并统计。
- 默认 10 kS/s，连续模式开放 1、2、5、10、20 kS/s 五档；高采样率仍用于单次采集。
  20 kS/s 已做 30 秒密集 RAW 输入实测；更高档位的主机吞吐不足，仍仅用于单次采集。
  降低采样率或增加缓冲不能代替吞吐验证。

缓冲总量相当于 10 kS/s 的 13.1072 秒、20 kS/s 的 6.5536 秒、100 kS/s 的 1.31072 秒原始数据。
实际无丢块停顿余量还要扣除 DMA 预留槽和已有积压。超过余量后采样继续，早期数据丢失并报告缺口。

### 连续记录文件

新 `.sigstream` 使用 `SIGSTRM\x02` 魔数（仍可读旧 `\x01` 文件），后接多条 `length:uint32 little endian + CBOR` 帧。
每个 `block` 帧包含元数据、RLE8 / RAW8 载荷和可选 `gap={first,samples}`，将缺口与后继数据一次提交。
结束 `end` 帧包含停止状态、错误、时间轴总点数、实际接收点数、缺失点数及缺口段数。
文件逐块写入并 flush；不代表断电后已经持久化到介质。禁止覆盖已存在的同名文件。
PC 进程异常退出时，已写完整帧仍可加载；不完整尾帧忽略，文件状态显示 `interrupted`。
CRC 错误、时基变化或未说明的块跳跃会拒绝加载。已声明的覆盖缺口在时间轴上留空并标红，
游标落入其中显示“缺失区间”。快照包含 `capture_gaps`，不将缺失部分显示为低电平。
`Record.unpack()` 的缺口位置是零占位，使用者必须同时使用 `Record.mask`；`Record.value()` 在缺口返回 `None`。

GUI“打开记录”同时支持 `.sigcap` 与 `.sigstream`。打开连续文件会校验整个文件，显示最近 65536 点；
更早的原始数据仍在文件中，当前界面尚不提供任意历史区间浏览。
“保存 .sigcap”保存当前显示窗口的快照，完整连续文件以 `.sigstream` 为准。

```sh
# 连续记录 30 秒，文件必须尚不存在
.venv/bin/python tools/capture.py --rate 10000 --seconds 30 --pull down stream capture.sigstream
```

`signals capture stream <rate> <immediate|rising|falling> <channel> <timeout ms> <none|up|down>`
启动板端环形采集。SMP 组 `0x5343` 命令 1 使用 `{id, ack}` 持续读取；命令 0 保留单次记录读取。
Shell 状态含 `capture_mode=ring`、`capture_ring_bytes`、`capture_block`、`capture_produced`、
`capture_consumed`、`capture_queued`、`capture_overwritten_blocks` 和两个 DMA 通道编号。

## 10% / 50% 预触发单次窗口

GUI 选择“单次 / 预触发采集”，设置上升沿或下降沿，再选择预触发 10% 或 50%。
预触发开放 1 kS/s～1 MS/s 的十个固定档位；普通无预触发单次采集仍可到 10 MS/s。
10 MS/s 大窗口曾因调度延迟覆盖所需历史而报错，当前不开放该预触发档位。
先以同一 PIO + DMA 时基循环采样，填满所需历史后才接受有效边沿；触发前的过早边沿忽略。
触发后收齐剩余点数，停止并截取恰好设置点数的窗口，结果通过原单次接口读取。
连续覆盖模式与预触发单次模式互斥，预触发不会改变连续模式的覆盖策略。

- 百分比以完整窗口点数计算，触发前点数四舍五入到 4 的倍数，前后至少各 4 点。
  65536 点时，50% 为前 32768 / 后 32768 点，10% 为前 6552 / 后 58984 点。
- `capture_trigger_index` 是触发后第一个目标电平样本在结果中的索引。GUI 的 `T=0` 对准该点，
  负时间是触发前历史，正时间是触发后数据；文件保存比例、索引与硬件实际时基。
- MCU 扫描完成的 DMA 块，在原始样本中定位指定通道的边沿，可跨 DMA 块边界识别。
  触发定位分辨率为一个采样周期，仍有 GPIO 输入同步延迟；不是模拟电压门限或协议触发。
- 触发等待超时从历史填满后按样本数计时。完成块扫描和冻结有最多一块及任务调度的报告延迟，
  但窗口按样本位置截取，不把这段软件延迟加入波形。低速一块需 2048 / 采样率秒。
- 若实际 PIO / DMA 故障或调度不足导致所需窗口已被覆盖，报错，不发布伪造完整窗口。
- 没有自动重复触发。一次窗口完成后重新开始另一窗口，其间存在重装和传输时间。

```sh
.venv/bin/python tools/capture.py --rate 1000000 --samples 65536 \
  --trigger rising --channel 0 --pretrigger 50 --pull down run scope.sigcap
```

Shell：`signals capture scope <rate> <samples> <10|50> <rising|falling> <channel> <timeout ms> <pull>`。
状态依次为 `prefill` → `armed` → `sampling` → `done`，并返回 `capture_pre_percent` 和 `capture_trigger_index`。

## 高速单次采集

这是**有限长度单次采集**：设置采样率和点数，立即开始或等待边沿，采满后停止，
板端压缩，主机读取并保存。USB 断开后，已启动的采集会继续到完成或超时。
结果一直保留到下一次显式启动采集或复位；不会循环覆盖旧结果。
启动新采集会丢弃上次板端结果，主机已经读取的副本不受影响。

- 固定 8 路，每个采样点为一个字节，bit0～bit7 对应 CH0～CH7。
- 固定采样率：1、2、5、10、20、50、100、200、500 kS/s，以及 1、2、5、10 MS/s，共 13 档。
  GUI 使用下拉选择；命令行与固件同样拒绝其他数值。
- 点数：4～65536，必须是 4 的倍数，因为 PIO 每 4 点向 FIFO 推送一个 32 位字。
- 触发：立即、指定通道上升沿、指定通道下降沿；没有预触发历史。
- 边沿触发先等待相反电平，再等待目标电平，因此要求启动后出现一个实际边沿。
- 触发等待超时：100～60000 ms。超时不影响信号输出。
- 停止未完成采集时不发布部分数据，避免将不完整记录当作成功采集。

每个点由一条带 1 周期延时的 IN 和一条 JMP 组成，共 3 个 PIO 周期。
使用 16.8 位分频器，将分频值向上取整，使实际采样率不高于请求值：

```text
D = ceil(clock_hz × 256 / (requested_rate × 3))
sample_period = 3 × D / (clock_hz × 256)
actual_rate = clock_hz × 256 / (3 × D)
```

界面读取数据后显示实际采样率；文件保存整数时钟、分频值和每点周期数，时间可精确按该比例还原。
若系统时钟使分频不能整除，非整数分频包含时钟级间隔抖动；实际时基还受板载时钟精度影响。
GPIO 输入同步器保持启用，触发边沿与首样本之间有同步和 PIO 执行延迟，不能作为零延迟触发时间戳。
通道同时采样，记录的是高 / 低逻辑状态，不包含模拟幅值。

满 65536 点时，1 kS/s 记录 65.536 秒，1 MS/s 记录 65.536 ms，10 MS/s 记录 6.5536 ms。
PIO FIFO 的 RXSTALL 会使等间隔采样出现缺口；固件检测到它时将采集标记为错误，
不把这组数据发布为成功记录。DMA 错误同样处理。

## 无损压缩与存储

采样期间只进行 PIO + DMA 原始采集，完成后使用 RLE8：

```text
value : uint8
count : uint16 little endian，范围 1～65535
```

每个三字节记录代表连续 count 个相同的 8 路电平。长于 65535 点的连续区段拆成多条。
若 RLE 不比原始数据小，自动使用 RAW8（每点一字节）。因此板端有效保存数据不超过原始点数。
单次模式将同一 128 KiB 区域拆成原始缓冲与保存缓冲各 64 KiB；压缩减少保存结果和 USB 传输量，**不延长本次采样窗口**。
这不是实时压缩采集或无限长度事件记录。

固件记录原始样本的 CRC32。主机读取后校验块编号、偏移、数据长度、解压点数和 CRC32。
校验通过后才交给波形视图。

`.sigcap` 是 ZIP/DEFLATE 容器，内含：

- `metadata.json`：格式版本、固定通道映射、板端采集编号、请求采样率、时钟与分频、点数、触发、偏置、编码与原始 CRC。
- `samples.bin`：板端选择的 RLE8 或 RAW8 数据；ZIP 再进行通用无损压缩。

PyQt6 GUI 可打开文件、显示 8 路原始波形、缩放、平移和时间游标，不做协议解码。
单次 / 预触发采集完成后，GUI 自动下载并校验结果；重新连接时也会读取板端已有的完成窗口。
每个采集编号在一次连接中仅自动尝试一次，失败后可用“读取结果”手动重试。
高密度变化合并为竖线提示；放大到单样本尺度可观察边沿。横轴零点为第一个采样点。
读取后自动收起参数，为波形留出空间，勾选“采集参数”可重新展开。

## USB 读取与实时传输边界

控制继续使用 USB CDC Shell，数据使用同一 CDC 的 MCUmgr SMP 二进制读取，
没有新增 CDC 接口。主机在同一个 I/O 工作线程中串行执行 Shell 和 SMP，避免字节流互相干扰。
数据读取时不停止 PIO1 输出。

0.12.0 已实现经环形缓冲的 USB 连续分块读取，但没有对所有采样率承诺无限无丢点传输。
8 路 RAW 数据率等于采样率：1 MS/s 产生 1 MB/s，10 MS/s 产生 10 MB/s。
板上 USB 全速接口、SMP 分块及软件处理的吞吐限制了主机持续接收速度。
RLE 的收益依赖波形，最坏情况必须按 RAW 数据率估算。
DMA 链式双通道与环形队列负责连续采样，USB SMP Shell 分块负责传输；编码仍有 Base64 开销。
主机跟不上时环形覆盖并报告丢失区间；波形与文件保留真实时间空白。PIO / DMA 故障仍明确报错。

## 命令行

```sh
# GP0 -> GP10，并共地，可采集自身的输出
.venv/bin/python tools/capture.py --rate 1000000 --samples 65536 \
    --trigger rising --channel 0 --pull down run capture.sigcap
.venv/bin/python tools/capture.py status
.venv/bin/python tools/capture.py stop
.venv/bin/python tools/capture.py read capture.sigcap
```

USB 设备自动识别，也可使用 `--port /dev/ttyACM1`。串口编号可能变化。

对应 Shell：

```text
signals capture start 1000000 65536 rising 0 5000 down
signals capture status
signals capture stop
```

start 参数依次为：采样率、点数、触发类型、通道、触发超时、输入偏置。
状态包含 `capture`、`capture_id`、`capture_error`、`capture_rate`（请求值）、
`capture_clock`、`capture_div256`、`capture_cycles`、`capture_samples`、
`capture_bytes`、`capture_codec` 和 `capture_crc`。

SMP 自定义组 0x5343（21315）、命令 0、READ：请求 `{id, off, len}`，
回复 `{id, off, data}`；每块最多 2048 字节，`data` 为 CBOR 字节串。
仅 `done` 状态可读，编号变化会拒绝旧记录的后续读取。

采集和输出共享升级门控：任一仍在执行时拒绝镜像写入与 SMP 重启。
采集等待触发也视为执行中。GUI 的升级操作会先分别停止采集和输出。

## 验证方法

```sh
.venv/bin/python -m unittest discover -s tools -p 'test_*.py'
# 需要实际 GP0 -> GP10 回环；会运行 PWM 测试，恢复已保存的升级前配置
.venv/bin/python tools/check_capture.py
# 环形连续采集：五档回环、覆盖、单次回归与触发超时
.venv/bin/python tools/check_capture_ring.py
.venv/bin/python tools/check_overwrite.py
.venv/bin/python tools/check_pretrigger.py
# PyQt 环形滚动 / 文件 / 停止排空验收
.venv/bin/python tools/check_ring_gui.py --hardware --port /dev/ttyACM1
# 需要图形显示服务；--hardware 验证实际板子的单次采集控件
.venv/bin/python tools/check_capture_gui.py --hardware --port /dev/ttyACM1
```

`check_capture.py` 的回环验收覆盖多采样率、CH0 方波周期、RLE / RAW、文件往返、
输出 / 采集独立停止、触发超时和恢复，以及采集期间拒绝升级 / 重启。
其恢复文件 `local/pre-capture-state.txt` 是本次升级前的本地状态快照，不能当作通用设备配置备份。
CH1～CH7 的静态弱下拉检查不代替各路独立动态信号和更高频率输入的电气验收。
