# 孔洞模型接入与PLC OK/NG说明

## 运行流程

工位一收到触发后按以下顺序执行：

1. 相机保存5472×3648原图。
2. 原算法确认产品类型、定位外圆并裁出1700×1700图片。
3. `config1`使用`models/top1`，要求大圆孔6个且小圆孔6个。
4. `config2`使用`models/top2`，要求矩形孔6个。
5. 软件自动四边填充14像素到1728×1728，使用CPU运行ONNX。
6. 实际数量与要求数量完全相等才判OK；少检、多检、模型异常、裁图异常都判NG。

## Modbus寄存器

当前`config/runtime.json`使用Holding Register偏移地址：

| 工位 | 触发地址 | 结果地址 |
|---|---:|---:|
| 工位一 | `0` | `1` |
| 工位二 | `6` | `7` |

两个工位的触发寄存器都使用相同的配方编码：

- `0`：无触发，允许接收下一次请求。
- `1`：触发本工位，并为本次任务选择`config1`。
- `2`：触发本工位，并为本次任务选择`config2`。
- 其他值：无效，不启动检测。

程序接收有效触发后自动把对应触发寄存器写回`0`。配方和本次`request_id`绑定，不依赖界面当前选择。

结果值只有三种：

- `0`：等待、处理中或新任务开始后结果已清零。
- `1`：OK。
- `2`：NG或处理异常。

软件没有角度地址，也不会向PLC写角度。PLC不得继续读取旧的角度寄存器。

## 日志如何看原因

日常查看`logs/events-YYYY-MM-DD.log`，内容是分行的中文简明日志。完整技术字段保存在`logs/details-YYYY-MM-DD.jsonl`，仅在深入排查时使用。工位一检测结果包含：

- `reason`：完整中文原因。
- `hole_model`：`top1`或`top2`。
- `hole_counts`：实际检测数量。
- `hole_expected_counts`：要求数量。
- `hole_detection_status`：`OK`、`NG`或`ERROR`。
- `hole_inference_timings_ms`：读取、填充、推理、解析、标注和总耗时。

常见原因示例：

```text
孔洞数量不符合要求：矩形孔实际5个/要求6个
原算法未完成孔洞检测前处理：cover_crop_failed
孔洞模型推理失败：RuntimeError：CPU执行失败
工位一孔洞模型初始化失败：model.onnx的SHA-256与部署清单不一致
```

模型、配置或推理发生异常时一律NG，不允许异常变成OK。

## 替换模型

Top1和Top2分别位于：

```text
models\top1
models\top2
```

每个目录必须恰好包含：

```text
model.onnx
model-config.json
deployment-manifest.json
```

新模型必须把三个文件整体替换，不能只换`model.onnx`。启动前运行：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -m tongxun_inspection.main --config config\runtime.json --check-config
```

看到“配置有效”后才能启动现场程序。

## 当前限制

Top1正式测试正常精确计数13/13。Top2正式测试只有2/4，当前模型仍需补充正常六孔数据重训。现有数据没有真实完全堵孔NG图片，因此上线前必须用真实堵孔件做独立现场验收，不能只依据合成遮挡测试。

