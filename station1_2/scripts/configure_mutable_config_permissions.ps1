#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallRoot
)

$ErrorActionPreference = "Stop"
$MarkerText = "TongxunInspectionInstallRoot-v1"
$InstallRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")
$marker = Join-Path $InstallRoot ".tongxun-install-root"
if (
    -not (Test-Path -LiteralPath $marker -PathType Leaf) -or
    (Get-Content -Raw -LiteralPath $marker -Encoding UTF8).Trim() -ne $MarkerText
) {
    throw "Refusing to configure permissions without a valid installation marker: $InstallRoot"
}

# Builtin Users SID; the leading * makes icacls treat it as a SID on every Windows language.
# This also works when an administrator account installs the software for a separate operator account.
$identity = "*S-1-5-32-545"
$relativePaths = @(
    "config\runtime.json",
    "external\station1_algorithm\config1.json",
    "external\station1_algorithm\config2.json",
    "external\station2_algorithm\config1.json",
    "external\station2_algorithm\config2.json"
)

$mutableDirectories = $relativePaths |
    ForEach-Object { Split-Path -Parent (Join-Path $InstallRoot $_) } |
    Select-Object -Unique
foreach ($directory in $mutableDirectories) {
    # WD on a directory means CreateFiles only. It is needed for same-directory
    # temporary files, but does not grant modification of existing algorithm scripts.
    & icacls.exe $directory /grant:r "${identity}:(WD)" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not grant temporary configuration file access: $directory"
    }
}

foreach ($relativePath in $relativePaths) {
    $path = Join-Path $InstallRoot $relativePath
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Mutable configuration file is missing: $path"
    }
    & icacls.exe $path /grant:r "${identity}:(M)" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not grant configuration write access: $path"
    }
    Write-Host "CONFIG_PERMISSION:$relativePath"
}

Write-Host "Mutable configuration permissions ready for local users."
