# 自定义安装路径、配置迁移与安全卸载设计

## 目标

将离线安装包升级为 `1.2.0`，允许用户在图形安装界面分别选择程序安装路径和现场数据路径；检测旧版本后只迁移配置文件，不复制历史图片、结果和日志；新版本验证成功后可自动卸载旧程序，失败时保留或恢复旧版本。

## 非目标

- 不迁移旧 Python、`.venv`、.NET 运行文件、模型、算法代码或旧程序二进制。
- 不复制或删除旧 `DataRoot` 中的图片、检测结果和日志。
- 不修改 MVS、SCMVS、网卡、相机或 PLC 的设备侧设置。
- 不把 `DataRoot` 放入 `InstallRoot`，避免卸载时删除现场数据。

## 安装界面

安装包解压内置发布文件后显示安装选项页，包含：

- 检测到的旧版本路径、版本号和当前数据路径。
- 新程序安装路径输入框及“浏览”按钮。
- 新现场数据路径输入框及“浏览”按钮。
- 两个目标磁盘的可用空间。
- “迁移旧版本配置”复选框；检测到旧版本时默认勾选。
- “安装成功后卸载旧版本”复选框；默认勾选。
- “开始安装/迁移”按钮。
- “仅卸载现有版本”按钮。

安装路径不得是盘符根目录；数据路径不得等于程序路径，也不得位于程序路径内部。程序盘空间要求由发布包生成的安装元数据计算；数据盘至少保留运行配置中的 `min_free_space_mb`。

## 旧版本发现

按以下顺序收集候选目录，并用 `.tongxun-install-root` 内容 `TongxunInspectionInstallRoot-v1` 验证：

1. `HKLM\Software\Microsoft\Windows\CurrentVersion\Uninstall\TongxunInspection` 的 `InstallLocation`。
2. `C:\Program Files\TongxunInspection`。
3. `TongxunInspection` 计划任务的工作目录或可执行文件路径。
4. 用户手工选择的旧版本目录。

无合法标记的目录不得被迁移或删除。

## 迁移文件范围

只处理以下旧文件：

- `<OldInstallRoot>\config\runtime.json`
- `<OldInstallRoot>\config\ftp_credentials.json`
- `<OldInstallRoot>\external\station1_algorithm\config1.json`
- `<OldInstallRoot>\external\station1_algorithm\config2.json`
- `<OldInstallRoot>\external\station2_algorithm\config1.json`
- `<OldInstallRoot>\external\station2_algorithm\config2.json`

迁移前把存在的旧文件原样复制到：

```text
<NewDataRoot>\migration-backup\yyyyMMdd-HHmmss\
```

备份目录同时保存 `migration-report.json`，记录源目录、目标目录、文件 SHA-256、字段合并结果、路径重写结果和警告。

## 配置合并规则

### runtime.json

以新版 `runtime.json` 为模板，迁移旧版本仍受支持的设备和操作参数。以下发布契约必须使用新版值：

- `station1.algorithm_root`
- `station1.top1_model_package`
- `station1.top2_model_package`
- `station1.mvs_import_dir`
- `station2.algorithm_root`
- `plc.mode`
- `plc.bind_host`
- `plc.port`
- `plc.unit_id`
- `plc.station1.trigger_address`
- `plc.station1.result_address`
- `plc.station2.trigger_address`
- `plc.station2.result_address`
- `plc.station2.angle_address`

以下路径由用户选择的新 `DataRoot` 强制派生：

```text
data_root                      = <NewDataRoot>
output_root                    = <NewDataRoot>\results
station2.incoming_dir          = <NewDataRoot>\picture\station2\incoming
station2.processing_dir        = <NewDataRoot>\picture\station2\processing
station2.error_dir             = <NewDataRoot>\picture\station2\error
logging.directory              = <NewDataRoot>\logs
```

旧字符串路径以旧 `InstallRoot` 或旧 `DataRoot` 为前缀时，分别映射为新 `InstallRoot` 或新 `DataRoot`。迁移后若仍存在指向旧根目录的字段，迁移失败并禁止卸载旧版本。

`ftp.server_tool` 优先使用重新自动检测到的 SCMVS 路径；未检测到时，仅保留仍然存在的旧路径。

### FTP凭据

保留有效的用户名、密码和端口，把 `save_path` 强制更新为新 `station2.incoming_dir`。旧凭据无效时由现有 FTP 配置脚本重新生成。

### 算法 config1/config2

以新版算法配置为模板，只覆盖旧文件中同名、JSON类型兼容且新版仍存在的字段。新版新增字段保留默认值，旧版已移除字段只写入报告。配置中的字符串路径同样执行旧根目录到新根目录的前缀映射。

## 事务式安装

新程序先安装到最终目录同盘的暂存目录：

```text
<NewInstallRoot>.installing-<guid>
```

流程：

1. 记录旧任务状态并停止旧检测进程。
2. 备份旧配置。
3. 把新版发布树复制到暂存目录。
4. 在暂存目录迁移配置并执行不依赖 Python 运行环境的静态检查，包括发布清单、模型、目录和残留旧路径检查。
5. 将现有目标目录重命名为 `.previous-<guid>`，再把暂存目录重命名为最终目录。
6. 只在最终安装路径内创建 `.venv`、离线安装依赖，避免虚拟环境记录暂存目录的绝对路径。
7. 在最终目录执行 Python依赖、ONNX Runtime、spawn、模型、目录和发布清单完整检查。
8. 完整检查成功后，注册指向最终目录的防火墙、快捷方式、开机任务和控制面板卸载项。
9. 若勾选卸载旧版本，安全删除旧程序目录；共享任务、防火墙和新快捷方式不得由旧卸载流程移除。
10. 删除临时程序备份；旧 `DataRoot` 始终保留。

切换前失败时只删除暂存目录。切换后任一步失败时删除失败的新目录、恢复 `.previous-*`，并重新注册和启动旧版本任务。跨目录迁移失败不得修改或删除旧程序目录。

## 卸载

仅卸载模式和控制面板卸载都执行：

1. 根据安装标记验证目标目录。
2. 把六类配置文件备份到当前 `DataRoot\uninstall-backup\yyyyMMdd-HHmmss`。
3. 停止并删除本软件拥有的任务、快捷方式、防火墙规则和卸载注册表项。
4. 删除程序目录。
5. 保留整个 `DataRoot`、厂商软件及配置备份。

迁移安装内部删除旧程序时使用“保留共享系统集成”模式，只删除带合法标记的旧程序树，不能注销刚注册的新任务和防火墙规则。

## 日志和错误

安装进度保留 `PROGRESS:` 和 `RESTART_REQUIRED:`，新增 `MIGRATION:` 事件。安装界面显示当前文件、被保留/重写/忽略的字段和旧版本删除状态。

安装日志优先保存到 `<NewDataRoot>\logs\install.log`；在用户尚未选择路径或创建数据目录失败时，回退到 `%ProgramData%\TongxunInspection\install.log`。

## 验收

- 默认 C 盘旧版本迁移到 D 盘新目录。
- 自定义旧目录迁移到另一自定义目录。
- 新旧程序目录相同的原地升级。
- 只迁移六类配置文件，旧图片、结果和日志不复制、不删除。
- 所有依赖根目录的路径正确重写。
- FTP密码保留且 `save_path` 指向新目录。
- 算法参数保留，新版字段不丢失。
- 失败时旧版本可恢复并能重新注册启动任务。
- 独立卸载和控制面板卸载均保留数据与配置备份。
- Windows PowerShell 5.1解析、部署测试、Python回归、ONNX/spawn验收以及两个.NET项目构建通过。

