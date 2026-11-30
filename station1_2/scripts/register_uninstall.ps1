#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallRoot,

    [string]$CaptureSnapshotPath = "",

    [string]$RestoreSnapshotPath = ""
)

$ErrorActionPreference = "Stop"
$ResolvedInstallRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")
$RegistryPath = "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\TongxunInspection"

function Convert-SnapshotValue {
    param([object]$Value, [string]$PropertyType)
    switch ($PropertyType) {
        { $_ -in @("Binary", "None") } { return [byte[]]@($Value) }
        "DWord" { return [int]$Value }
        "QWord" { return [long]$Value }
        "MultiString" { return [string[]]@($Value) }
        default { return [string]$Value }
    }
}

if (-not [string]::IsNullOrWhiteSpace($CaptureSnapshotPath)) {
    $Snapshot = [ordered]@{ exists = $false; values = @() }
    if (Test-Path -LiteralPath $RegistryPath) {
        $Key = Get-Item -LiteralPath $RegistryPath
        $Values = @()
        foreach ($Name in $Key.GetValueNames()) {
            $PropertyType = $Key.GetValueKind($Name).ToString()
            $Value = $Key.GetValue(
                $Name,
                $null,
                [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames
            )
            $Values += [pscustomobject]@{
                name = $Name
                value = $Value
                propertyType = $PropertyType
            }
        }
        $Snapshot.exists = $true
        $Snapshot.values = $Values
    }
    $SnapshotParent = Split-Path -Parent ([IO.Path]::GetFullPath($CaptureSnapshotPath))
    New-Item -ItemType Directory -Force -Path $SnapshotParent | Out-Null
    $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText(
        [IO.Path]::GetFullPath($CaptureSnapshotPath),
        ($Snapshot | ConvertTo-Json -Depth 10),
        $Utf8NoBom
    )
    Write-Host "Captured Programs and Features entry: $RegistryPath"
    return
}

if (-not [string]::IsNullOrWhiteSpace($RestoreSnapshotPath)) {
    if (-not (Test-Path -LiteralPath $RestoreSnapshotPath -PathType Leaf)) {
        throw "Uninstall registry snapshot is missing: $RestoreSnapshotPath"
    }
    $Snapshot = Get-Content -Raw -LiteralPath $RestoreSnapshotPath -Encoding UTF8 | ConvertFrom-Json
    if (Test-Path -LiteralPath $RegistryPath) {
        Remove-Item -LiteralPath $RegistryPath -Recurse -Force
    }
    if ([bool]$Snapshot.exists) {
        New-Item -ItemType Directory -Force -Path $RegistryPath | Out-Null
        foreach ($Property in @($Snapshot.values)) {
            New-ItemProperty -Path $RegistryPath `
                -Name ([string]$Property.name) `
                -Value (Convert-SnapshotValue $Property.value ([string]$Property.propertyType)) `
                -PropertyType ([string]$Property.propertyType) `
                -Force | Out-Null
        }
    }
    Write-Host "Restored Programs and Features entry: $RegistryPath"
    return
}

$MarkerPath = Join-Path $ResolvedInstallRoot ".tongxun-install-root"
if (
    -not (Test-Path -LiteralPath $MarkerPath -PathType Leaf) -or
    (Get-Content -Raw -LiteralPath $MarkerPath -Encoding UTF8).Trim() -ne "TongxunInspectionInstallRoot-v1"
) {
    throw "Cannot register an unmarked installation root: $ResolvedInstallRoot"
}

$UiExecutable = Join-Path $ResolvedInstallRoot "ui\InspectionConsole.exe"
$UninstallScript = Join-Path $ResolvedInstallRoot "scripts\uninstall.ps1"
$UninstallCommand = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{0}" -InstallRoot "{1}" -BackupConfiguration' -f $UninstallScript, $ResolvedInstallRoot
$VersionPath = Join-Path $ResolvedInstallRoot "VERSION"
if (-not (Test-Path -LiteralPath $VersionPath -PathType Leaf)) {
    throw "Cannot register an installation without VERSION: $VersionPath"
}
$DisplayVersion = [IO.File]::ReadAllText($VersionPath).Trim()
if ($DisplayVersion -notmatch '^[0-9A-Za-z][0-9A-Za-z._-]*$') {
    throw "VERSION contains an invalid display version: $DisplayVersion"
}

New-Item -ItemType Directory -Force -Path $RegistryPath | Out-Null
$Properties = @(
    @{ Name = "DisplayName"; Value = "减震器双工位检测软件"; Type = "String" },
    @{ Name = "DisplayVersion"; Value = $DisplayVersion; Type = "String" },
    @{ Name = "Publisher"; Value = "温岭镭昊光电"; Type = "String" },
    @{ Name = "InstallLocation"; Value = $ResolvedInstallRoot; Type = "String" },
    @{ Name = "DisplayIcon"; Value = $UiExecutable; Type = "String" },
    @{ Name = "UninstallString"; Value = $UninstallCommand; Type = "String" },
    @{ Name = "QuietUninstallString"; Value = $UninstallCommand; Type = "String" },
    @{ Name = "NoModify"; Value = 1; Type = "DWord" },
    @{ Name = "NoRepair"; Value = 1; Type = "DWord" }
)
foreach ($Property in $Properties) {
    New-ItemProperty -Path $RegistryPath `
        -Name $Property.Name `
        -Value $Property.Value `
        -PropertyType $Property.Type `
        -Force | Out-Null
}

Write-Host "Registered Programs and Features entry: $RegistryPath"
