# 工位一 PLC 三连拍调试与耗时记录说明

本文说明工位一当前的 PLC 触发、三连拍、并行算法和日志排查方法。

当前运行配置文件：`config/runtime.json`

```json
"multi_shot_count": 3,
"multi_shot_interval_ms": 0,
"algorithm_max_workers": 1,
"opencv_num_threads": 4
```

含义是：每次 PLC 请求顺序拍摄 3 张图片，拍摄之间不额外等待；3 张拍完后，3 个算法任务并行执行。

## 一次请求的流程

1. PLC 将工位一触发寄存器置为 `1`（config1）或`2`（config2）。
2. 程序识别到触发后创建一个 `request_id`，绑定本次配方并开始任务。
3. 相机依次软件触发 3 次，得到第 1、2、3 帧。
4. 每帧先由原算法定位并裁出1700×1700图片，再由对应ONNX模型统计孔洞。
5. 第一帧孔洞数量符合要求时立即停止；若为NG则继续处理下一帧。
6. 如果全部NG或任一必要步骤报错，则PLC返回NG，日志写明具体原因。
7. 程序将结果写入 PLC，PLC 读取完成后才能发起下一次请求。

相机只有一台，因此 3 次拍照本身是顺序的；并行的是拍完后的算法处理。

## PLC 寄存器和握手

下表中的地址是程序配置使用的保持寄存器偏移地址。PLC 软件若显示为 `4xxxx` 形式，需要按 PLC 驱动的地址换算规则确认，不要直接假设偏移地址就是画面上的寄存器号。

| 工位一地址 | 含义 | PLC 写入或读取方式 |
| --- | --- | --- |
| `0` | 触发 | PLC写`1`使用config1，写`2`使用config2；程序接收后自动写回`0` |
| `1` | 检测结果 | 程序写入：`0=等待中`，`1=OK`，`2=NG` |

### PLC 时序要求

- 触发信号不需要保持 4 至 6 秒。程序收到`1`或`2`并将请求放入工位队列后，会自动将触发寄存器写回`0`；本次检测继续使用已绑定的配方并回写结果。
- 程序当前轮询周期为 `50 ms`。PLC的配方触发值建议保持至少`100 ms`，避免恰好落在两次轮询之间而未被读到。
- 程序自动写回 `0` 后，才会重新允许下一次触发。
- 结果寄存器在触发回到 `0` 后不会被清零。下一次有效触发开始时，程序才清除上一次结果并进入等待状态。
- PLC必须等结果寄存器变为`1`或`2`后再开始下一次检测。触发寄存器回到`0`仅表示程序已接收请求，不能据此立即发下一次`1`。

## 正常调试步骤

### 1. 启动后先检查就绪状态

日常打开中文短日志：`logs/events-YYYY-MM-DD.log`。当天文件例如：`logs/events-2026-07-21.log`。只有需要查看完整逐帧耗时、任务ID或技术字段时，才打开`logs/details-YYYY-MM-DD.jsonl`。

正常情况下应看到以下事件：

| 事件 | 表示什么 |
| --- | --- |
| `PLC_LISTENING` | 程序正在指定 IP、端口和站号等待 PLC 连接 |
| `PLC_READY` | PLC 服务已启动 |
| `S1 READY` | 工位一相机已按序列号连接，可以接收触发 |

如果看到 `S1 UNBOUND`，表示未填写相机序列号；如果看到 `S1 DISCONNECTED`，查看其 `error` 字段，通常是相机 IP、网卡、序列号或 MVS SDK 问题。

### 2. 只发一次 PLC 触发

先确认触发寄存器 `0` 为 `0`，然后置为 `1` 并保持至少 `100 ms`。程序收到后会自动写回 `0`。调试期间一次只发一条触发，等待结果寄存器 `1` 变为 `1` 或 `2` 后再进行下一次。

### 3. 用 request_id 串起同一次检测

一条 PLC 请求会有相同的 `request_id`。按以下顺序搜索日志，即可把整次检测串起来：

| 顺序 | 事件 | 重点字段 |
| --- | --- | --- |
| 1 | `PLC_TRIGGER_DISPATCHED` | `station`、`request_id` |
| 2 | `PLC_TRIGGER_ACKNOWLEDGED` | 程序已将触发寄存器自动写回 `0` |
| 3 | `S1 PROCESSING` | `task_id`、`request_id`、`frame_count` |
| 4 | `S1 RESULT` 或 `S1 ERROR` | `task_id`、`request_id`、`timings_ms` |
| 5 | `S1 PLC_RESULT_QUEUED` | 结果已放入 PLC 回传队列 |
| 6 | `PLC_RESULT_SENT` | PLC 寄存器已经写入，含 `end_to_end_ms` |

`request_id` 用于 PLC 请求关联，`task_id` 用于定位本次图片和最终 Debug 图。不要用日志行的先后顺序代替 `request_id`，因为三帧算法是并行完成的。

## 如何看 RESULT 耗时记录

工位一完成后会写入一条 `type=RESULT` 的 JSON 日志。结构示例：

```json
{
  "station": "S1",
  "type": "RESULT",
  "task_id": "S1_20260721_201653_305_000001",
  "request_id": 901,
  "frame_count": 3,
  "selected_frame_index": 1,
  "execution": {
    "algorithm_workers": 1,
    "opencv_num_threads": 4,
    "processed_algorithm_frames": 1,
    "skipped_algorithm_frames": 2
  },
  "ok": true,
  "reason": "孔洞数量符合要求：大圆孔实际6个/要求6个，小圆孔实际6个/要求6个",
  "hole_model": "top1",
  "hole_counts": {"large": 6, "small": 6},
  "hole_expected_counts": {"large": 6, "small": 6},
  "hole_detection_status": "OK",
  "timings_ms": {
    "plc_queue_wait": 0.6,
    "capture_frames": [
      {"frame_index": 1, "elapsed_ms": 3.6},
      {"frame_index": 2, "elapsed_ms": 2.9},
      {"frame_index": 3, "elapsed_ms": 3.2}
    ],
    "capture_total": 9.8,
    "algorithm_frames": [
      {"frame_index": 2, "elapsed_ms": 4929.9, "ok": true},
      {"frame_index": 1, "elapsed_ms": 5068.8, "ok": true},
      {"frame_index": 3, "elapsed_ms": 5163.7, "ok": true}
    ],
    "algorithm_parallel_total": 5165.5,
    "result_selection": 0.0,
    "debug_publish": 856.6,
    "total_to_result": 6032.6
  }
}
```

所有 `elapsed_ms`、`*_total` 和 `end_to_end_ms` 的单位都是毫秒。

| 字段 | 含义 | 异常时优先检查什么 |
| --- | --- | --- |
| `plc_queue_wait` | PLC 请求从派发到工位一真正开始处理的等待时间 | 数值持续增大说明前一单未结束、工位忙或进程调度异常 |
| `capture_frames` | 每一帧的“软件触发、取图、保存 BMP”耗时 | 某帧有 `error`，查看相机、曝光、网口、超时 |
| `capture_total` | 三张图全部拍完的总时间，包含配置的帧间隔 | 比预期大时检查相机取图或 `multi_shot_interval_ms` |
| `algorithm_frames` | 单帧算法耗时；列表顺序是完成顺序，不是帧编号顺序 | 通过 `frame_index` 对应图片；有 `error` 说明该帧算法异常 |
| `algorithm_parallel_total` | 所有已执行算法帧的总耗时 | 单线程时为已执行帧耗时之和；通常首帧 OK 会早停，仅处理一帧 |
| `execution.algorithm_workers` | 本次实际同时运行的算法任务数 | 应不大于 `frame_count`；需降低峰值负载时可以调小 |
| `execution.opencv_num_threads` | 每个算法任务允许的 OpenCV 内部线程数 | 与 `algorithm_workers` 相乘不应明显超过工控机可用逻辑核心数 |
| `execution.processed_algorithm_frames` | 实际执行算法的帧数 | 正常件首帧 OK 时为 `1`；首帧 NG 才会继续增加 |
| `execution.skipped_algorithm_frames` | 已拍摄但因前帧有效而未执行算法的帧数 | 与 `processed_algorithm_frames` 相加应等于 `frame_count` |
| `result_selection` | 从多帧结果中选择 OK 帧的耗时 | 应接近 0，明显升高需要检查代码或磁盘阻塞 |
| `debug_publish` | 复制或生成最终 Debug 图的耗时 | 明显升高时检查 `<DataRoot>\results` 所在磁盘空间和读写速度 |
| `total_to_result` | 从工位开始处理到写出 `RESULT` 事件的总时间 | 用它判断视觉侧总用时 |
| `total_to_queue_ms` | 从工位开始处理到结果进入 PLC 回传队列的总时间 | 应与 `total_to_result` 接近 |
| `end_to_end_ms` | PLC 请求派发到程序写回 PLC 寄存器的全链路总时间 | PLC 侧用于设置等待超时的参考值 |

### 单帧算法内部耗时

`algorithm_frames` 中每个已完成帧会附带 `detail_timings_ms`。该字段用于定位单帧变慢的阶段：

| 字段 | 含义 |
| --- | --- |
| `classification` | 内孔分类耗时 |
| `outer_circle` | 外圆读取、灰度转换与外圆定位耗时 |
| `cover_crop` | 生成1700×1700孔洞模型输入裁图的耗时 |
| `total` | 原算法分类、外圆定位和裁图的总耗时 |

`RESULT.hole_inference_timings_ms` 记录后续孔洞模型耗时：

| 字段 | 含义 |
| --- | --- |
| `image_load` | 读取并校验1700×1700裁图的耗时 |
| `preprocess` | 四边各填充14像素并生成ONNX输入张量的耗时 |
| `onnx_inference` | CPU执行ONNX孔洞检测的耗时，通常是孔洞阶段主要耗时 |
| `parse` | 解析检测框、置信度和类别的耗时 |
| `annotate` | 绘制中文框、数量和OK/NG原因的耗时 |
| `total` | 孔洞模型阶段总耗时 |

相同原图重复运行时，若某个字段仍有大幅波动，优先检查工控机 CPU 频率、散热和后台占用；若同一张图稳定、不同图差异大，则应针对该阶段继续优化算法。

当前离线验证中，三帧串行算法约 `11.07 s`，三线程并行总时间约 `6.22 s`。实际现场时间应以 `algorithm_parallel_total` 和 `end_to_end_ms` 为准。

## 如何看检测结果和图片

### 结果寄存器

| 结果寄存器值 | 含义 |
| --- | --- |
| `0` | 等待、处理中或新任务刚开始 |
| `1` | 至少一帧孔洞数量完全符合要求 |
| `2` | 所有有效帧均NG，或本次处理出错 |

### 最终 Debug 图

最终图路径写在 `RESULT.debug_path`，正常保存到：

```text
<DataRoot>\results\station1\debug\YYYY-MM-DD\<task_id>_debug.jpg
```

该图是被选中的OK帧；如果全部NG，则是编号最小且算法正常执行的帧。图上会显示孔洞检测框、置信度、实际数量、要求数量以及最终OK/NG。

### 保存三张原图用于排查

当前配置是：

```json
"keep_source_image": false
```

因此 OK 后的三张原始 BMP 会被删除，只保留最终 Debug 图；NG 时的原图会进入：

```text
<DataRoot>\picture\station1\error
```

需要比较三帧原图时，临时改为：

```json
"keep_source_image": true
```

重载配置或重启程序后，OK 的三张原图会保存到：

```text
<DataRoot>\picture\station1\source\YYYY-MM-DD
```

每个任务的文件名末尾为 `_01.bmp`、`_02.bmp`、`_03.bmp`，与日志里的 `frame_index` 一一对应。完成排查后建议改回 `false`，避免磁盘持续增长。

## 三连拍参数怎么调

配置位置：`config/runtime.json` 的 `station1` 段。

| 参数 | 当前值 | 作用 | 调试建议 |
| --- | --- | --- | --- |
| `multi_shot_count` | `3` | 每次请求拍几张，也决定并行算法任务数 | 要退回单张时改为 `1` |
| `multi_shot_interval_ms` | `0` | 相邻两次拍照之间额外等待的毫秒数 | 若工件振动或相机连续取图不稳定，可从 `20` 或 `50` 开始试；该值会直接增加总节拍 |
| `algorithm_max_workers` | `1` | 同时运行的算法任务上限 | 当前使用单线程早停，稳定性优先；只有确定 CPU 资源充足时才试 `2` 或 `3` |
| `opencv_num_threads` | `4` | 每路算法内部 OpenCV 线程数 | 当前单路上限为 `4`；并行时不要使“外层任务数 x 此值”明显超过 CPU 可用逻辑核心数 |
| `frame_timeout_ms` | `3000` | 单帧取图最长等待时间 | 出现取图超时时检查相机和触发链路，不能只靠盲目增大 |
| `keep_source_image` | `false` | 是否保留 OK 的原图 | 调试三帧差异时临时设为 `true` |

修改配置后必须执行程序的配置重载，或重启程序，新的参数才会进入工位进程。

## 常见问题排查

| 现象 | 日志特征 | 处理方法 |
| --- | --- | --- |
| PLC 写了触发但程序没动作 | 没有 `PLC_TRIGGER_DISPATCHED` | 检查 PLC IP、端口、站号、寄存器地址；确认高电平至少 `100 ms` |
| PLC 有派发但相机未开始 | 有 `PLC_TRIGGER_DISPATCHED`，没有 `S1 PROCESSING` | 检查工位一进程是否运行，查看是否有 `S1 BUSY_TRIGGER_REJECTED` 或 `S1 DISCONNECTED` |
| 三帧都取图失败 | `S1 ERROR`，`capture_frames` 每帧都有 `error` | 检查相机在线状态、软件触发、网卡、曝光和 `frame_timeout_ms` |
| 某一帧算法异常但仍返回 OK | 某项 `algorithm_frames` 有 `error`，另一项有 `ok:true` | 可接受，程序按“任一帧 OK”回传；保留原图后再分析异常帧 |
| 返回NG | 结果寄存器为`2` | 查看`RESULT.reason`、`hole_counts`、`hole_expected_counts`、`algorithm_frames`和最终Debug图 |
| PLC 一直读到旧结果 | 触发没有先回到 `0`，或下一次触发未被识别 | 先保证触发回 `0` 以重新使能，再发新的 `1` 脉冲；旧结果会在新请求真正开始时清除 |
| 结果回传太慢 | `total_to_result` 正常，但 `end_to_end_ms` 明显更大 | 检查 PLC 服务进程、网络和 PLC 轮询；若 `algorithm_parallel_total` 大，优先检查算法和工控机负载 |
| 连拍总时间太长 | `capture_total` 大 | 检查相机取图；确认没有设置过大的 `multi_shot_interval_ms` |

## 现场调试记录模板

每次现场问题建议记录以下内容，便于复现和比较：

```text
日期时间：
request_id：
task_id：
PLC 触发脉宽：
结果：OK / NG
判定原因：
孔洞模型：top1 / top2
实际孔洞数量：
要求孔洞数量：
selected_frame_index：
capture_total：
algorithm_parallel_total：
debug_publish：
total_to_result：
end_to_end_ms：
最终 Debug 图路径：
三张原图路径（如已开启保留）：
现场现象和处理：
```

