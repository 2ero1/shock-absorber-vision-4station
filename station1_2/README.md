# 双工位实时检测现场程序

工位一先完成产品类型确认、外圆定位和1700 x 1700裁图，再使用对应Top1/Top2 ONNX模型统计孔洞数量并判定OK/NG。工位二处理TCP触发后由FTP上传的新图片。Modbus 回传双工位 OK/NG，工位二同时回传百分之一度角度值。

## 工控机安装与升级

当前离线安装包版本为 `1.2.28`。安装界面可分别选择程序目录 `InstallRoot` 和现场数据目录 `DataRoot`，无需 Visual Studio、PowerShell 7、系统 Python 或联网。程序与现场数据必须位于互不包含的目录；C 盘空间不足时，可把两者分别选择到其他磁盘。

安装器默认注册本程序登录后自动启动；如需手动启动，可取消“注册本程序开机启动（推荐）”选项。该选项只控制本程序，不改变 SCMVS FTP 工具自己的启动设置。

检测到带有效安装标记的旧版本后，安装器可只迁移六类配置文件，并把配置中的旧程序/数据路径改为新路径。算法配置以当前发布模板为准：工位1两份配置和工位2 Top2 配置整份替换，工位2 Top1 仅迁移非发布字段，避免旧参数覆盖本次算法修正。历史图片、检测结果和日志不会迁移，也不会删除。迁移前的原始配置及报告保存在 `<DataRoot>\migration-backup\时间戳`。新版本完成运行检查后才会按用户选择清理旧程序；失败时会回滚并保留旧版本。

控制面板中的完整卸载会先把六类配置备份到 `<DataRoot>\uninstall-backup\时间戳`，再删除带安装标记的程序目录，始终保留 `DataRoot`。详细操作见 [工控机迁移与目录配置.md](docs/工控机迁移与目录配置.md)。

## 正式.NET后台服务

双击或由.NET启动：

```text
run-service.bat
```

默认HTTP地址：

```text
http://127.0.0.1:18080/api/v1/health
```

HTTP服务启动后不会自动连接设备；由.NET调用：

```text
POST /api/v1/runtime/start
X-Tongxun-Client: dotnet
```

完整接口、C#示例、事件轮询和按钮映射见 [.NET前端对接说明.md](docs/.NET前端对接说明.md)。

## 工程调试界面

`run.bat` 启动原Tkinter工程界面，只用于算法工程师现场调试。正式.NET运行时不要同时启动它，否则会争抢相机和PLC端口。

## 配置预检

```powershell
run-service.bat --check-config
```

唯一运行配置：

```text
config\runtime.json
```

当前主要数据路径：

```text
最终结果：`<DataRoot>\results`
FTP接收：由 `DataRoot` 自动生成 `picture\station2\incoming`
服务日志：logs\service-YYYY-MM-DD.log
检测日志：logs\events-YYYY-MM-DD.log
```

主窗口的“清除界面日志”会清除当前界面和后台内存中的事件历史，但会保留 `<DataRoot>\logs` 下的磁盘诊断日志，便于问题追溯。

详细算法调用链见 [项目模块结构与调用说明.md](docs/项目模块结构与调用说明.md)。

孔洞模型、日志原因、模型替换和PLC地址见 [孔洞模型接入与PLC_OK_NG说明.md](docs/孔洞模型接入与PLC_OK_NG说明.md)。

现场网络和FTP步骤见 [现场联调与FTP配置.md](docs/现场联调与FTP配置.md)。
新工控机的程序目录、数据目录和 Python 环境迁移见 [工控机迁移与目录配置.md](docs/工控机迁移与目录配置.md)。
