[CmdletBinding()]
param(
    [string]$InstallRoot = (Split-Path -Parent $PSScriptRoot),
    [switch]$StaticOnly,
    [switch]$AllowMigratedConfiguration,
    [string[]]$ForbiddenRoot = @()
)

$ErrorActionPreference = "Stop"
$InstallRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd("\")
$ForbiddenRoot = @(
    foreach ($rootGroup in $ForbiddenRoot) {
        foreach ($root in $rootGroup.Split(@('|'), [StringSplitOptions]::RemoveEmptyEntries)) {
            if (-not [string]::IsNullOrWhiteSpace($root)) {
                $root
            }
        }
    }
)
$Errors = New-Object System.Collections.Generic.List[string]
$Warnings = New-Object System.Collections.Generic.List[string]

function Add-CheckError {
    param([string]$Message)
    $Errors.Add($Message)
    Write-Host "FAIL: $Message" -ForegroundColor Red
}

function Add-CheckWarning {
    param([string]$Message)
    $Warnings.Add($Message)
    Write-Host "REQUIRED-BEFORE-FIELD: $Message" -ForegroundColor Yellow
}

function Test-RequiredFile {
    param([string]$Path, [string]$Description)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        Add-CheckError "$Description missing: $Path"
        return $false
    }
    return $true
}

function Resolve-ReleasePath {
    param([string]$Value)
    if ([IO.Path]::IsPathRooted($Value)) {
        return [IO.Path]::GetFullPath($Value)
    }
    return [IO.Path]::GetFullPath((Join-Path $InstallRoot $Value))
}

function Test-WritableDirectory {
    param([string]$Path)
    try {
        New-Item -ItemType Directory -Force -Path $Path | Out-Null
        $probe = Join-Path $Path (".tongxun-write-test-{0}.tmp" -f [Guid]::NewGuid().ToString("N"))
        [IO.File]::WriteAllText($probe, "ok")
        Remove-Item -LiteralPath $probe -Force
        Write-Host "PASS: writable directory $Path"
    }
    catch {
        Add-CheckError "Directory is not writable: $Path ($($_.Exception.Message))"
    }
}

function Test-ForbiddenJsonValue {
    param(
        [object]$Value,
        [string]$FieldPath,
        [string]$RelativeFile,
        [string[]]$Roots
    )

    if ($Value -is [string]) {
        try {
            if (-not [IO.Path]::IsPathRooted($Value)) {
                return
            }
            $candidate = [IO.Path]::GetFullPath($Value).TrimEnd("\")
        }
        catch {
            return
        }
        foreach ($root in $Roots) {
            if ([string]::IsNullOrWhiteSpace($root)) {
                continue
            }
            $forbidden = [IO.Path]::GetFullPath($root).TrimEnd("\")
            if (
                [string]::Equals($candidate, $forbidden, [StringComparison]::OrdinalIgnoreCase) -or
                $candidate.StartsWith($forbidden + "\", [StringComparison]::OrdinalIgnoreCase)
            ) {
                Add-CheckError "$RelativeFile`: $FieldPath references forbidden root $forbidden (value: $Value)"
            }
        }
        return
    }
    if ($Value -is [System.Collections.IEnumerable] -and $Value -isnot [pscustomobject]) {
        $index = 0
        foreach ($item in $Value) {
            Test-ForbiddenJsonValue $item "$FieldPath`[$index`]" $RelativeFile $Roots
            $index++
        }
        return
    }
    if ($Value -is [pscustomobject]) {
        foreach ($property in $Value.PSObject.Properties) {
            Test-ForbiddenJsonValue $property.Value "$FieldPath.$($property.Name)" $RelativeFile $Roots
        }
    }
}

function Test-ForbiddenJsonRoots {
    param([string]$Root, [string[]]$Roots)

    if ($Roots.Count -eq 0) {
        return
    }
    foreach ($jsonFile in Get-ChildItem -LiteralPath $Root -Filter "*.json" -File -Recurse) {
        try {
            $value = Get-Content -Raw -LiteralPath $jsonFile.FullName -Encoding UTF8 | ConvertFrom-Json
        }
        catch {
            Add-CheckError "JSON cannot be loaded for forbidden-root validation: $($jsonFile.FullName) ($($_.Exception.Message))"
            continue
        }
        $relative = $jsonFile.FullName.Substring($Root.Length).TrimStart("\").Replace("\", "/")
        Test-ForbiddenJsonValue $value '$' $relative $Roots
    }
}

$ManifestPath = Join-Path $InstallRoot "MANIFEST.sha256"
$ManifestVerifier = Join-Path $InstallRoot "scripts\verify_manifest.py"
$PythonExe = if ($StaticOnly) {
    Join-Path $InstallRoot "prerequisites\python-runtime\python.exe"
}
else {
    Join-Path $InstallRoot ".venv\Scripts\python.exe"
}
$ConfigPath = Join-Path $InstallRoot "config\runtime.json"
$ServiceLauncher = Join-Path $InstallRoot "run-service.bat"
$DependencyDetector = Join-Path $InstallRoot "scripts\detect_machine_dependencies.ps1"

$manifestReady = (Test-RequiredFile $ManifestPath "MANIFEST.sha256")
$manifestReady = (Test-RequiredFile $ManifestVerifier "verify_manifest.py") -and $manifestReady
$pythonDescription = if ($StaticOnly) { "Bundled Python" } else { "Installed Python" }
$pythonReady = Test-RequiredFile $PythonExe $pythonDescription

try {
    $OperatingSystem = Get-CimInstance Win32_OperatingSystem
    Write-Host "DIAGNOSTIC: Windows version: $($OperatingSystem.Caption) $($OperatingSystem.Version)"
    Write-Host "DIAGNOSTIC: Windows build: $($OperatingSystem.BuildNumber) $($OperatingSystem.OSArchitecture)"
}
catch {
    Write-Host "DIAGNOSTIC: Windows version: $([Environment]::OSVersion.VersionString)"
    Write-Host "DIAGNOSTIC: Windows build: unavailable ($($_.Exception.Message))"
}
try {
    $Processor = Get-CimInstance Win32_Processor | Select-Object -First 1
    Write-Host "DIAGNOSTIC: CPU: $($Processor.Name)"
}
catch {
    Write-Host "DIAGNOSTIC: CPU: unavailable ($($_.Exception.Message))"
}
$VcRuntimePath = Join-Path $env:WINDIR "System32\msvcp140.dll"
if (Test-Path -LiteralPath $VcRuntimePath -PathType Leaf) {
    $VcRuntimeVersion = (Get-Item -LiteralPath $VcRuntimePath).VersionInfo.FileVersion
    Write-Host "DIAGNOSTIC: VC runtime: $VcRuntimeVersion ($VcRuntimePath)"
}
else {
    Write-Host "DIAGNOSTIC: VC runtime: missing ($VcRuntimePath)"
}

if ($manifestReady -and $pythonReady) {
    $manifestOutput = @(& $PythonExe $ManifestVerifier $InstallRoot 2>&1 | ForEach-Object { "$_" })
    # The installer deliberately excludes .venv from staging and rebuilds it
    # at the final path. Its contents are checked separately by import checks.
    $ignoredExtras = "^(missing|modified|extra): \.venv/|^extra: logs/|^extra: .*/__pycache__/.*\.(pyc|pyo)$|^extra: \.tongxun-install-root$|^modified: config/runtime\.json$"
    $migratedConfigurationChange = "^(modified|extra): (config/ftp_credentials\.json|external/station[12]_algorithm/config[12]\.json)$"
    $manifestProblems = @(
        $manifestOutput | Where-Object {
            $_ -notmatch $ignoredExtras -and
            $_ -notmatch "^Manifest verified:" -and
            -not ($AllowMigratedConfiguration -and $_ -match $migratedConfigurationChange)
        }
    )
    if ($manifestProblems.Count -gt 0) {
        foreach ($problem in $manifestProblems) {
            Add-CheckError "Manifest: $problem"
        }
    }
    else {
        Write-Host "PASS: release manifest"
    }
}

$configReady = Test-RequiredFile $ConfigPath "runtime.json"
Test-RequiredFile $ServiceLauncher "run-service.bat" | Out-Null
Test-RequiredFile $DependencyDetector "detect_machine_dependencies.ps1" | Out-Null
$Config = $null
if ($configReady) {
    try {
        $Config = Get-Content -Raw -LiteralPath $ConfigPath -Encoding UTF8 | ConvertFrom-Json
        if ($Config.plc.enabled -isnot [bool]) {
            Add-CheckError "plc.enabled must be true or false"
        }
        else {
            Write-Host "PASS: plc.enabled=$($Config.plc.enabled.ToString().ToLowerInvariant())"
        }
    }
    catch {
        Add-CheckError "runtime.json cannot be loaded: $($_.Exception.Message)"
    }
}

if ($pythonReady -and -not $StaticOnly) {
    & $PythonExe -c "import multiprocessing.popen_spawn_win32, cv2, numpy, PIL, onnxruntime, pymodbus, tongxun_inspection, tongxun_inspection.service, tongxun_inspection.http_api"
    if ($LASTEXITCODE -ne 0) {
        Add-CheckError "Python dependency import failed"
    }
    else {
        Write-Host "PASS: Python dependencies"
    }

    $SpawnCheck = Join-Path $InstallRoot "scripts\spawn_runtime_check.py"
    if (Test-RequiredFile $SpawnCheck "spawn_runtime_check.py") {
        & $PythonExe $SpawnCheck
        if ($LASTEXITCODE -ne 0) {
            Add-CheckError "Windows multiprocessing spawn check failed"
        }
        else {
            Write-Host "PASS: Windows multiprocessing spawn"
        }
    }
}

if ($null -ne $Config) {
    $Station1Root = Resolve-ReleasePath ([string]$Config.station1.algorithm_root)
    $Top1ModelRoot = Resolve-ReleasePath ([string]$Config.station1.top1_model_package)
    $Top2ModelRoot = Resolve-ReleasePath ([string]$Config.station1.top2_model_package)
    $Station2Root = Resolve-ReleasePath ([string]$Config.station2.algorithm_root)
    $MvsImportRoot = Resolve-ReleasePath ([string]$Config.station1.mvs_import_dir)
    Test-RequiredFile (Join-Path $Station1Root "station1_cover_classifier_router.py") "Station 1 algorithm" | Out-Null
    foreach ($ModelRoot in @($Top1ModelRoot, $Top2ModelRoot)) {
        Test-RequiredFile (Join-Path $ModelRoot "model.onnx") "Hole model ONNX" | Out-Null
        Test-RequiredFile (Join-Path $ModelRoot "model-config.json") "Hole model config" | Out-Null
        Test-RequiredFile (Join-Path $ModelRoot "deployment-manifest.json") "Hole model manifest" | Out-Null
    }
    Test-RequiredFile (Join-Path $Station2Root "cover_detector.py") "Station 2 algorithm" | Out-Null
    Test-RequiredFile (Join-Path $Station2Root "config1.json") "Station 2 config1" | Out-Null
    Test-RequiredFile (Join-Path $Station2Root "config2.json") "Station 2 config2" | Out-Null
    Test-RequiredFile (Join-Path $MvsImportRoot "MvCameraControl_class.py") "MVS Python wrapper" | Out-Null

    Test-WritableDirectory ([string]$Config.data_root)
    Test-WritableDirectory ([string]$Config.output_root)
    Test-WritableDirectory ([string]$Config.station2.incoming_dir)
    Test-WritableDirectory ([string]$Config.station2.processing_dir)
    Test-WritableDirectory ([string]$Config.station2.error_dir)
    Test-WritableDirectory ([string]$Config.logging.directory)

    if (-not $StaticOnly) {
        $DependencyJson = & $DependencyDetector -ExistingFtpToolPath ([string]$Config.ftp.server_tool)
        $Dependencies = $DependencyJson | ConvertFrom-Json
        $FtpTool = [string]$Dependencies.ftpToolPath
        if (-not [bool]$Dependencies.scmvsDetected) {
            Add-CheckWarning "SCMVS FTP tool path is not configured"
        }
        else {
            Write-Host "PASS: SCMVS FTP tool $FtpTool"
        }
        if (-not [bool]$Dependencies.mvsDetected) {
            Add-CheckWarning "MVS runtime DLL/driver must be installed from the camera vendor"
        }
        else {
            Write-Host "PASS: MVS runtime $([string]$Dependencies.mvsRuntimeDll)"
        }
    }
}

Test-ForbiddenJsonRoots $InstallRoot $ForbiddenRoot

Write-Host "Release check complete: $($Errors.Count) error(s), $($Warnings.Count) field prerequisite(s)."
if ($Errors.Count -gt 0) {
    exit 1
}
exit 0
