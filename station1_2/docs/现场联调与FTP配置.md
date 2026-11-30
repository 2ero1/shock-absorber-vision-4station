# 现场联调与 FTP 配置

## 已确定参数

```text
程序目录：安装时选择的InstallRoot
数据目录：安装时选择的DataRoot
结果目录：<DataRoot>\results
FTP接收目录：<DataRoot>\picture\station2\incoming
FTP服务工具：安装时选择的FtpToolPath
FTP端口：2121
FTP用户名：station2_camera
工位一算法：station1_cover_classifier_external_config
工位二算法：cover_detector_package
```

FTP 密码由管理员配置脚本首次运行时随机生成，保存在未纳入 Git 的：

```text
<InstallRoot>\config\ftp_credentials.json
```

## 一次性管理员设置

右键以管理员身份运行 PowerShell，然后执行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
Set-Location "<InstallRoot>"
.\scripts\configure_ftp_firewall.ps1 -ConfigPath ".\config\runtime.json" -LaunchFtpTool
```

脚本只执行以下操作：

- 按 `runtime.json` 中的 `DataRoot` 创建所需目录。
- 生成工位二专用 FTP 密码。
- 创建名为 `Tongxun Station2 FTP 2121` 的 TCP 2121 入站规则。
- 启动 SCMVS 自带的 FTP Server Tool 配置窗口。

## FtpServerTool 设置

打开凭据文件，将以下内容填入工具：

```text
服务端口：2121
用户名：station2_camera
密码：ftp_credentials.json中的password
保存路径：ftp_credentials.json中的save_path
自动清图：首次联调关闭
```

单击“启动”。上传验证通过后单击“注册开机启动”。关闭窗口时选择最小化到系统托盘，不能直接退出 FTP 服务。

## SCMVS 相机端设置

1. 连接 `MV-SC3030XC-05M-MED`，加载现场方案。
2. 打开“通信设置”，添加“FTP通信”。
3. 目标 IP 填工控机视觉网卡固定 IP，当前现场值为 `192.168.6.100`。
4. 目标端口填 `2121`。
5. 关闭匿名登录，填写凭据文件中的用户名和密码。
6. 输出条件订阅“相机图像”。
7. 存图策略选择“全部存图”。
8. 图片格式先选择 BMP。
9. 文件名策略选择“默认”，开启“时间戳使能”。
10. 路径填写 `./`，目录类型选择“不创建”。
11. 单击“FTP连接检测”，必须成功。
12. 保存方案并设置相机上电运行。
13. 完全关闭 SCMVS 主界面，重启相机并触发一次，确认 incoming 仍出现原图。

## PLC Modbus TCP 联调参数

工控机运行标准 Modbus TCP 服务端：`192.168.6.100:2000`，Unit ID 为 `1`，使用 Holding Register 和 FC03、FC06、FC16。端口 `2000` 仅是自定义 TCP 监听端口，不改变 Modbus TCP 的 MBAP/PDU 报文格式。

| PDU 地址 | PLC 4xxxx 显示 | 方向 | 含义 |
|---:|---:|---|---|
| `0` | `40001` | PLC → PC | 工位一触发：`1=config1`、`2=config2` |
| `1` | `40002` | PC → PLC | 工位一状态：`0=等待`、`1=OK`、`2=NG` |
| `6` | `40007` | PLC → PC | 工位二触发：`1=config1`、`2=config2` |
| `7` | `40008` | PC → PLC | 工位二状态：`0=等待`、`1=OK`、`2=NG` |

换算公式为 `PDU = 4xxxx - 40001`。PLC向对应触发寄存器写`1`时使用`config1`，写`2`时使用`config2`；PC接收请求后把触发写回`0`。新任务开始时结果先清零，检测完成后只写一次状态：`1=OK`或`2=NG`。PLC必须等待结果非零后再开始下一次检测，不需要读取任何角度寄存器。

## 工位一现场设置

1. 关闭 MVS 客户端，避免相机被占用。
2. 将相机与工控机接入同一视觉交换机。
3. 在 MVS 中读取序列号并填写到控制界面。
4. 保存设置，启动两个工位，单击“重新连接”。
5. 状态显示 READY 后单击“软件触发拍照”。
6. 确认一次点击只生成一张 `station1\debug` 结果图。

## 每张图只处理一次的保证

工位一从 MVS SDK 收到本次触发帧后生成唯一任务号，并只把该临时 BMP 路径传给 `run_auto()`。

工位二仅扫描 incoming。文件大小连续稳定、OpenCV 完整解码后，使用 `os.replace()` 原子移动到 processing；后续文件事件因原路径已不存在而不能再次认领。适配器只把 processing 中的这一张文件传给 `run_config1()` 或 `run_config2()`。

“保存过程图”默认关闭，因此每个任务只发布一张最终 Debug 图。打开该开关后，算法临时目录内除最终 Debug 图之外的图片会按任务复制到 `<DataRoot>\results\station1|station2\intermediate\日期\任务号`，原算法目录仍不会被修改。

## 明天现场需提供

- 两台相机、供电、光源、交换机和网线。
- 工位一序列号；也可连接后现场读取。
- 工位二当前 IP、设备密码和现场 SCMVS 方案。
- Top1、Top2 真实工件及不同旋转角度样本。
- PLC 品牌、完整型号、输出类型和期望返回结果（能确认多少提供多少）。
- 生产最短节拍以及两个工位是否可能同时触发。

