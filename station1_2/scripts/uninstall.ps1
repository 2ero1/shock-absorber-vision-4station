# Uninstall self-elevates below so Programs and Features works for standard users.
[CmdletBinding()]
param(
    [string]$InstallRoot = "",
    [switch]$BackupConfiguration,
    [switch]$PreserveSharedResources,
    [switch]$Elevated
)

function Test-IsAdministrator {
    $Identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $Principal = New-Object Security.Principal.WindowsPrincipal($Identity)
    return $Principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Quote-NativeArgument {
    param([Parameter(Mandatory = $true)][string]$Value)
    if ($Value.Contains('"')) {
        throw "Cannot quote a path containing a double quote: $Value"
    }
    return '"' + $Value + '"'
}

function Resolve-PhysicalPath {
    param([Parameter(Mandatory = $true)][string]$Value)

    $Full = [IO.Path]::GetFullPath($Value)
    $Root = [IO.Path]::GetPathRoot($Full)
    $Current = $Root
    $Relative = $Full.Substring($Root.Length)
    foreach ($Part in $Relative.Split(@('\'), [StringSplitOptions]::RemoveEmptyEntries)) {
        $Candidate = Join-Path $Current $Part
        if (Test-Path -LiteralPath $Candidate) {
            $Item = Get-Item -LiteralPath $Candidate -Force
            if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                $Target = @($Item.Target) | Select-Object -First 1
                if ([string]::IsNullOrWhiteSpace([string]$Target)) {
                    throw "Could not resolve reparse point: $Candidate"
                }
                if (-not [IO.Path]::IsPathRooted([string]$Target)) {
                    $Target = Join-Path $Item.Parent.FullName ([string]$Target)
                }
                $Current = Resolve-PhysicalPath ([string]$Target)
            }
            else {
                $Current = $Item.FullName
            }
        }
        else {
            $Current = $Candidate
        }
    }
    return [IO.Path]::GetFullPath($Current).TrimEnd("\")
}

function Test-PhysicalPathUnderRoot {
    param([string]$Path, [string]$Root)
    $PhysicalPath = Resolve-PhysicalPath $Path
    $PhysicalRoot = Resolve-PhysicalPath $Root
    return (
        [string]::Equals($PhysicalPath, $PhysicalRoot, [StringComparison]::OrdinalIgnoreCase) -or
        $PhysicalPath.StartsWith($PhysicalRoot + "\", [StringComparison]::OrdinalIgnoreCase)
    )
}

function Stop-OwnedApplicationProcesses {
    param([string]$OwnedRoot, [int]$TimeoutSeconds = 10)

    foreach ($Process in @(Get-Process -Name @("InspectionConsole", "python", "pythonw") -ErrorAction SilentlyContinue)) {
        $ExecutablePath = ""
        try {
            $ExecutablePath = [string]$Process.Path
        }
        catch {
            continue
        }
        if (
            [string]::IsNullOrWhiteSpace($ExecutablePath) -or
            -not (Test-PhysicalPathUnderRoot $ExecutablePath $OwnedRoot)
        ) {
            continue
        }
        Stop-Process -Id ([int]$Process.Id) -Force -ErrorAction Stop
        $Wait = [Diagnostics.Stopwatch]::StartNew()
        while ($null -ne (Get-Process -Id ([int]$Process.Id) -ErrorAction SilentlyContinue)) {
            if ($Wait.Elapsed.TotalSeconds -ge $TimeoutSeconds) {
                throw "Owned process did not exit within ${TimeoutSeconds}s: $($Process.ProcessName) ($($Process.Id))"
            }
            Start-Sleep -Milliseconds 100
        }
    }
}

$ErrorActionPreference = "Stop"
if (-not (Test-IsAdministrator)) {
    if ($Elevated) {
        throw "Administrator elevation did not produce an elevated process."
    }
    $RelaunchArguments = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", (Quote-NativeArgument $PSCommandPath),
        "-InstallRoot", (Quote-NativeArgument $InstallRoot)
    )
    if ($BackupConfiguration) {
        $RelaunchArguments += "-BackupConfiguration"
    }
    if ($PreserveSharedResources) {
        $RelaunchArguments += "-PreserveSharedResources"
    }
    $RelaunchArguments += "-Elevated"
    $ElevatedProcess = Start-Process `
        -FilePath "powershell.exe" `
        -Verb RunAs `
        -Wait `
        -PassThru `
        -ArgumentList ($RelaunchArguments -join " ")
    exit [int]$ElevatedProcess.ExitCode
}

if ([string]::IsNullOrWhiteSpace($InstallRoot)) {
    $InstallRoot = Join-Path $env:ProgramFiles "TongxunInspection"
}
$ResolvedInstallRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")

$Runtime = $null
$FtpRuleName = "Tongxun Station2 FTP 2121"
$DataRoot = Join-Path $env:ProgramData "TongxunInspection\data"
$ConfigPath = Join-Path $ResolvedInstallRoot "config\runtime.json"
if (Test-Path -LiteralPath $ConfigPath -PathType Leaf) {
    try {
        $Runtime = Get-Content -Raw -LiteralPath $ConfigPath -Encoding UTF8 | ConvertFrom-Json
    }
    catch {
        throw "Runtime configuration cannot be read safely: $($_.Exception.Message)"
    }
    if ($Runtime.ftp.listen_port -is [ValueType]) {
        $FtpRuleName = "Tongxun Station2 FTP $([int]$Runtime.ftp.listen_port)"
    }
    if (
        $Runtime.data_root -is [string] -and
        -not [string]::IsNullOrWhiteSpace([string]$Runtime.data_root) -and
        [IO.Path]::IsPathRooted([string]$Runtime.data_root)
    ) {
        $DataRoot = [IO.Path]::GetFullPath([string]$Runtime.data_root).TrimEnd("\")
    }
}
$DataRoot = [IO.Path]::GetFullPath($DataRoot).TrimEnd("\")

$RemovalScript = Join-Path $PSScriptRoot "remove_install_tree.ps1"
if (-not (Test-Path -LiteralPath $RemovalScript -PathType Leaf)) {
    throw "Safe removal helper is missing: $RemovalScript"
}
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $RemovalScript `
    -InstallRoot $ResolvedInstallRoot `
    -ProtectedDataRoot $DataRoot `
    -ValidateOnly
if ($LASTEXITCODE -ne 0) {
    throw "Safe application-tree validation failed with exit code $LASTEXITCODE."
}

if ($BackupConfiguration) {
    $BackupRoot = Join-Path $DataRoot ("uninstall-backup\" + (Get-Date -Format "yyyyMMdd-HHmmss-fff"))
    $ApprovedConfigurationFiles = @(
        "config\runtime.json",
        "config\ftp_credentials.json",
        "external\station1_algorithm\config1.json",
        "external\station1_algorithm\config2.json",
        "external\station2_algorithm\config1.json",
        "external\station2_algorithm\config2.json"
    )
    foreach ($RelativePath in $ApprovedConfigurationFiles) {
        $Source = Join-Path $ResolvedInstallRoot $RelativePath
        if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
            continue
        }
        $Destination = Join-Path $BackupRoot $RelativePath
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Destination) | Out-Null
        Copy-Item -LiteralPath $Source -Destination $Destination -Force
    }
    Write-Host "Configuration backup: $BackupRoot"
}

Stop-OwnedApplicationProcesses $ResolvedInstallRoot

if (-not $PreserveSharedResources) {
    $OwnedTasks = @()
        foreach ($TaskName in @("TongxunInspection")) {
        $Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($null -ne $Task) {
            $Task | Stop-ScheduledTask -ErrorAction Stop
            $OwnedTasks += $Task
        }
    }
    foreach ($Task in $OwnedTasks) {
        $Task | Unregister-ScheduledTask -Confirm:$false
    }
    foreach ($RuleName in @(
        $FtpRuleName,
        "Tongxun Modbus TCP Server 2000"
    )) {
        Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue |
            Remove-NetFirewallRule -ErrorAction Stop
    }
    foreach ($Shortcut in @(
        (Join-Path ([Environment]::GetFolderPath("Desktop")) "减震器双工位检测软件.lnk"),
        (Join-Path ([Environment]::GetFolderPath("CommonDesktopDirectory")) "减震器双工位检测软件.lnk"),
        (Join-Path ([Environment]::GetFolderPath("Desktop")) "TongxunInspection.lnk"),
        (Join-Path $env:PUBLIC "Desktop\TongxunInspection.lnk")
    )) {
        if (Test-Path -LiteralPath $Shortcut -PathType Leaf) {
            Remove-Item -LiteralPath $Shortcut -Force
        }
    }
    $UninstallRegistryPath = "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\TongxunInspection"
    if (Test-Path -LiteralPath $UninstallRegistryPath) {
        Remove-Item -LiteralPath $UninstallRegistryPath -Recurse -Force
    }
}

& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $RemovalScript `
    -InstallRoot $ResolvedInstallRoot `
    -ProtectedDataRoot $DataRoot
if ($LASTEXITCODE -ne 0) {
    throw "Safe application-tree removal failed with exit code $LASTEXITCODE."
}

if ($PreserveSharedResources) {
    Write-Host "Old application removed; shared integration and field data were preserved."
}
else {
    Write-Host "Application removed. Configuration backup and field data were preserved."
}
