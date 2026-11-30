[CmdletBinding()]
param(
    [string]$Version = "1.2.28",
    [string]$Station1Source = "",
    [string]$Station2Source = "",
    [string]$Top1ModelSource = "",
    [string]$Top2ModelSource = "",
    [string]$MvsImportSource = "",
    [string]$OutputRoot = "",
    [string]$PythonExe = "python",
    [string]$PythonRuntimeSource = "",
    [string]$VcRedistSource = "",
    [string]$DotNetRuntimeSource = "",
    [string]$DotNetPackagesDirectory = "",
    [string]$WheelhouseSource = "",
    [switch]$SkipWheelhouse
)

$ErrorActionPreference = "Stop"

function Assert-Directory {
    param([string]$Path, [string]$Description)

    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        throw "$Description does not exist: $Path"
    }
}
function Assert-ModelPackage {
    param([string]$Path, [string]$Project)

    Assert-Directory $Path "$Project model package"
    $names = @(Get-ChildItem -LiteralPath $Path -File | Select-Object -ExpandProperty Name)
    $expected = @("deployment-manifest.json", "model-config.json", "model.onnx")
    $missing = @($expected | Where-Object { $_ -notin $names })
    $unexpected = @($names | Where-Object { $_ -notin $expected })
    if (($names.Count -ne $expected.Count) -or $missing.Count -or $unexpected.Count) {
        throw (
            "$Project model package is invalid: $Path; " +
            "expected files=[$($expected -join ', ')]; " +
            "actual files=[$($names -join ', ')]; " +
            "missing=[$($missing -join ', ')]; " +
            "unexpected=[$($unexpected -join ', ')]"
        )
    }
}
function Test-ExcludedDirectory {
    param([string]$Name)

    return (
        $Name -ieq "images" -or
        $Name -like "output*" -or
        $Name -in @(
            "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
            ".cache", "cache", "caches", "temp", "tmp", ".git", ".idea",
            ".tox", ".venv", "venv"
        )
    )
}

function Test-ExcludedFile {
    param([string]$Name)

    return (
        $Name -like "*.pyc" -or
        $Name -like "*.pyo" -or
        $Name -like "*.tmp" -or
        $Name -like "*.temp" -or
        $Name -like "*.bak" -or
        $Name -like "*.log" -or
        $Name -like "~*" -or
        $Name -ieq ".DS_Store"
    )
}

function Copy-FilteredTree {
    param([string]$Source, [string]$Destination)

    Assert-Directory $Source "Source directory"
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    foreach ($item in Get-ChildItem -LiteralPath $Source -Force) {
        if ($item.PSIsContainer) {
            if (-not (Test-ExcludedDirectory $item.Name)) {
                Copy-FilteredTree $item.FullName (Join-Path $Destination $item.Name)
            }
        }
        elseif (-not (Test-ExcludedFile $item.Name)) {
            Copy-Item -LiteralPath $item.FullName -Destination (Join-Path $Destination $item.Name)
        }
    }
}

function Copy-MvsPythonWrappers {
    param([string]$Source, [string]$Destination)

    Assert-Directory $Source "MVS MvImport directory"
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    foreach ($item in Get-ChildItem -LiteralPath $Source -File -Recurse) {
        if ($item.Extension -notin @(".py", ".pyi")) {
            continue
        }
        $relative = $item.FullName.Substring($Source.TrimEnd("\").Length).TrimStart("\")
        $target = Join-Path $Destination $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -LiteralPath $item.FullName -Destination $target
    }
}

function Assert-PythonRuntime {
    param([string]$Path)

    Assert-Directory $Path "Python runtime source"
    foreach ($relativePath in @(
        "python.exe",
        "pythonw.exe",
        "python311.dll",
        "Lib\venv\__init__.py",
        "Lib\ensurepip\__init__.py",
        "Lib\multiprocessing\popen_spawn_win32.py"
    )) {
        $requiredPath = Join-Path $Path $relativePath
        if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
            throw "Python runtime is incomplete; missing: $requiredPath"
        }
    }

    $runtimePython = Join-Path $Path "python.exe"
    $runtimeVersion = & $runtimePython -c "import multiprocessing.popen_spawn_win32, struct, sys, venv, ensurepip; print('%d.%d:%d' % (sys.version_info[0], sys.version_info[1], struct.calcsize('P') * 8))"
    if ($LASTEXITCODE -ne 0 -or "$runtimeVersion".Trim() -ne "3.11:64") {
        throw "Bundled Python runtime must be complete Python 3.11 x64: $Path"
    }
}

function Copy-PythonRuntimeTree {
    param(
        [string]$Source,
        [string]$Destination,
        [switch]$SourceValidated
    )

    if (-not $SourceValidated) {
        Assert-PythonRuntime $Source
    }
    New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    foreach ($item in Get-ChildItem -LiteralPath $Source -Force) {
        if ($item.PSIsContainer) {
            if ($item.Name -notin @("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache")) {
                Copy-PythonRuntimeTree $item.FullName (Join-Path $Destination $item.Name) -SourceValidated
            }
        }
        elseif ($item.Name -notlike "*.pyc" -and $item.Name -notlike "*.pyo") {
            Copy-Item -LiteralPath $item.FullName -Destination (Join-Path $Destination $item.Name)
        }
    }
}

function Invoke-Python {
    param([string[]]$Arguments)

    & $PythonExe @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Python command failed with exit code ${LASTEXITCODE}: $($Arguments -join ' ')"
    }
}

function Get-Sha256Hex {
    param([string]$Path)

    $stream = [IO.File]::OpenRead($Path)
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        return ([BitConverter]::ToString($sha256.ComputeHash($stream))).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $sha256.Dispose()
        $stream.Dispose()
    }
}

function Write-Manifest {
    param([string]$ReleaseRoot)

    $rootPrefix = $ReleaseRoot.TrimEnd("\") + "\"
    $manifestPath = Join-Path $ReleaseRoot "MANIFEST.sha256"
    $entries = @(
        Get-ChildItem -LiteralPath $ReleaseRoot -File -Force -Recurse |
            Where-Object { $_.FullName -ne $manifestPath } |
            ForEach-Object {
                $relative = $_.FullName.Substring($rootPrefix.Length).Replace("\", "/")
                $hash = Get-Sha256Hex $_.FullName
                "$hash  $relative"
            }
    )
    [Array]::Sort($entries, [StringComparer]::Ordinal)
    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    [IO.File]::WriteAllLines($manifestPath, $entries, $utf8NoBom)
}

function Get-DirectoryByteCount {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        return [Int64]0
    }
    [decimal]$total = 0
    foreach ($file in Get-ChildItem -LiteralPath $Path -File -Force -Recurse) {
        $total += [Int64]$file.Length
        if ($total -gt [Int64]::MaxValue) {
            throw "Directory byte count exceeds the supported 64-bit range: $Path"
        }
    }
    return [Int64]$total
}

function Write-InstallMetadata {
    param(
        [string]$ReleaseRoot,
        [string]$ReleaseVersion
    )

    $runtimePath = Join-Path $ReleaseRoot "config\runtime.json"
    $runtime = Get-Content -LiteralPath $runtimePath -Raw | ConvertFrom-Json
    $minFreeSpaceMb = $runtime.debug.min_free_space_mb
    if ($null -eq $minFreeSpaceMb -or $minFreeSpaceMb -is [bool]) {
        throw "runtime debug.min_free_space_mb must be a non-negative number."
    }
    try {
        [decimal]$minFreeSpaceMbValue = $minFreeSpaceMb
    }
    catch {
        throw "runtime debug.min_free_space_mb must be a non-negative number."
    }
    if ($minFreeSpaceMbValue -lt 0) {
        throw "runtime debug.min_free_space_mb must be a non-negative number."
    }

    [Int64]$releaseBytes = Get-DirectoryByteCount $ReleaseRoot
    [Int64]$wheelhouseBytes = Get-DirectoryByteCount (Join-Path $ReleaseRoot "wheelhouse")
    [decimal]$requiredValue = (
        [decimal]$releaseBytes +
        (3 * [decimal]$wheelhouseBytes) +
        (512 * 1024 * 1024)
    )
    [decimal]$minDataValue = $minFreeSpaceMbValue * 1024 * 1024
    if ($requiredValue -gt [Int64]::MaxValue -or $minDataValue -gt [Int64]::MaxValue) {
        throw "Install space metadata exceeds the supported 64-bit range."
    }

    $metadata = [ordered]@{
        version = $ReleaseVersion
        requiredProgramBytes = [Int64]$requiredValue
        minDataFreeBytes = [Int64]$minDataValue
    }
    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    [IO.File]::WriteAllText(
        (Join-Path $ReleaseRoot "install-metadata.json"),
        (($metadata | ConvertTo-Json -Depth 4) + "`n"),
        $utf8NoBom
    )
}

if ($Version -notmatch "^[0-9A-Za-z][0-9A-Za-z._-]*$") {
    throw "Version may contain only letters, digits, dots, underscores, and hyphens."
}

$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$DefaultVcRedistSource = Join-Path $ProjectRoot "work\authorized-downloads\packages\vc_redist.x64.exe"
if ([string]::IsNullOrWhiteSpace($VcRedistSource)) {
    $VcRedistSource = $DefaultVcRedistSource
}
$VcRedistSource = [IO.Path]::GetFullPath($VcRedistSource)
if (-not (Test-Path -LiteralPath $VcRedistSource -PathType Leaf)) {
    throw "Microsoft VC++ x64 Redistributable is missing: $VcRedistSource"
}
$DefaultDotNetRuntimeSource = Join-Path $ProjectRoot "work\authorized-downloads\packages"
if (
    [string]::IsNullOrWhiteSpace($DotNetRuntimeSource) -and
    (Test-Path -LiteralPath $DefaultDotNetRuntimeSource -PathType Container)
) {
    $DotNetRuntimeSource = $DefaultDotNetRuntimeSource
}
if (
    -not [string]::IsNullOrWhiteSpace($DotNetRuntimeSource) -and
    [string]::IsNullOrWhiteSpace($DotNetPackagesDirectory)
) {
    $DotNetPackagesDirectory = Join-Path $ProjectRoot "work\nuget-packages"
}
$BuildPython = & $PythonExe -c "import struct,sys; print('%d.%d:%d' % (sys.version_info[0], sys.version_info[1], struct.calcsize('P') * 8))"
if ($LASTEXITCODE -ne 0 -or "$BuildPython".Trim() -ne "3.11:64") {
    throw "Release wheelhouse must be built with Python 3.11 x64: $PythonExe"
}
if ([string]::IsNullOrWhiteSpace($PythonRuntimeSource)) {
    $PythonRuntimeSource = & $PythonExe -c "import sys; print(sys.base_prefix)"
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace("$PythonRuntimeSource")) {
        throw "Could not resolve the complete Python base runtime from: $PythonExe"
    }
}
$PythonRuntimeSource = [IO.Path]::GetFullPath($PythonRuntimeSource)
Assert-PythonRuntime $PythonRuntimeSource
if ([string]::IsNullOrWhiteSpace($Station1Source)) {
    $Station1Source = Join-Path $ProjectRoot "external\station1_algorithm"
}
if ([string]::IsNullOrWhiteSpace($Station2Source)) {
    $Station2Source = Join-Path $ProjectRoot "external\station2_algorithm"
}
if ([string]::IsNullOrWhiteSpace($Top1ModelSource)) {
    $Top1ModelSource = Join-Path $ProjectRoot "models\top1"
}
if ([string]::IsNullOrWhiteSpace($Top2ModelSource)) {
    $Top2ModelSource = Join-Path $ProjectRoot "models\top2"
}
if ([string]::IsNullOrWhiteSpace($MvsImportSource)) {
    $MvsImportSource = Join-Path $ProjectRoot "vendor\MVS\MvImport"
}
if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
    $OutputRoot = Join-Path $ProjectRoot "dist"
}
$OutputRoot = [IO.Path]::GetFullPath($OutputRoot)
$ReleaseName = "tongxun-inspection-$Version"
$TargetRoot = [IO.Path]::GetFullPath((Join-Path $OutputRoot $ReleaseName))
if ([IO.Path]::GetDirectoryName($TargetRoot).TrimEnd("\") -ine $OutputRoot.TrimEnd("\")) {
    throw "Release target must be a direct child of OutputRoot."
}

Assert-Directory $Station1Source "Station 1 algorithm source"
Assert-Directory $Station2Source "Station 2 algorithm source"
Assert-ModelPackage $Top1ModelSource "Top1"
Assert-ModelPackage $Top2ModelSource "Top2"
Assert-Directory $MvsImportSource "MVS MvImport source"
New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null
$StagingRoot = Join-Path $OutputRoot "$ReleaseName.staging-$([Guid]::NewGuid().ToString('N'))"
$BackupRoot = Join-Path $OutputRoot "$ReleaseName.backup-$([Guid]::NewGuid().ToString('N'))"

try {
    New-Item -ItemType Directory -Path $StagingRoot | Out-Null

    $AppRoot = Join-Path $StagingRoot "app"
    New-Item -ItemType Directory -Path $AppRoot | Out-Null
    & $PythonExe -c "import importlib.metadata as m; raise SystemExit(0 if any(d.metadata['Name'].lower() == 'build' for d in m.distributions()) else 1)"
    if ($LASTEXITCODE -eq 0) {
        Invoke-Python @("-m", "build", "--wheel", "--no-isolation", "--outdir", $AppRoot, $ProjectRoot)
    }
    else {
        Write-Host "Python build module is unavailable; using the offline pip wheel fallback."
        Invoke-Python @(
            "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
            "--no-index", "--no-cache-dir", "--wheel-dir", $AppRoot, $ProjectRoot
        )
    }

    Copy-FilteredTree $Station1Source (Join-Path $StagingRoot "external\station1_algorithm")
    Copy-FilteredTree $Station2Source (Join-Path $StagingRoot "external\station2_algorithm")
    Copy-FilteredTree $Top1ModelSource (Join-Path $StagingRoot "models\top1")
    Copy-FilteredTree $Top2ModelSource (Join-Path $StagingRoot "models\top2")
    Copy-MvsPythonWrappers $MvsImportSource (Join-Path $StagingRoot "vendor\MVS\MvImport")

    New-Item -ItemType Directory -Path (Join-Path $StagingRoot "config") | Out-Null
    Copy-Item -LiteralPath (Join-Path $ProjectRoot "config\runtime.json") -Destination (Join-Path $StagingRoot "config\runtime.json")
    # The migration engine requires a complete FTP template.  Keep the password
    # empty in a fresh release; configure_ftp_firewall.ps1 generates it only for
    # a genuinely new installation.  An upgrade merges the old credential file
    # first, so the field password is preserved verbatim.
    $FtpTemplate = [ordered]@{
        username = "station2_camera"
        password = ""
        port = 2121
        save_path = "data\picture\station2\incoming"
    } | ConvertTo-Json
    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    [IO.File]::WriteAllText((Join-Path $StagingRoot "config\ftp_credentials.json"), $FtpTemplate + "`n", $utf8NoBom)
    Copy-FilteredTree (Join-Path $ProjectRoot "scripts") (Join-Path $StagingRoot "scripts")
    Copy-FilteredTree (Join-Path $ProjectRoot "docs") (Join-Path $StagingRoot "docs")
    foreach ($fileName in @("README.md", "requirements-lock.txt", "run.bat", "run-service.bat")) {
        Copy-Item -LiteralPath (Join-Path $ProjectRoot $fileName) -Destination (Join-Path $StagingRoot $fileName)
    }

    $UiRoot = Join-Path $StagingRoot "ui"
    $uiPublishArguments = @{
        OutputDirectory = $UiRoot
    }
    if (-not [string]::IsNullOrWhiteSpace($DotNetRuntimeSource)) {
        $uiPublishArguments.NuGetSource = $DotNetRuntimeSource
    }
    if (-not [string]::IsNullOrWhiteSpace($DotNetPackagesDirectory)) {
        $uiPublishArguments.NuGetPackagesDirectory = $DotNetPackagesDirectory
    }
    & (Join-Path $PSScriptRoot "publish_dotnet_ui.ps1") @uiPublishArguments
    if (-not (Test-Path -LiteralPath (Join-Path $UiRoot "InspectionConsole.exe") -PathType Leaf)) {
        throw "Standalone .NET UI was not added to the release package."
    }

    $Wheelhouse = Join-Path $StagingRoot "wheelhouse"
    New-Item -ItemType Directory -Path $Wheelhouse | Out-Null
    if (-not [string]::IsNullOrWhiteSpace($WheelhouseSource)) {
        $WheelhouseSource = [IO.Path]::GetFullPath($WheelhouseSource)
        Copy-FilteredTree $WheelhouseSource $Wheelhouse
    }
    elseif (-not $SkipWheelhouse) {
        Invoke-Python @(
            "-m", "pip", "download", "--only-binary=:all:",
            "--dest", $Wheelhouse,
            "--requirement", (Join-Path $ProjectRoot "requirements-lock.txt")
        )
    }

    Copy-PythonRuntimeTree `
        $PythonRuntimeSource `
        (Join-Path $StagingRoot "prerequisites\python-runtime")
    $VcRedistDestination = Join-Path $StagingRoot "prerequisites\vc_redist.x64.exe"
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $VcRedistDestination) | Out-Null
    Copy-Item -LiteralPath $VcRedistSource -Destination $VcRedistDestination -Force

    $BundledRuntimeRoot = [IO.Path]::GetFullPath((Join-Path $StagingRoot "prerequisites\python-runtime")).TrimEnd("\")
    $imagesDirectories = @(
        Get-ChildItem -LiteralPath $StagingRoot -Directory -Recurse |
            Where-Object {
                $_.Name -ieq "images" -and
                -not $_.FullName.StartsWith($BundledRuntimeRoot + "\", [StringComparison]::OrdinalIgnoreCase)
            }
    )
    if ($imagesDirectories.Count -ne 0) {
        throw "Release contains a forbidden images directory: $($imagesDirectories[0].FullName)"
    }

    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    [IO.File]::WriteAllText((Join-Path $StagingRoot "VERSION"), "$Version`n", $utf8NoBom)
    Write-InstallMetadata $StagingRoot $Version
    Write-Manifest $StagingRoot

    if (Test-Path -LiteralPath $TargetRoot) {
        Move-Item -LiteralPath $TargetRoot -Destination $BackupRoot
    }
    try {
        Move-Item -LiteralPath $StagingRoot -Destination $TargetRoot
    }
    catch {
        if (Test-Path -LiteralPath $BackupRoot) {
            Move-Item -LiteralPath $BackupRoot -Destination $TargetRoot
        }
        throw
    }
    if (Test-Path -LiteralPath $BackupRoot) {
        Remove-Item -LiteralPath $BackupRoot -Recurse -Force
    }

    Write-Host "Release built: $TargetRoot"
}
finally {
    if (Test-Path -LiteralPath $StagingRoot) {
        Remove-Item -LiteralPath $StagingRoot -Recurse -Force
    }
    if ((Test-Path -LiteralPath $BackupRoot) -and (-not (Test-Path -LiteralPath $TargetRoot))) {
        Move-Item -LiteralPath $BackupRoot -Destination $TargetRoot
    }
}
