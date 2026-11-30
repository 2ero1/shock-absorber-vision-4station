[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Commit", "Rollback")]
    [string]$Mode,
    [Parameter(Mandatory = $true)]
    [string]$StagingRoot,
    [Parameter(Mandatory = $true)]
    [string]$FinalRoot,
    [Parameter(Mandatory = $true)]
    [string]$PreviousRoot
)

$ErrorActionPreference = "Stop"
$MarkerText = "TongxunInspectionInstallRoot-v1"

function Resolve-TransactionPath {
    param([string]$Value, [string]$Name)

    if ([string]::IsNullOrWhiteSpace($Value)) {
        throw "$Name cannot be empty."
    }
    $resolved = [IO.Path]::GetFullPath($Value).TrimEnd("\")
    $pathRoot = [IO.Path]::GetPathRoot($resolved)
    if ([string]::IsNullOrWhiteSpace($pathRoot) -or -not (Test-Path -LiteralPath $pathRoot -PathType Container)) {
        throw "$Name volume does not exist: $pathRoot"
    }
    $driveRoot = $pathRoot.TrimEnd("\")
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

function Assert-MarkedDirectory {
    param([string]$Path, [string]$Description)

    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        throw "$Description does not exist: $Path"
    }
    $marker = Join-Path $Path ".tongxun-install-root"
    if (
        -not (Test-Path -LiteralPath $marker -PathType Leaf) -or
        (Get-Content -Raw -LiteralPath $marker -Encoding UTF8).Trim() -ne $MarkerText
    ) {
        throw "$Description does not contain the required installation marker: $Path"
    }
}

function Move-DirectoryWithRetry {
    param(
        [string]$Source,
        [string]$Destination,
        [int]$Attempts = 20,
        [int]$DelayMilliseconds = 250
    )

    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        try {
            [IO.Directory]::Move($Source, $Destination)
            return
        }
        catch [IO.IOException], [UnauthorizedAccessException] {
            if ($attempt -eq $Attempts) {
                throw "无法切换程序目录，旧版本文件仍被占用。请关闭检测软件及后台服务后重试。源目录：$Source。系统错误：$($_.Exception.Message)"
            }
            Start-Sleep -Milliseconds $DelayMilliseconds
        }
    }
}

$StagingRoot = Resolve-TransactionPath $StagingRoot "StagingRoot"
$FinalRoot = Resolve-TransactionPath $FinalRoot "FinalRoot"
$PreviousRoot = Resolve-TransactionPath $PreviousRoot "PreviousRoot"
$physicalStaging = Resolve-PhysicalPath $StagingRoot
$physicalFinal = Resolve-PhysicalPath $FinalRoot
$physicalPrevious = Resolve-PhysicalPath $PreviousRoot

$physicalPaths = @($physicalStaging, $physicalFinal, $physicalPrevious)
for ($left = 0; $left -lt $physicalPaths.Count; $left++) {
    for ($right = $left + 1; $right -lt $physicalPaths.Count; $right++) {
        if ([string]::Equals($physicalPaths[$left], $physicalPaths[$right], [StringComparison]::OrdinalIgnoreCase)) {
            throw "StagingRoot, FinalRoot, and PreviousRoot must not resolve to the same physical path."
        }
    }
}

$paths = @($StagingRoot, $FinalRoot, $PreviousRoot)
for ($left = 0; $left -lt $paths.Count; $left++) {
    for ($right = $left + 1; $right -lt $paths.Count; $right++) {
        if ([string]::Equals($paths[$left], $paths[$right], [StringComparison]::OrdinalIgnoreCase)) {
            throw "StagingRoot, FinalRoot, and PreviousRoot must be distinct sibling paths."
        }
    }
}

$volume = [IO.Path]::GetPathRoot($physicalStaging)
foreach ($path in @($physicalFinal, $physicalPrevious)) {
    if (-not [string]::Equals($volume, [IO.Path]::GetPathRoot($path), [StringComparison]::OrdinalIgnoreCase)) {
        throw "StagingRoot, FinalRoot, and PreviousRoot must be on the same volume."
    }
}
$parent = [IO.Path]::GetDirectoryName($physicalStaging)
foreach ($path in @($physicalFinal, $physicalPrevious)) {
    if (-not [string]::Equals($parent, [IO.Path]::GetDirectoryName($path), [StringComparison]::OrdinalIgnoreCase)) {
        throw "StagingRoot, FinalRoot, and PreviousRoot must be physical sibling paths."
    }
}

if ($Mode -eq "Commit") {
    Assert-MarkedDirectory $StagingRoot "StagingRoot"
    if (Test-Path -LiteralPath $PreviousRoot) {
        Assert-MarkedDirectory $PreviousRoot "PreviousRoot"
        throw "PreviousRoot already exists; refusing to replace it: $PreviousRoot"
    }

    $hadFinal = Test-Path -LiteralPath $FinalRoot -PathType Container
    if ($hadFinal) {
        $finalEntries = @(Get-ChildItem -LiteralPath $FinalRoot -Force)
        if ($finalEntries.Count -eq 0) {
            Remove-Item -LiteralPath $FinalRoot -Force
            $hadFinal = $false
        }
        else {
            Assert-MarkedDirectory $FinalRoot "FinalRoot"
            Move-DirectoryWithRetry $FinalRoot $PreviousRoot
        }
    }
    try {
        Move-DirectoryWithRetry $StagingRoot $FinalRoot
    }
    catch {
        if ($hadFinal -and -not (Test-Path -LiteralPath $FinalRoot) -and (Test-Path -LiteralPath $PreviousRoot)) {
            Move-DirectoryWithRetry $PreviousRoot $FinalRoot
        }
        throw
    }

    [pscustomobject]@{
        mode = "Commit"
        stagingRoot = $StagingRoot
        finalRoot = $FinalRoot
        previousRoot = $(if ($hadFinal) { $PreviousRoot } else { $null })
    } | ConvertTo-Json -Compress
    exit 0
}

Assert-MarkedDirectory $FinalRoot "FinalRoot"
if (Test-Path -LiteralPath $StagingRoot) {
    Assert-MarkedDirectory $StagingRoot "StagingRoot"
    throw "StagingRoot already exists; refusing to replace it during rollback: $StagingRoot"
}
$hasPrevious = Test-Path -LiteralPath $PreviousRoot -PathType Container
if ($hasPrevious) {
    Assert-MarkedDirectory $PreviousRoot "PreviousRoot"
}

Move-DirectoryWithRetry $FinalRoot $StagingRoot
try {
    if ($hasPrevious) {
        Move-DirectoryWithRetry $PreviousRoot $FinalRoot
    }
}
catch {
    if (-not (Test-Path -LiteralPath $FinalRoot) -and (Test-Path -LiteralPath $StagingRoot)) {
        Move-DirectoryWithRetry $StagingRoot $FinalRoot
    }
    throw
}

[pscustomobject]@{
    mode = "Rollback"
    stagingRoot = $StagingRoot
    finalRoot = $(if ($hasPrevious) { $FinalRoot } else { $null })
    previousRoot = $null
} | ConvertTo-Json -Compress
