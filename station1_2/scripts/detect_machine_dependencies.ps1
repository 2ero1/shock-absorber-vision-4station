[CmdletBinding()]
param(
    [string]$ExplicitFtpToolPath = "",
    [string]$ExistingFtpToolPath = "",
    [string[]]$AdditionalMvsDllCandidate = @(),
    [string[]]$AdditionalScmvsRoot = @(),
    [switch]$SkipSystemSearch
)

$ErrorActionPreference = "Stop"

function Add-UniqueCandidate {
    param(
        [System.Collections.Generic.List[string]]$Candidates,
        [string]$Path
    )
    if ([string]::IsNullOrWhiteSpace($Path)) {
        return
    }
    try {
        $resolved = [IO.Path]::GetFullPath($Path.Trim().Trim('"'))
    }
    catch {
        return
    }
    if (-not $Candidates.Contains($resolved)) {
        $Candidates.Add($resolved)
    }
}

function Get-UninstallExecutable {
    param([string]$Command)
    if ([string]::IsNullOrWhiteSpace($Command)) {
        return ""
    }
    $trimmed = $Command.Trim()
    if ($trimmed -match '^"([^"]+\.exe)"') {
        return $Matches[1]
    }
    if ($trimmed -match '^(.+?\.exe)(?:\s|$)') {
        return $Matches[1]
    }
    return ""
}

function Get-ValidatedCandidate {
    param(
        [System.Collections.Generic.List[string]]$Candidates,
        [string]$RequiredFileName
    )
    foreach ($candidate in $Candidates) {
        if (
            [string]::Equals((Split-Path -Leaf $candidate), $RequiredFileName, [StringComparison]::OrdinalIgnoreCase) -and
            (Test-Path -LiteralPath $candidate -PathType Leaf)
        ) {
            return $candidate
        }
    }
    return ""
}

$mvsCandidates = New-Object System.Collections.Generic.List[string]
$scmvsRoots = New-Object System.Collections.Generic.List[string]
$ftpCandidates = New-Object System.Collections.Generic.List[string]

foreach ($candidate in $AdditionalMvsDllCandidate) {
    Add-UniqueCandidate $mvsCandidates $candidate
}
foreach ($root in $AdditionalScmvsRoot) {
    Add-UniqueCandidate $scmvsRoots $root
}
Add-UniqueCandidate $ftpCandidates $ExplicitFtpToolPath

if (-not $SkipSystemSearch) {
    foreach ($candidate in @(
        (Join-Path ${env:ProgramFiles(x86)} "Common Files\MVS\Runtime\Win64_x64\MvCameraControl.dll"),
        (Join-Path $env:ProgramFiles "Common Files\MVS\Runtime\Win64_x64\MvCameraControl.dll")
    )) {
        Add-UniqueCandidate $mvsCandidates $candidate
    }

    $uninstallRoots = @(
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*"
    )
    $installedProducts = @(Get-ItemProperty $uninstallRoots -ErrorAction SilentlyContinue)
    foreach ($product in $installedProducts) {
        $displayName = [string]$product.DisplayName
        $uninstallExecutable = Get-UninstallExecutable ([string]$product.UninstallString)
        $uninstallRoot = ""
        if (-not [string]::IsNullOrWhiteSpace($uninstallExecutable)) {
            $uninstallRoot = Split-Path -Parent $uninstallExecutable
        }

        if ($displayName -match "(?i)MVS" -and $displayName -notmatch "(?i)SCMVS") {
            foreach ($root in @([string]$product.InstallLocation, $uninstallRoot)) {
                if (-not [string]::IsNullOrWhiteSpace($root)) {
                    Add-UniqueCandidate $mvsCandidates (Join-Path $root "Runtime\Win64_x64\MvCameraControl.dll")
                }
            }
        }
        if ($displayName -match "(?i)SCMVS") {
            Add-UniqueCandidate $scmvsRoots ([string]$product.InstallLocation)
            Add-UniqueCandidate $scmvsRoots $uninstallRoot
        }
    }

    foreach ($root in @(
        (Join-Path $env:ProgramFiles "SCMVS"),
        (Join-Path ${env:ProgramFiles(x86)} "SCMVS"),
        (Join-Path $env:ProgramFiles "HIKROBOT\SCMVS"),
        (Join-Path ${env:ProgramFiles(x86)} "HIKROBOT\SCMVS")
    )) {
        Add-UniqueCandidate $scmvsRoots $root
    }
}

foreach ($root in $scmvsRoots) {
    Add-UniqueCandidate $ftpCandidates (Join-Path $root "Applications\Win32\FtpServerTool.exe")
    Add-UniqueCandidate $ftpCandidates (Join-Path $root "FtpServerTool.exe")
}
Add-UniqueCandidate $ftpCandidates $ExistingFtpToolPath

$mvsRuntimeDll = Get-ValidatedCandidate $mvsCandidates "MvCameraControl.dll"
$ftpToolPath = Get-ValidatedCandidate $ftpCandidates "FtpServerTool.exe"

[ordered]@{
    mvsDetected = -not [string]::IsNullOrWhiteSpace($mvsRuntimeDll)
    mvsRuntimeDll = $mvsRuntimeDll
    scmvsDetected = -not [string]::IsNullOrWhiteSpace($ftpToolPath)
    ftpToolPath = $ftpToolPath
} | ConvertTo-Json -Compress
