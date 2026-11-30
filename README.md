# 减震器四工位机器视觉检测系统

工业现场级机器视觉检测系统，覆盖减震器装配线上 **4 个检测工位**：孔洞计数 OK/NG 判定、铸字方向与混料识别、Top1/Top2 面别角度检测与中心定位，并通过 **Modbus TCP** 与产线 PLC 联动回传结果。

> 本仓库为**源码开源**：不包含训练好的模型权重、海康 MVS SDK、Python 运行时、安装包与现场图片。示例配置中的内网 IP / 相机序列号仅为现场默认值示意。

## 工位总览

| 工位 | 检测内容 | 界面 (UI) | 算法后端 | 采集方式 | PLC 通讯 |
| --- | --- | --- | --- | --- | --- |
| 工位1 | 类型确认、外圆定位、1700×1700 裁图、Top1/Top2 孔洞计数 OK/NG | WPF 桌面（InspectionConsole.exe） | Python 包 `tongxun_inspection` + ONNX 模型 | 海康 MVS SDK 软触发 | Modbus TCP 从站（pymodbus） |
| 工位2 | TCP 触发后处理 FTP 上传图片，回传 0.01° 精度角度值 | 同上（双工位共用控制台） | 同上（config2 算法分支） | FTP 目录监听 intake | Modbus TCP + FTP |
| 工位3 | 铸字区域检测、混料类型识别、方向判定（Top1 圆门控裁图 / Top2 OBB 扇区投票） | WPF 桌面（源码 `station3/ui`） | Python 后台 `station3_app`：ONNX 分割 + YOLO OBB | 海康 MVS SDK，按配方下发增益 | Modbus TCP 从站（自研 socket 实现，40001/40002/40003 触发/配方/角度寄存器） |
| 工位4 | Top1 正面双区角度、Top2 面别（径向拟合 + 红边定心） | WPF 桌面（InspectionConsole.exe，源码未随仓库） | Python：`algorithms/Top1`、`Top2` | 海康 MVS SDK（按序列号选相机） | Modbus TCP 从站（零基 0/1/2 → 40001/40002/40003） |

## 技术栈

| 层 | 技术 |
| --- | --- |
| 算法语言 | Python 3.11 |
| 推理 | ONNX Runtime（分割 2048 输入、YOLO OBB 640 输入）；性能评估曾对比 OpenVINO |
| 图像处理 | OpenCV（opencv-contrib-python）、NumPy、Pillow |
| 视觉/工位3 训练侧 | Ultralytics YOLO OBB（单类 text 旋转框定位，LabelMe 标注，imgsz=640，导出 ONNX） |
| 相机 | 海康 MVS SDK（SCMVS / MvImport，Python 经 ctypes 调用，运行时自动发现） |
| PLC 通讯 | Modbus TCP 从站：工位1/2 用 pymodbus；工位3/4 为自研 socket 实现，寄存器合同明确（触发、配方、角度 ×100） |
| 其他采集 | FTP 目录 intake（工位2 相机经 SCMVS FTP 工具上传） |
| 桌面 UI | C# / WPF / .NET 9（net9.0-windows，x64）；工位1/2 与工位4 UI 为发布产物，本仓库含工位3 UI 源码 |
| 安装部署 | PowerShell 离线构建/安装脚本（工位1/2，含防火墙配置、开机自启、配置迁移）；工位3 为 C# 自绘安装器（自定义 csproj，含卸载脚本） |
| 服务形态 | Python 常驻后台 + WPF 前端；工位1/2 提供 .NET 后台服务与 HTTP 健康接口（`http://127.0.0.1:18080/api/v1/health`） |
| 目标硬件 | 工控机（i5-7200U / i5-8350U，2–4 物理核，8 GB 内存约束下实测调优） |

## 目录结构

```text
station1_2/          双工位检测软件（工位1+工位2）
  app/               tongxun_inspection Python 包源码（自 wheel 还原）
  external/          工位1/工位2 算法入口与参数配置（config1/config2.json）
  scripts/           离线安装包构建、安装、卸载、防火墙、配置迁移等 PowerShell/Python 脚本
  config/            运行时配置与 FTP 凭据示例
  docs/              现场验收、PLC 对接、调参、迁移等说明文档
  requirements-lock.txt
station3/            工位3（铸字方向与混料识别）
  ui/                WPF 桌面源码（.NET 9，含编译期 BAML/g.resources 资源）
  backend/           station3_app Python 后台（采集/算法/Modbus/流水线）
  installer/         C# 自定义安装器源码与卸载脚本
station4/            工位4（面别角度检测与中心定位）
  algorithms/Top1    圆心定位、双区角度检测
  algorithms/Top2    径向拟合、红边定心、面别判定
  acquisition/       相机采集（MVS SDK）
  pipeline/          检测入口（Modbus 触发 → 采集 → 算法 → 结果发布）
  config/            station4.json（相机/PLC/阈值参数）
  support/           防火墙配置脚本
```

## 运行说明

1. **环境**：Windows 10/11 x64，Python 3.11，安装 `requirements-lock.txt` 所列依赖；海康 MVS 客户端/SDK 需现场自行安装。
2. **工位1/2**：`run.bat` / `run-service.bat` 启动；HTTP 健康检查见上表；安装与迁移参见 `station1_2/docs/工控机迁移与目录配置.md`。
3. **工位3**：`station3/backend/station3_app/main.py` 为后台入口；UI 用 `dotnet build` 构建 `station3/ui/Station3OperatorPreview.csproj`。
4. **工位4**：`python station4/pipeline/检测入口.py`，参数在 `station4/config/station4.json`（相机序列号、PLC 绑定地址、寄存器映射、阈值）。

## 边界与免责

- 模型权重（.onnx）、MVS SDK、Python 运行时、现场图片与安装包**不在本仓库**，需按上述说明自行准备。
- 本项目为特定产线定制，寄存器地址、相机参数、阈值均为该现场调优值，移植到其他产线需重新标定。
- 工位3 UI 中的 `.baml` / `.g.resources` 为编译期资源（源码经发布形态还原），UI 以发布包为准。
- 基于 [MIT License](LICENSE) 开源。
