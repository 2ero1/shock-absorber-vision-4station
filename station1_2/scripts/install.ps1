#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [string]$InstallRoot = "",
    [string]$DataRoot = "",
    [string]$PythonExe = "python",
    [switch]$InstallBundledPython,
    [switch]$RegisterFtpStartup,
    [string]$FtpToolPath = "",
    [string]$ExistingInstallRoot = "",
    [switch]$MigrateConfiguration,
    [switch]$RemoveExistingAfterSuccess,
    [switch]$DisableStartup
)

$ErrorActionPreference = "Stop"
$env:PYTHONDONTWRITEBYTECODE = "1"
$MarkerText = "TongxunInspectionInstallRoot-v1"
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$ReleaseRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot)).TrimEnd("\")

function Invoke-Checked {
    param([string]$FilePath, [string[]]$Arguments)
    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Command failed with exit code ${LASTEXITCODE}: $FilePath $($Arguments -join ' ')"
    }
}

function Write-ProgressEvent {
    param([int]$Percent, [string]$Message)
    Write-Host "PROGRESS:${Percent}:$Message"
}

function Test-Python311X64 {
    param([string]$Executable)
    try {
        $result = & $Executable -c "import struct,sys; print('%d.%d:%d' % (sys.version_info[0], sys.version_info[1], struct.calcsize('P') * 8))" 2>$null
        return ($LASTEXITCODE -eq 0 -and "$result".Trim() -eq "3.11:64")
    }
    catch {
        return $false
    }
}

function Resolve-SafeApplicationRoot {
    param([string]$Value, [string]$Name)
    $resolved = [IO.Path]::GetFullPath($Value).TrimEnd("\")
    $driveRoot = [IO.Path]::GetPathRoot($resolved).TrimEnd("\")
    if ([string]::Equals($resolved, $driveRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw "$Name cannot be a drive root: $resolved"
    }
    return $resolved
}

function Resolve-PhysicalPath {
    param([string]$Value)

    $full = [IO.Path]::GetFullPath($Value)
    $root = [IO.Path]::GetPathRoot($full)
    $current = $root
    $relative = $full.Substring($root.Length)
    foreach ($part in $relative.Split(@('\'), [StringSplitOptions]::RemoveEmptyEntries)) {
        $candidate = Join-Path $current $part
        if (Test-Path -LiteralPath $candidate) {
            $item = Get-Item -LiteralPath $candidate -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                $target = @($item.Target) | Select-Object -First 1
                if ([string]::IsNullOrWhiteSpace([string]$target)) {
                    throw "Could not resolve reparse point: $candidate"
                }
                if (-not [IO.Path]::IsPathRooted([string]$target)) {
                    $target = Join-Path $item.Parent.FullName ([string]$target)
                }
                $current = Resolve-PhysicalPath ([string]$target)
            }
            else {
                $current = $item.FullName
            }
        }
        else {
            $current = $candidate
        }
    }
    return [IO.Path]::GetFullPath($current).TrimEnd("\")
}

function Test-PathUnderRoot {
    param([string]$Path, [string]$Root)
    if ([string]::IsNullOrWhiteSpace($Path) -or [string]::IsNullOrWhiteSpace($Root)) {
        return $false
    }
    try {
        $candidate = Resolve-PhysicalPath $Path
        $owner = Resolve-PhysicalPath $Root
        return (
            [string]::Equals($candidate, $owner, [StringComparison]::OrdinalIgnoreCase) -or
            $candidate.StartsWith($owner + "\", [StringComparison]::OrdinalIgnoreCase)
        )
    }
    catch {
        return $false
    }
}

function Stop-OwnedApplicationProcesses {
    param([string[]]$OwnedRoots, [int]$TimeoutSeconds = 10)

    foreach ($process in @(Get-Process -Name @("InspectionConsole", "python", "pythonw") -ErrorAction SilentlyContinue)) {
        $executablePath = ""
        try {
            $executablePath = [string]$process.Path
        }
        catch {
            continue
        }
        $owned = $false
        foreach ($root in $OwnedRoots) {
            if (Test-PathUnderRoot $executablePath $root) {
                $owned = $true
                break
            }
        }
        if (-not $owned) {
            continue
        }
        Stop-Process -Id ([int]$process.Id) -Force -ErrorAction Stop
        $wait = [Diagnostics.Stopwatch]::StartNew()
        while ($null -ne (Get-Process -Id ([int]$process.Id) -ErrorAction SilentlyContinue)) {
            if ($wait.Elapsed.TotalSeconds -ge $TimeoutSeconds) {
                throw "旧版本进程未能在 ${TimeoutSeconds} 秒内退出：$($process.ProcessName) (PID $($process.Id))"
            }
            Start-Sleep -Milliseconds 100
        }
    }
}

function Assert-InstallMarker {
    param([string]$Root, [string]$Description)
    $marker = Join-Path $Root ".tongxun-install-root"
    if (
        -not (Test-Path -LiteralPath $Root -PathType Container) -or
        -not (Test-Path -LiteralPath $marker -PathType Leaf) -or
        (Get-Content -Raw -LiteralPath $marker -Encoding UTF8).Trim() -ne $MarkerText
    ) {
        throw "$Description does not contain the required installation marker: $Root"
    }
}

function Remove-MarkedTransactionDirectory {
    param([string]$Root, [string]$ExpectedParent, [string]$ExpectedPrefix)
    if (-not (Test-Path -LiteralPath $Root)) {
        return
    }
    $resolved = Resolve-SafeApplicationRoot $Root "Transaction directory"
    if (
        -not [string]::Equals([IO.Path]::GetDirectoryName($resolved), $ExpectedParent, [StringComparison]::OrdinalIgnoreCase) -or
        -not [IO.Path]::GetFileName($resolved).StartsWith($ExpectedPrefix, [StringComparison]::OrdinalIgnoreCase)
    ) {
        throw "Refusing to remove an unexpected transaction directory: $resolved"
    }
    Assert-InstallMarker $resolved "Transaction directory"
    Remove-Item -LiteralPath $resolved -Recurse -Force
}

function Set-RuntimeDataPaths {
    param([string]$ConfigPath, [string]$SelectedDataRoot, [string]$SelectedFtpTool)
    $runtime = Get-Content -Raw -LiteralPath $ConfigPath -Encoding UTF8 | ConvertFrom-Json
    $runtime | Add-Member -NotePropertyName "data_root" -NotePropertyValue $SelectedDataRoot -Force
    $runtime.output_root = Join-Path $SelectedDataRoot "results"
    $station2Data = Join-Path $SelectedDataRoot "picture\station2"
    $runtime.station2.incoming_dir = Join-Path $station2Data "incoming"
    $runtime.station2.processing_dir = Join-Path $station2Data "processing"
    $runtime.station2.error_dir = Join-Path $station2Data "error"
    $runtime.logging.directory = Join-Path $SelectedDataRoot "logs"
    $runtime.ftp.server_tool = $SelectedFtpTool
    $temporary = "$ConfigPath.tmp"
    [IO.File]::WriteAllText($temporary, ($runtime | ConvertTo-Json -Depth 20), $Utf8NoBom)
    Move-Item -LiteralPath $temporary -Destination $ConfigPath -Force
}

function Invoke-InstalledPowerShellScript {
    param([string]$ScriptPath, [string[]]$Arguments = @())
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $ScriptPath @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "PowerShell helper failed with exit code ${LASTEXITCODE}: $ScriptPath"
    }
}

function Get-OwnedTaskSnapshots {
    $snapshots = @()
    foreach ($taskName in @("TongxunInspection")) {
        $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if ($null -eq $task) {
            continue
        }
        $snapshots += [pscustomobject]@{
            TaskName = $taskName
            Xml = [string](Export-ScheduledTask -TaskName $taskName)
            Enabled = [bool]$task.Settings.Enabled
            WasRunning = [string]$task.State -eq "Running"
        }
    }
    return $snapshots
}

function Restore-OwnedTaskSnapshots {
    param([object[]]$Snapshots)

    foreach ($taskName in @("TongxunInspection")) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    }
    foreach ($snapshot in $Snapshots) {
        Register-ScheduledTask -TaskName $snapshot.TaskName -Xml $snapshot.Xml -Force | Out-Null
        if ($snapshot.Enabled) {
            Enable-ScheduledTask -TaskName $snapshot.TaskName -ErrorAction Stop | Out-Null
        }
        else {
            Disable-ScheduledTask -TaskName $snapshot.TaskName -ErrorAction Stop | Out-Null
        }
        if ($snapshot.WasRunning) {
            Start-ScheduledTask -TaskName $snapshot.TaskName -ErrorAction Stop
        }
    }
}

function Get-FirewallRuleSnapshot {
    param([string]$DisplayName)

    $rule = Get-NetFirewallRule -DisplayName $DisplayName -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $rule) {
        return [pscustomobject]@{ DisplayName = $DisplayName; Exists = $false }
    }
    $port = Get-NetFirewallPortFilter -AssociatedNetFirewallRule $rule
    $address = Get-NetFirewallAddressFilter -AssociatedNetFirewallRule $rule
    $application = Get-NetFirewallApplicationFilter -AssociatedNetFirewallRule $rule
    $service = Get-NetFirewallServiceFilter -AssociatedNetFirewallRule $rule
    return [pscustomobject]@{
        DisplayName = $DisplayName
        Exists = $true
        Description = [string]$rule.Description
        Direction = [string]$rule.Direction
        Action = [string]$rule.Action
        Enabled = [string]$rule.Enabled
        Profile = [string]$rule.Profile
        Protocol = [string]$port.Protocol
        LocalPort = [string]$port.LocalPort
        RemotePort = [string]$port.RemotePort
        LocalAddress = [string]$address.LocalAddress
        RemoteAddress = [string]$address.RemoteAddress
        Program = [string]$application.Program
        Service = [string]$service.Service
    }
}

function Restore-FirewallRuleSnapshots {
    param([object[]]$Snapshots)

    foreach ($snapshot in $Snapshots) {
        Get-NetFirewallRule -DisplayName $snapshot.DisplayName -ErrorAction SilentlyContinue |
            Remove-NetFirewallRule -ErrorAction SilentlyContinue
        if (-not $snapshot.Exists) {
            continue
        }
        $parameters = @{
            DisplayName = $snapshot.DisplayName
            Description = $snapshot.Description
            Direction = $snapshot.Direction
            Action = $snapshot.Action
            Enabled = $snapshot.Enabled
            Profile = $snapshot.Profile
            Protocol = $snapshot.Protocol
            LocalPort = $snapshot.LocalPort
            RemotePort = $snapshot.RemotePort
            LocalAddress = $snapshot.LocalAddress
            RemoteAddress = $snapshot.RemoteAddress
            Program = $snapshot.Program
            Service = $snapshot.Service
        }
        New-NetFirewallRule @parameters | Out-Null
    }
}

if (-not [Environment]::Is64BitOperatingSystem) {
    throw "Windows x64 is required."
}
if ([string]::IsNullOrWhiteSpace($InstallRoot)) {
    $InstallRoot = Join-Path $env:ProgramFiles "TongxunInspection"
}
$InstallRoot = Resolve-SafeApplicationRoot $InstallRoot "InstallRoot"
if (-not [string]::IsNullOrWhiteSpace($ExistingInstallRoot)) {
    $ExistingInstallRoot = Resolve-SafeApplicationRoot $ExistingInstallRoot "ExistingInstallRoot"
    Assert-InstallMarker $ExistingInstallRoot "ExistingInstallRoot"
}
if ($MigrateConfiguration -and [string]::IsNullOrWhiteSpace($ExistingInstallRoot)) {
    throw "ExistingInstallRoot is required when MigrateConfiguration is selected."
}
if ($RemoveExistingAfterSuccess -and [string]::IsNullOrWhiteSpace($ExistingInstallRoot)) {
    throw "ExistingInstallRoot is required when RemoveExistingAfterSuccess is selected."
}

$ExistingRuntime = $null
$ExistingConfigPath = if ([string]::IsNullOrWhiteSpace($ExistingInstallRoot)) {
    Join-Path $InstallRoot "config\runtime.json"
}
else {
    Join-Path $ExistingInstallRoot "config\runtime.json"
}
if (Test-Path -LiteralPath $ExistingConfigPath -PathType Leaf) {
    try {
        $ExistingRuntime = Get-Content -Raw -LiteralPath $ExistingConfigPath -Encoding UTF8 | ConvertFrom-Json
    }
    catch {
        Write-Warning "Existing runtime configuration could not be read and will not be reused: $($_.Exception.Message)"
    }
}
if ([string]::IsNullOrWhiteSpace($DataRoot)) {
    if ($null -ne $ExistingRuntime -and -not [string]::IsNullOrWhiteSpace([string]$ExistingRuntime.data_root)) {
        $DataRoot = [string]$ExistingRuntime.data_root
    }
    else {
        $DataRoot = Join-Path $env:ProgramData "TongxunInspection\data"
    }
}
$DataRoot = [IO.Path]::GetFullPath($DataRoot).TrimEnd("\")
if (-not [string]::IsNullOrWhiteSpace($FtpToolPath)) {
    $FtpToolPath = [IO.Path]::GetFullPath($FtpToolPath)
}
if (Test-PathUnderRoot $DataRoot $InstallRoot) {
    throw "DataRoot must be outside InstallRoot so uninstalling the application cannot remove field data."
}

$sourceConfig = Join-Path $ReleaseRoot "config\runtime.json"
if (-not (Test-Path -LiteralPath $sourceConfig -PathType Leaf)) {
    throw "Release runtime configuration is missing: $sourceConfig"
}
$sourceRuntime = Get-Content -Raw -LiteralPath $sourceConfig -Encoding UTF8 | ConvertFrom-Json
if ($sourceRuntime.plc.enabled -isnot [bool]) {
    throw "Release plc.enabled must be true or false."
}

$transactionId = [Guid]::NewGuid().ToString("N")
$installParent = [IO.Path]::GetDirectoryName($InstallRoot)
$installName = [IO.Path]::GetFileName($InstallRoot)
$StagingRoot = Join-Path $installParent ($installName + ".installing-" + $transactionId)
$PreviousRoot = Join-Path $installParent ($installName + ".previous-" + $transactionId)
$SwapScript = Join-Path $ReleaseRoot "scripts\swap_install_tree.ps1"
$ReleaseCopier = Join-Path $ReleaseRoot "scripts\copy_release_tree.ps1"
if (-not (Test-Path -LiteralPath $SwapScript -PathType Leaf)) {
    throw "Install tree transaction helper is missing: $SwapScript"
}
if (-not (Test-Path -LiteralPath $ReleaseCopier -PathType Leaf)) {
    throw "Release copy helper is missing: $ReleaseCopier"
}

$oldTaskSnapshots = @()
$committed = $false
$integrationStarted = $false
$tasksStopped = $false
$firewallSnapshots = @()
$shortcutExisted = $false
$shortcutBytes = $null
$ShortcutPath = ""
$UninstallRegistrySnapshotPath = ""
$DetectedFtpToolPath = ""
$ForbiddenRoots = New-Object System.Collections.Generic.List[string]
if (
    -not [string]::IsNullOrWhiteSpace($ExistingInstallRoot) -and
    -not [string]::Equals($ExistingInstallRoot, $InstallRoot, [StringComparison]::OrdinalIgnoreCase)
) {
    $ForbiddenRoots.Add($ExistingInstallRoot)
}
if ($null -ne $ExistingRuntime -and -not [string]::IsNullOrWhiteSpace([string]$ExistingRuntime.data_root) -and
    -not [string]::Equals([IO.Path]::GetFullPath([string]$ExistingRuntime.data_root).TrimEnd("\"), $DataRoot, [StringComparison]::OrdinalIgnoreCase)) {
    $ForbiddenRoots.Add([string]$ExistingRuntime.data_root)
}

try {
    Write-ProgressEvent 2 "正在检查安装环境"
    Write-ProgressEvent 10 "正在准备新版本文件"
    New-Item -ItemType Directory -Path $StagingRoot | Out-Null
    [IO.File]::WriteAllText((Join-Path $StagingRoot ".tongxun-install-root"), $MarkerText, $Utf8NoBom)
    & $ReleaseCopier -ReleaseRoot $ReleaseRoot -InstallRoot $StagingRoot
    Assert-InstallMarker $StagingRoot "StagingRoot"

    Write-ProgressEvent 20 "正在检测 MVS 和 SCMVS"
    $DependencyDetector = Join-Path $StagingRoot "scripts\detect_machine_dependencies.ps1"
    $ExistingFtpToolPath = if ($null -ne $ExistingRuntime) { [string]$ExistingRuntime.ftp.server_tool } else { "" }
    $DependencyJson = & $DependencyDetector -ExplicitFtpToolPath $FtpToolPath -ExistingFtpToolPath $ExistingFtpToolPath
    $Dependencies = $DependencyJson | ConvertFrom-Json
    $MvsRuntimeDll = [string]$Dependencies.mvsRuntimeDll
    $DetectedFtpToolPath = [string]$Dependencies.ftpToolPath
    if ([bool]$Dependencies.mvsDetected) {
        Write-Host "Detected MVS runtime: $MvsRuntimeDll"
    }
    else {
        Write-Warning "MVS runtime was not detected. Install the camera vendor MVS runtime before field operation."
    }
    if ([bool]$Dependencies.scmvsDetected) {
        Write-Host "Detected SCMVS FTP tool: $DetectedFtpToolPath"
    }
    else {
        Write-Warning "SCMVS FtpServerTool.exe was not detected. Configure it before station 2 field operation."
    }

    Write-ProgressEvent 28 "正在创建数据目录"
    foreach ($directory in @(
        $DataRoot,
        (Join-Path $DataRoot "results"),
        (Join-Path $DataRoot "results\station1\debug"),
        (Join-Path $DataRoot "results\station2\debug"),
        (Join-Path $DataRoot "picture\station1"),
        (Join-Path $DataRoot "picture\station2\incoming"),
        (Join-Path $DataRoot "picture\station2\processing"),
        (Join-Path $DataRoot "picture\station2\error"),
        (Join-Path $DataRoot "logs"),
        (Join-Path $DataRoot "logs\service"),
        (Join-Path $DataRoot "logs\startup"),
        (Join-Path $DataRoot "logs\events"),
        (Join-Path $DataRoot "logs\details\station1"),
        (Join-Path $DataRoot "logs\details\station2"),
        (Join-Path $DataRoot "logs\details\system"),
        (Join-Path $DataRoot "logs\installer")
    )) {
        New-Item -ItemType Directory -Force -Path $directory | Out-Null
    }

    Write-ProgressEvent 34 "正在准备运行配置"
    $StagingConfig = Join-Path $StagingRoot "config\runtime.json"
    if ($MigrateConfiguration) {
        $MigrationSourceRoot = $ExistingInstallRoot
        if ([string]::Equals($ExistingInstallRoot, $InstallRoot, [StringComparison]::OrdinalIgnoreCase)) {
            $MigrationSourceRoot = Join-Path $StagingRoot ".migration-source"
            foreach ($relativeConfig in @(
                "config\runtime.json",
                "config\ftp_credentials.json",
                "external\station1_algorithm\config1.json",
                "external\station1_algorithm\config2.json",
                "external\station2_algorithm\config1.json",
                "external\station2_algorithm\config2.json"
            )) {
                $source = Join-Path $ExistingInstallRoot $relativeConfig
                if (Test-Path -LiteralPath $source -PathType Leaf) {
                    $destination = Join-Path $MigrationSourceRoot $relativeConfig
                    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
                    Copy-Item -LiteralPath $source -Destination $destination -Force
                }
            }
        }
        $MigrationPython = Join-Path $StagingRoot "prerequisites\python-runtime\python.exe"
        if (-not (Test-Python311X64 $MigrationPython)) {
            throw "Bundled Python runtime is not complete Python 3.11 x64: $MigrationPython"
        }
        $MigrationScript = Join-Path $StagingRoot "scripts\migrate_configuration.py"
        $MigrationArguments = @(
            $MigrationScript,
            "--old-install-root", $MigrationSourceRoot,
            "--new-install-root", $InstallRoot,
            "--new-data-root", $DataRoot,
            "--new-template-root", $StagingRoot,
            "--backup-root", (Join-Path $DataRoot "migration-backup")
        )
        if (-not [string]::IsNullOrWhiteSpace($DetectedFtpToolPath)) {
            $MigrationArguments += @("--detected-ftp-tool", $DetectedFtpToolPath)
        }
        Invoke-Checked $MigrationPython $MigrationArguments
        if (-not [string]::Equals($MigrationSourceRoot, $ExistingInstallRoot, [StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item -LiteralPath $MigrationSourceRoot -Recurse -Force
        }
    }
    else {
        Set-RuntimeDataPaths $StagingConfig $DataRoot $DetectedFtpToolPath
    }
    [IO.File]::WriteAllText((Join-Path $StagingRoot ".tongxun-install-root"), $MarkerText, $Utf8NoBom)

    Write-ProgressEvent 41 "正在进行安装前静态检查"
    $StaticCheckArguments = @("-InstallRoot", $StagingRoot, "-StaticOnly")
    if ($MigrateConfiguration) {
        $StaticCheckArguments += "-AllowMigratedConfiguration"
    }
    if ($ForbiddenRoots.Count -gt 0) {
        $StaticCheckArguments += @("-ForbiddenRoot", ($ForbiddenRoots -join "|"))
    }
    Invoke-InstalledPowerShellScript (Join-Path $StagingRoot "scripts\release_check.ps1") $StaticCheckArguments

    Write-ProgressEvent 47 "正在切换到新版本"
    $oldTaskSnapshots = Get-OwnedTaskSnapshots
        foreach ($taskName in @("TongxunInspection")) {
        $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            $task | Stop-ScheduledTask -ErrorAction SilentlyContinue
        }
    }
    $tasksStopped = $true
    $ownedProcessRoots = @($InstallRoot, $ExistingInstallRoot) |
        Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
        Select-Object -Unique
    Stop-OwnedApplicationProcesses $ownedProcessRoots
    Invoke-InstalledPowerShellScript $SwapScript @(
        "-Mode", "Commit",
        "-StagingRoot", $StagingRoot,
        "-FinalRoot", $InstallRoot,
        "-PreviousRoot", $PreviousRoot
    )
    $committed = $true

    $InstalledScripts = Join-Path $InstallRoot "scripts"
    $VcRedistInstaller = Join-Path $InstallRoot "prerequisites\vc_redist.x64.exe"
    $VcRedistRunner = Join-Path $InstalledScripts "install_vc_redist.ps1"
    Write-ProgressEvent 53 "正在安装 Microsoft VC++ 运行环境"
    Invoke-InstalledPowerShellScript $VcRedistRunner @("-InstallerPath", $VcRedistInstaller)

    $BundledPython = Join-Path $InstallRoot "prerequisites\python-runtime\python.exe"
    if ($InstallBundledPython) {
        if (-not (Test-Python311X64 $BundledPython)) {
            throw "Bundled Python runtime is not complete Python 3.11 x64: $BundledPython"
        }
        $PythonExe = $BundledPython
    }
    elseif (-not (Test-Python311X64 $PythonExe)) {
        throw "Python 3.11 x64 is required."
    }

    $VenvRoot = Join-Path $InstallRoot ".venv"
    $VenvPython = Join-Path $VenvRoot "Scripts\python.exe"
    Write-ProgressEvent 60 "正在最终安装路径创建 Python 环境"
    if ($InstallBundledPython) {
        Invoke-Checked $BundledPython @("-m", "venv", "--clear", $VenvRoot)
    }
    else {
        Invoke-Checked $PythonExe @("-m", "venv", "--clear", $VenvRoot)
    }
    $Pip = Join-Path $VenvRoot "Scripts\pip.exe"
    $Wheelhouse = Join-Path $InstallRoot "wheelhouse"
    $Requirements = Join-Path $InstallRoot "requirements-lock.txt"
    Write-ProgressEvent 68 "正在离线安装运行依赖"
    Invoke-Checked $Pip @("install", "--no-index", "--find-links", $Wheelhouse, "--requirement", $Requirements)
    $applicationWheel = Get-ChildItem -LiteralPath (Join-Path $InstallRoot "app") -Filter "tongxun_inspection-*.whl" -File | Select-Object -First 1
    if ($null -eq $applicationWheel) {
        throw "Application wheel not found in app directory."
    }
    Write-ProgressEvent 75 "正在安装检测服务"
    Invoke-Checked $Pip @("install", "--no-index", "--find-links", $Wheelhouse, "--force-reinstall", "--no-deps", $applicationWheel.FullName)

    $UiExecutable = Join-Path $InstallRoot "ui\InspectionConsole.exe"
    if (-not (Test-Path -LiteralPath $UiExecutable -PathType Leaf)) {
        throw "Standalone UI executable is missing: $UiExecutable"
    }
    Write-ProgressEvent 82 "正在执行最终运行检查"
    $FullCheckArguments = @("-InstallRoot", $InstallRoot)
    if ($MigrateConfiguration) {
        $FullCheckArguments += "-AllowMigratedConfiguration"
    }
    if ($ForbiddenRoots.Count -gt 0) {
        $FullCheckArguments += @("-ForbiddenRoot", ($ForbiddenRoots -join "|"))
    }
    Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "release_check.ps1") $FullCheckArguments

    Write-ProgressEvent 84 "正在配置参数文件写入权限"
    Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "configure_mutable_config_permissions.ps1") @("-InstallRoot", $InstallRoot)

    $oldFtpPort = 2121
    if ($null -ne $ExistingRuntime -and $null -ne $ExistingRuntime.ftp.listen_port) {
        $oldFtpPort = [int]$ExistingRuntime.ftp.listen_port
    }
    $newRuntime = Get-Content -Raw -LiteralPath (Join-Path $InstallRoot "config\runtime.json") -Encoding UTF8 | ConvertFrom-Json
    $newFtpPort = if ($null -ne $newRuntime.ftp.listen_port) { [int]$newRuntime.ftp.listen_port } else { 2121 }
    $ownedRuleNames = @(
        "Tongxun Station2 FTP $oldFtpPort",
        "Tongxun Station2 FTP $newFtpPort",
        "Tongxun Modbus TCP Server 2000"
    ) | Select-Object -Unique
    $firewallSnapshots = @($ownedRuleNames | ForEach-Object { Get-FirewallRuleSnapshot $_ })
    $PublicDesktop = [Environment]::GetFolderPath("CommonDesktopDirectory")
    $ShortcutPath = Join-Path $PublicDesktop "减震器双工位检测软件.lnk"
    $shortcutExisted = Test-Path -LiteralPath $ShortcutPath -PathType Leaf
    if ($shortcutExisted) {
        $shortcutBytes = [IO.File]::ReadAllBytes($ShortcutPath)
    }
    $UninstallRegistrySnapshotPath = Join-Path $InstallRoot ".transaction-uninstall-registry.json"
    Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "register_uninstall.ps1") @(
        "-InstallRoot", $InstallRoot,
        "-CaptureSnapshotPath", $UninstallRegistrySnapshotPath
    )
    $integrationStarted = $true
    Write-ProgressEvent 86 "正在创建桌面快捷方式"
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = $UiExecutable
    $Shortcut.WorkingDirectory = $InstallRoot
    $Shortcut.Description = "减震器双工位检测软件"
    $Shortcut.Save()

    Write-ProgressEvent 88 "正在配置防火墙"
    Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "configure_ftp_firewall.ps1") @("-ConfigPath", (Join-Path $InstallRoot "config\runtime.json"))
    Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "configure_modbus_server_firewall.ps1")
    if ($DisableStartup) {
        Write-ProgressEvent 93 "已跳过本程序开机启动注册"
        Get-ScheduledTask -TaskName "TongxunInspection" -ErrorAction SilentlyContinue |
            Unregister-ScheduledTask -Confirm:$false
        Write-Host "已按安装选项跳过本程序开机启动；SCMVS FTP 自启动仍由 SCMVS 自己管理。"
    }
    else {
        Write-ProgressEvent 93 "正在注册开机启动任务"
        $startupArguments = @("-InstallRoot", $InstallRoot)
        Write-Host "SCMVS 自己注册 FTP 开机启动；本程序只注册主界面自动运行任务。"
        Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "register_startup.ps1") $startupArguments
    }

    Write-ProgressEvent 96 "正在注册卸载信息"
    Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "register_uninstall.ps1") @("-InstallRoot", $InstallRoot)

    if ($RemoveExistingAfterSuccess) {
        Write-ProgressEvent 98 "正在清理旧版本程序"
        try {
            if ([string]::Equals($ExistingInstallRoot, $InstallRoot, [StringComparison]::OrdinalIgnoreCase)) {
                Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "remove_install_tree.ps1") @(
                    "-InstallRoot", $PreviousRoot,
                    "-ProtectedDataRoot", $DataRoot
                )
            }
            else {
                Invoke-InstalledPowerShellScript (Join-Path $InstalledScripts "uninstall.ps1") @(
                    "-InstallRoot", $ExistingInstallRoot,
                    "-PreserveSharedResources"
                )
            }
        }
        catch {
            Write-Warning "Old program removal failed; the validated new installation was preserved. Remove the old version manually after reviewing the install log. $($_.Exception.Message)"
        }
    }
    try {
        if (Test-Path -LiteralPath $UninstallRegistrySnapshotPath -PathType Leaf) {
            Remove-Item -LiteralPath $UninstallRegistrySnapshotPath -Force
        }
    }
    catch {
        Write-Warning "Temporary uninstall registry snapshot could not be removed: $($_.Exception.Message)"
    }
    Write-ProgressEvent 100 "安装完成"
    Write-Host "Installation complete: $InstallRoot"
    Write-Host "Field data directory: $DataRoot"
    Write-Host "Desktop shortcut: $ShortcutPath"
}
catch {
    $failure = $_
    $rollbackErrors = @()
    if ($committed) {
        if ($integrationStarted) {
            try {
                $rollbackUninstallRegistration = Join-Path $InstallRoot "scripts\register_uninstall.ps1"
                if (
                    (Test-Path -LiteralPath $rollbackUninstallRegistration -PathType Leaf) -and
                    (Test-Path -LiteralPath $UninstallRegistrySnapshotPath -PathType Leaf)
                ) {
                    Invoke-InstalledPowerShellScript $rollbackUninstallRegistration @(
                        "-InstallRoot", $InstallRoot,
                        "-RestoreSnapshotPath", $UninstallRegistrySnapshotPath
                    )
                }
            }
            catch {
                $rollbackErrors += "uninstall registration cleanup: $($_.Exception.Message)"
            }
            try {
                foreach ($taskName in @("TongxunInspection")) {
                    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction Stop
                }
            }
            catch {
                $rollbackErrors += "task cleanup: $($_.Exception.Message)"
            }
            try {
                Restore-FirewallRuleSnapshots $firewallSnapshots
            }
            catch {
                $rollbackErrors += "firewall restore: $($_.Exception.Message)"
            }
            try {
                if ($shortcutExisted) {
                    [IO.File]::WriteAllBytes($ShortcutPath, $shortcutBytes)
                }
                elseif (Test-Path -LiteralPath $ShortcutPath -PathType Leaf) {
                    Remove-Item -LiteralPath $ShortcutPath -Force
                }
            }
            catch {
                $rollbackErrors += "shortcut restore: $($_.Exception.Message)"
            }
        }
        try {
            Invoke-InstalledPowerShellScript $SwapScript @(
                "-Mode", "Rollback",
                "-StagingRoot", $StagingRoot,
                "-FinalRoot", $InstallRoot,
                "-PreviousRoot", $PreviousRoot
            )
        }
        catch {
            $rollbackErrors += "tree rollback: $($_.Exception.Message)"
        }
    }
    else {
        try {
            Remove-MarkedTransactionDirectory $StagingRoot $installParent ($installName + ".installing-")
        }
        catch {
            $rollbackErrors += "staging cleanup: $($_.Exception.Message)"
        }
    }
    if ($tasksStopped) {
        try {
            Restore-OwnedTaskSnapshots $oldTaskSnapshots
        }
        catch {
            $rollbackErrors += "task restore: $($_.Exception.Message)"
        }
    }
    if ($rollbackErrors.Count -gt 0) {
        throw "Installation failed: $($failure.Exception.Message). Rollback also failed: $($rollbackErrors -join ' | ')"
    }
    throw $failure
}
