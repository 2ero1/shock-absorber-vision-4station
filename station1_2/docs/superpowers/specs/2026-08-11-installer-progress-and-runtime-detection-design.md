# 安装进度、覆盖升级与运行环境自动检测设计

## 目标

离线安装包在没有 Visual Studio、PowerShell 7、系统 Python 和网络的工控机上完成安装或覆盖升级。安装过程持续显示进度、当前步骤和详细日志；失败时在窗口内显示具体失败步骤与错误。安装器自动检测 MVS 运行库和 SCMVS 的 `FtpServerTool.exe`，只把经过文件存在性验证的路径写入配置。

## 安装界面

安装器使用单窗口流程：顶部显示安装状态，中部显示确定进度条和当前阶段，底部显示可滚动实时日志。主要阶段为：准备环境、停止旧任务、复制文件、检测 MVS/SCMVS、创建 Python 环境、离线安装依赖、注册启动项、完整性检查。成功后进度为 100%；失败时保留日志并显示失败阶段、异常信息和日志文件路径。

PowerShell 安装脚本输出稳定的 `PROGRESS:<百分比>:<说明>` 事件。安装器实时读取标准输出和错误输出：进度事件更新界面，其余行进入详细日志。安装错误不只显示退出代码，必须保留脚本最后的具体异常。

## 覆盖升级

安装包允许直接覆盖安装，不要求先卸载。升级前停止 `TongxunInspection` 和 `TongxunFtpServerTool` 计划任务；复制新版文件后，使用安装目录内置的完整 Python 3.11 以 `venv --clear` 重建 `.venv`，避免沿用损坏或来源不明的旧 Python 环境。随后重新离线安装依赖并重新注册任务。

`InstallRoot` 中的程序、内置运行时和虚拟环境允许覆盖。`DataRoot` 位于安装目录之外，检测结果、图片和日志不删除。若旧配置中的 SCMVS 工具路径仍有效，自动检测没有找到更可靠候选时可以复用。

## MVS 与 SCMVS 自动检测

MVS 检测读取 64 位和 32 位卸载注册表，并检查标准运行库路径。必须最终验证 `MvCameraControl.dll` 存在。MVS DLL 是系统驱动依赖，只报告检测结果，不复制、不修改，也不把系统 DLL 路径替换为项目内 `mvs_import_dir`；项目内 Python 包装文件仍随发布包提供。

SCMVS 检测顺序为：显式传入路径、卸载注册表的 `InstallLocation`、由 `UninstallString` 推导的安装根目录、标准 Program Files 目录、原有有效配置。候选目录仅检查 `FtpServerTool.exe` 及 `Applications\Win32\FtpServerTool.exe`。找到后写入 `runtime.json` 的 `ftp.server_tool` 并用于可选 FTP 启动任务；找不到则保持为空并在安装进度和安装后检查中明确警告，不虚构路径。

## 发布与验证

发布包携带完整可移动 Python 3.11 x64，包含 `venv`、`ensurepip` 和 `multiprocessing.popen_spawn_win32`。业务发布检查只禁止算法或模型目录中的运行图片，不能误拦截 Python/Tk 自带资源。

验证包括：PowerShell 5.1 解析、部署脚本测试、安装器和主界面编译、发布清单、从发布包内 Python 创建全新 `.venv`、wheelhouse 离线安装、标准库导入，以及真实 Windows `spawn` 子进程。相机和 PLC 的真实硬件联调不在本次自动验证范围内。

