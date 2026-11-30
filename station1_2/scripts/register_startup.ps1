#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [string]$InstallRoot = ""
)

$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($InstallRoot)) {
    $InstallRoot = Split-Path -Parent $PSScriptRoot
}
$InstallRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")
$UiExecutable = Join-Path $InstallRoot "ui\InspectionConsole.exe"
$ConfigPath = Join-Path $InstallRoot "config\runtime.json"
$TaskName = "TongxunInspection"

if (-not (Test-Path -LiteralPath $UiExecutable -PathType Leaf)) {
    throw "Installed UI entry point not found: $UiExecutable"
}
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Runtime configuration not found: $ConfigPath"
}

# SCMVS FtpServerTool 自己注册开机启动；本程序不修改或删除供应商任务，
# 避免覆盖安装后 FTP 不再启动或两个 FTP 实例争抢 2121 端口。

$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue |
    Unregister-ScheduledTask -Confirm:$false
$action = New-ScheduledTaskAction `
    -Execute $UiExecutable `
    -Argument "--auto-start" `
    -WorkingDirectory $InstallRoot
$uiTrigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $uiTrigger `
    -Settings $settings `
    -Description "Tongxun dual-station inspection console with automatic runtime start" | Out-Null

Write-Host "Startup task ready: $TaskName; SCMVS 自己注册 FTP 开机启动"
