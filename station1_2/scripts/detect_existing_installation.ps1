[CmdletBinding()]
param(
    [string]$CandidateRoot = "",
    [switch]$SkipRegistry,
    [switch]$SkipScheduledTask
)

$ErrorActionPreference = "Stop"
$InstallMarker = "TongxunInspectionInstallRoot-v1"

function Resolve-CandidateRoot {
    param([string]$Root)

    if ([string]::IsNullOrWhiteSpace($Root)) {
        return $null
    }
    try {
        return [IO.Path]::GetFullPath($Root).TrimEnd("\\")
    }
    catch {
        return $null
    }
}

function Get-InstallationDetails {
    param(
        [string]$Root,
        [string]$Source
    )

    $resolvedRoot = Resolve-CandidateRoot $Root
    if ($null -eq $resolvedRoot -or -not (Test-Path -LiteralPath $resolvedRoot -PathType Container)) {
        return $null
    }

    $markerPath = Join-Path $resolvedRoot ".tongxun-install-root"
    if (-not (Test-Path -LiteralPath $markerPath -PathType Leaf)) {
        return $null
    }
    try {
        if ([IO.File]::ReadAllText($markerPath) -cne $InstallMarker) {
            return $null
        }
    }
    catch {
        return $null
    }

    $dataRoot = $null
    $runtimePath = Join-Path $resolvedRoot "config\runtime.json"
    if (Test-Path -LiteralPath $runtimePath -PathType Leaf) {
        try {
            $runtime = Get-Content -Raw -LiteralPath $runtimePath -Encoding UTF8 | ConvertFrom-Json
            $configuredDataRoot = $runtime.data_root
            if (
                $configuredDataRoot -is [string] -and
                -not [string]::IsNullOrWhiteSpace($configuredDataRoot)
            ) {
                if ([IO.Path]::IsPathRooted($configuredDataRoot)) {
                    $dataRoot = [IO.Path]::GetFullPath($configuredDataRoot).TrimEnd("\\")
                }
                else {
                    $dataRoot = [IO.Path]::GetFullPath((Join-Path $resolvedRoot $configuredDataRoot)).TrimEnd("\\")
                }
            }
        }
        catch {
            $dataRoot = $null
        }
    }

    $version = $null
    $versionPath = Join-Path $resolvedRoot "VERSION"
    if (Test-Path -LiteralPath $versionPath -PathType Leaf) {
        try {
            $versionText = [IO.File]::ReadAllText($versionPath).Trim()
            if (-not [string]::IsNullOrWhiteSpace($versionText)) {
                $version = $versionText
            }
        }
        catch {
            $version = $null
        }
    }

    return [pscustomobject][ordered]@{
        found = $true
        installRoot = $resolvedRoot
        dataRoot = $dataRoot
        version = $version
        source = $Source
    }
}

function Add-TaskActionCandidates {
    param(
        [object]$Action,
        [System.Collections.Generic.List[string]]$Candidates
    )

    if ($null -eq $Action) {
        return
    }
    if (-not [string]::IsNullOrWhiteSpace([string]$Action.WorkingDirectory)) {
        $Candidates.Add([string]$Action.WorkingDirectory)
    }

    $arguments = [string]$Action.Arguments
    $configMatch = [regex]::Match(
        $arguments,
        '--config\s+(?:"([^"]+)"|''([^'']+)''|(\S+))',
        [Text.RegularExpressions.RegexOptions]::IgnoreCase
    )
    if ($configMatch.Success) {
        $configPath = ""
        foreach ($group in @($configMatch.Groups[1], $configMatch.Groups[2], $configMatch.Groups[3])) {
            if ($group.Success) {
                $configPath = $group.Value
                break
            }
        }
        if (-not [string]::IsNullOrWhiteSpace($configPath)) {
            $configDirectory = Split-Path -Parent $configPath
            if (-not [string]::IsNullOrWhiteSpace($configDirectory)) {
                $Candidates.Add((Split-Path -Parent $configDirectory))
            }
        }
    }

    $executePath = [string]$Action.Execute
    if (-not [string]::IsNullOrWhiteSpace($executePath)) {
        $executeDirectory = Split-Path -Parent $executePath
        if (-not [string]::IsNullOrWhiteSpace($executeDirectory)) {
            if (
                (Split-Path -Leaf $executeDirectory) -ieq "Scripts" -and
                (Split-Path -Leaf (Split-Path -Parent $executeDirectory)) -ieq ".venv"
            ) {
                $Candidates.Add((Split-Path -Parent (Split-Path -Parent $executeDirectory)))
            }
            else {
                $Candidates.Add($executeDirectory)
            }
        }
    }
}

$candidates = New-Object "System.Collections.Generic.List[object]"
if (-not $SkipRegistry) {
    foreach ($registryPath in @(
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    )) {
        foreach ($entry in @(Get-ItemProperty -Path $registryPath -ErrorAction SilentlyContinue)) {
            if (-not [string]::IsNullOrWhiteSpace([string]$entry.InstallLocation)) {
                $candidates.Add([pscustomobject]@{
                    Root = [string]$entry.InstallLocation
                    Source = "registry"
                })
            }
        }
    }
}

if (-not [string]::IsNullOrWhiteSpace($env:ProgramFiles)) {
    $candidates.Add([pscustomobject]@{
        Root = (Join-Path $env:ProgramFiles "TongxunInspection")
        Source = "default"
    })
}

if (-not $SkipScheduledTask -and $null -ne (Get-Command -Name Get-ScheduledTask -ErrorAction SilentlyContinue)) {
    $taskRoots = New-Object "System.Collections.Generic.List[string]"
    foreach ($taskName in @("TongxunInspection", "TongxunFtpServerTool")) {
        $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            foreach ($action in @($task.Actions)) {
                Add-TaskActionCandidates $action $taskRoots
            }
        }
    }
    foreach ($taskRoot in $taskRoots) {
        $candidates.Add([pscustomobject]@{
            Root = $taskRoot
            Source = "scheduledTask"
        })
    }
}

if (-not [string]::IsNullOrWhiteSpace($CandidateRoot)) {
    $candidates.Add([pscustomobject]@{
        Root = $CandidateRoot
        Source = "candidate"
    })
}

$discovered = $null
foreach ($candidate in $candidates) {
    $discovered = Get-InstallationDetails ([string]$candidate.Root) ([string]$candidate.Source)
    if ($null -ne $discovered) {
        break
    }
}

if ($null -eq $discovered) {
    $discovered = [pscustomobject][ordered]@{
        found = $false
        installRoot = $null
        dataRoot = $null
        version = $null
        source = $null
    }
}

$discovered | ConvertTo-Json -Compress
