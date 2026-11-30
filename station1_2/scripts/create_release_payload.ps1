[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ReleaseRoot,
    [Parameter(Mandatory = $true)]
    [string]$PayloadPath
)

$ErrorActionPreference = "Stop"
$ReleaseRoot = [IO.Path]::GetFullPath($ReleaseRoot).TrimEnd("\")
$PayloadPath = [IO.Path]::GetFullPath($PayloadPath)
if (-not (Test-Path -LiteralPath $ReleaseRoot -PathType Container)) {
    throw "Release root does not exist: $ReleaseRoot"
}
$releasePrefix = $ReleaseRoot + "\"
if (
    $PayloadPath.Equals($ReleaseRoot, [StringComparison]::OrdinalIgnoreCase) -or
    $PayloadPath.StartsWith($releasePrefix, [StringComparison]::OrdinalIgnoreCase)
) {
    throw "Payload path must be outside the release root: $PayloadPath"
}

$manifestPath = Join-Path $ReleaseRoot "MANIFEST.sha256"
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
    throw "Release manifest does not exist: $manifestPath"
}
$payloadParent = Split-Path -Parent $PayloadPath
New-Item -ItemType Directory -Force -Path $payloadParent | Out-Null
if (Test-Path -LiteralPath $PayloadPath) {
    if (-not (Test-Path -LiteralPath $PayloadPath -PathType Leaf)) {
        throw "Payload target is not a file: $PayloadPath"
    }
    Remove-Item -LiteralPath $PayloadPath -Force
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory(
    $ReleaseRoot,
    $PayloadPath,
    [IO.Compression.CompressionLevel]::Optimal,
    $false
)

$archive = [IO.Compression.ZipFile]::OpenRead($PayloadPath)
try {
    $archiveEntries = New-Object 'System.Collections.Generic.HashSet[string]' (
        [StringComparer]::OrdinalIgnoreCase
    )
    foreach ($entry in $archive.Entries) {
        [void]$archiveEntries.Add($entry.FullName.Replace("\", "/"))
    }
    $missing = @()
    foreach ($line in Get-Content -LiteralPath $manifestPath -Encoding UTF8) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        if ($line -notmatch '^[0-9a-fA-F]{64}  (.+)$') {
            throw "Invalid release manifest line: $line"
        }
        $relative = $Matches[1].Replace("\", "/")
        if (-not $archiveEntries.Contains($relative)) {
            $missing += $relative
        }
    }
    if ($missing.Count -gt 0) {
        throw "Payload archive is missing manifest files: $($missing -join ', ')"
    }
    if (-not $archiveEntries.Contains("MANIFEST.sha256")) {
        throw "Payload archive is missing MANIFEST.sha256."
    }
}
finally {
    $archive.Dispose()
}

Write-Host "Installer payload created: $PayloadPath"
