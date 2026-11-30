#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallRoot,

    [Parameter(Mandatory = $true)]
    [string]$ProtectedDataRoot,

    [switch]$ValidateOnly
)

$ErrorActionPreference = "Stop"
$MarkerText = "TongxunInspectionInstallRoot-v1"

function Resolve-PhysicalPath {
    param([Parameter(Mandatory = $true)][string]$Value)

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

function Test-PathEqualOrUnderRoot {
    param([string]$Path, [string]$Root)
    return (
        [string]::Equals($Path, $Root, [StringComparison]::OrdinalIgnoreCase) -or
        $Path.StartsWith($Root + "\", [StringComparison]::OrdinalIgnoreCase)
    )
}

$RequestedRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")
$RequestedDriveRoot = [IO.Path]::GetPathRoot($RequestedRoot).TrimEnd("\")
if ([string]::Equals($RequestedRoot, $RequestedDriveRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to remove a drive root: $RequestedRoot"
}
if (-not (Test-Path -LiteralPath $RequestedRoot -PathType Container)) {
    throw "Application root does not exist: $RequestedRoot"
}
$RequestedItem = Get-Item -LiteralPath $RequestedRoot -Force
$RequestedRootIsReparsePoint = (
    ($RequestedItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0
)

$ResolvedInstallRoot = Resolve-PhysicalPath $RequestedRoot
$ResolvedDriveRoot = [IO.Path]::GetPathRoot($ResolvedInstallRoot).TrimEnd("\")
if ([string]::Equals($ResolvedInstallRoot, $ResolvedDriveRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to remove a drive root: $ResolvedInstallRoot"
}

$broadRoots = @(
    $env:WINDIR,
    $env:ProgramFiles,
    ${env:ProgramFiles(x86)},
    $env:ProgramData,
    $env:USERPROFILE
) | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) }
foreach ($broadRoot in $broadRoots) {
    $resolvedBroadRoot = Resolve-PhysicalPath ([string]$broadRoot)
    if ([string]::Equals($ResolvedInstallRoot, $resolvedBroadRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to remove a protected broad root: $ResolvedInstallRoot"
    }
}

if (Test-Path -LiteralPath (Join-Path $ResolvedInstallRoot ".git")) {
    throw "Refusing to remove a source workspace root: $ResolvedInstallRoot"
}

$MarkerPath = Join-Path $ResolvedInstallRoot ".tongxun-install-root"
if (
    -not (Test-Path -LiteralPath $MarkerPath -PathType Leaf) -or
    (Get-Content -Raw -LiteralPath $MarkerPath -Encoding UTF8).Trim() -ne $MarkerText
) {
    throw "Refusing to remove a directory without the Tongxun installation marker: $ResolvedInstallRoot"
}

$ResolvedDataRoot = Resolve-PhysicalPath $ProtectedDataRoot
if (Test-PathEqualOrUnderRoot $ResolvedDataRoot $ResolvedInstallRoot) {
    throw "Refusing to remove an application root equal to or containing protected data: $ResolvedInstallRoot"
}

if ($ValidateOnly) {
    Write-Host "Validated marked application root: $ResolvedInstallRoot"
    return
}

if ($RequestedRootIsReparsePoint) {
    [IO.Directory]::Delete($RequestedRoot, $false)
}
Remove-Item -LiteralPath $ResolvedInstallRoot -Recurse -Force
Write-Host "Removed marked application root: $ResolvedInstallRoot"
