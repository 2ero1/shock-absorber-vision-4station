[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ReleaseRoot,
    [Parameter(Mandatory = $true)]
    [string]$InstallRoot
)

$ErrorActionPreference = "Stop"
$ReleaseRoot = [IO.Path]::GetFullPath($ReleaseRoot).TrimEnd("\")
$InstallRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")

if (-not (Test-Path -LiteralPath $ReleaseRoot -PathType Container)) {
    throw "Release root does not exist: $ReleaseRoot"
}
if ([string]::Equals($ReleaseRoot, $InstallRoot, [StringComparison]::OrdinalIgnoreCase)) {
    Write-Host "Release already runs from InstallRoot; copy skipped."
    exit 0
}
$driveRoot = [IO.Path]::GetPathRoot($InstallRoot).TrimEnd("\")
if ([string]::Equals($InstallRoot, $driveRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "InstallRoot cannot be a drive root: $InstallRoot"
}

New-Item -ItemType Directory -Force -Path $InstallRoot | Out-Null
foreach ($item in Get-ChildItem -LiteralPath $ReleaseRoot -Force) {
    if (
        $item.Name -in @(".git", ".venv", "dist", "logs") -or
        $item.Name -like ".tmp_*" -or
        $item.Name -like "*.installing-*" -or
        $item.Name -like "*.previous-*"
    ) {
        continue
    }

    $target = [IO.Path]::GetFullPath((Join-Path $InstallRoot $item.Name))
    if (-not [string]::Equals([IO.Path]::GetDirectoryName($target), $InstallRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Release item must map to a direct child of InstallRoot: $($item.FullName)"
    }

    if (-not $item.PSIsContainer) {
        Copy-Item -LiteralPath $item.FullName -Destination $InstallRoot -Force
        continue
    }

    if ($item.Name -ieq "config") {
        New-Item -ItemType Directory -Force -Path $target | Out-Null
        foreach ($oldConfigItem in Get-ChildItem -LiteralPath $target -Force) {
            if (-not [string]::Equals($oldConfigItem.Name, "ftp_credentials.json", [StringComparison]::OrdinalIgnoreCase)) {
                Remove-Item -LiteralPath $oldConfigItem.FullName -Recurse -Force
            }
        }
        foreach ($configItem in Get-ChildItem -LiteralPath $item.FullName -Force) {
            $configTarget = Join-Path $target $configItem.Name
            if ($configItem.PSIsContainer -and (Test-Path -LiteralPath $configTarget)) {
                Remove-Item -LiteralPath $configTarget -Recurse -Force
            }
            Copy-Item -LiteralPath $configItem.FullName -Destination $target -Recurse -Force
        }
        continue
    }

    if (Test-Path -LiteralPath $target) {
        Remove-Item -LiteralPath $target -Recurse -Force
    }
    Copy-Item -LiteralPath $item.FullName -Destination $InstallRoot -Recurse -Force
}

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText(
    (Join-Path $InstallRoot ".tongxun-install-root"),
    "TongxunInspectionInstallRoot-v1",
    $Utf8NoBom
)

Write-Host "Release files copied to: $InstallRoot"
