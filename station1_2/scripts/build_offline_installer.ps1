[CmdletBinding()]
param(
    [string]$Version = "1.2.28",
    [string]$PythonExe = "",
    [string]$PythonRuntimeSource = "",
    [string]$DotNetRuntimeSource = "",
    [string]$VcRedistSource = "",
    [string]$WheelhouseSource = "",
    [string]$WorkRoot = "",
    [string]$OutputDirectory = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
if ([string]::IsNullOrWhiteSpace($WorkRoot)) {
    $WorkRoot = Join-Path $ProjectRoot "work\offline-installer"
}
$WorkRoot = [IO.Path]::GetFullPath($WorkRoot)
if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    $PythonExe = Join-Path $env:APPDATA "uv\python\cpython-3.11.15-windows-x86_64-none\python.exe"
}
if ([string]::IsNullOrWhiteSpace($DotNetRuntimeSource)) {
    $DotNetRuntimeSource = Join-Path $ProjectRoot "work\authorized-downloads\packages"
}
if ([string]::IsNullOrWhiteSpace($VcRedistSource)) {
    $VcRedistSource = Join-Path $ProjectRoot "work\authorized-downloads\packages\vc_redist.x64.exe"
}
if ([string]::IsNullOrWhiteSpace($WheelhouseSource)) {
    $WheelhouseSource = Join-Path $ProjectRoot "work\authorized-downloads\wheelhouse"
}
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path (Split-Path -Parent $WorkRoot) "installer"
}
$PythonExe = [IO.Path]::GetFullPath($PythonExe)
if ([string]::IsNullOrWhiteSpace($PythonRuntimeSource)) {
    $PythonRuntimeSource = Split-Path -Parent $PythonExe
}
$PythonRuntimeSource = [IO.Path]::GetFullPath($PythonRuntimeSource)
$DotNetRuntimeSource = [IO.Path]::GetFullPath($DotNetRuntimeSource)
$VcRedistSource = [IO.Path]::GetFullPath($VcRedistSource)
$WheelhouseSource = [IO.Path]::GetFullPath($WheelhouseSource)
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)

if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw "Required installer build file is missing: $PythonExe"
}
if (-not (Test-Path -LiteralPath $PythonRuntimeSource -PathType Container)) {
    throw "Complete Python runtime source is missing: $PythonRuntimeSource"
}
if (-not (Test-Path -LiteralPath $DotNetRuntimeSource -PathType Container)) {
    throw "Offline .NET runtime source is missing: $DotNetRuntimeSource"
}
if (-not (Test-Path -LiteralPath $VcRedistSource -PathType Leaf)) {
    throw "Microsoft VC++ x64 Redistributable is missing: $VcRedistSource"
}
if (-not (Test-Path -LiteralPath $WheelhouseSource -PathType Container)) {
    throw "Offline Python wheelhouse is missing: $WheelhouseSource"
}
$VcRedistSignature = Get-AuthenticodeSignature -LiteralPath $VcRedistSource
if (
    $VcRedistSignature.Status -ne [Management.Automation.SignatureStatus]::Valid -or
    $null -eq $VcRedistSignature.SignerCertificate -or
    $VcRedistSignature.SignerCertificate.Subject -notmatch "(^|, )CN=Microsoft Corporation(,|$)"
) {
    throw "VC++ Redistributable must have a valid Microsoft Corporation signature: $VcRedistSource"
}
$pythonVersion = & $PythonExe -c "import struct,sys; print('%d.%d:%d' % (sys.version_info[0], sys.version_info[1], struct.calcsize('P') * 8))"
if ($LASTEXITCODE -ne 0 -or "$pythonVersion".Trim() -ne "3.11:64") {
    throw "Installer must be built with Python 3.11 x64."
}

$ReleaseOutput = Join-Path $WorkRoot "release"
$NuGetPackages = Join-Path $WorkRoot "nuget-packages"
New-Item -ItemType Directory -Force -Path $ReleaseOutput, $NuGetPackages, $OutputDirectory | Out-Null
& (Join-Path $PSScriptRoot "build_release.ps1") `
    -Version $Version `
    -PythonExe $PythonExe `
    -PythonRuntimeSource $PythonRuntimeSource `
    -VcRedistSource $VcRedistSource `
    -WheelhouseSource $WheelhouseSource `
    -DotNetRuntimeSource $DotNetRuntimeSource `
    -DotNetPackagesDirectory $NuGetPackages `
    -OutputRoot $ReleaseOutput
if ($LASTEXITCODE -ne 0) {
    throw "Release build failed with exit code $LASTEXITCODE"
}

$ReleaseRoot = Join-Path $ReleaseOutput "tongxun-inspection-$Version"
$Payload = Join-Path $WorkRoot "payload.zip"
& (Join-Path $PSScriptRoot "create_release_payload.ps1") `
    -ReleaseRoot $ReleaseRoot `
    -PayloadPath $Payload
if ($LASTEXITCODE -ne 0) {
    throw "Installer payload build failed with exit code $LASTEXITCODE"
}
if (-not (Test-Path -LiteralPath $Payload -PathType Leaf)) {
    throw "Installer payload was not created."
}

$InstallerProject = Join-Path $ProjectRoot "dotnet\InspectionInstaller\InspectionInstaller.csproj"
$payloadProperty = "-p:PayloadPath=$Payload"
& dotnet restore $InstallerProject `
    --runtime win-x64 `
    --source $DotNetRuntimeSource `
    --packages $NuGetPackages `
    --disable-parallel `
    -p:NuGetAudit=false `
    $payloadProperty
if ($LASTEXITCODE -ne 0) {
    throw "Installer restore failed with exit code $LASTEXITCODE"
}

$PublishRoot = Join-Path $WorkRoot "publish"
& dotnet publish $InstallerProject `
    --configuration Release `
    --runtime win-x64 `
    --self-contained true `
    --no-restore `
    --output $PublishRoot `
    -p:PublishSingleFile=true `
    -p:IncludeNativeLibrariesForSelfExtract=true `
    -p:DebugType=None `
    -p:DebugSymbols=false `
    $payloadProperty
if ($LASTEXITCODE -ne 0) {
    throw "Installer publish failed with exit code $LASTEXITCODE"
}

$PublishedInstaller = Join-Path $PublishRoot "TongxunInspectionSetup.exe"
$FinalInstaller = Join-Path $OutputDirectory "减震器双工位检测软件安装包-$Version.exe"
if (-not (Test-Path -LiteralPath $PublishedInstaller -PathType Leaf)) {
    throw "Published installer executable is missing: $PublishedInstaller"
}
Copy-Item -LiteralPath $PublishedInstaller -Destination $FinalInstaller -Force
$hash = (Get-FileHash -LiteralPath $FinalInstaller -Algorithm SHA256).Hash
Write-Host "Offline installer built: $FinalInstaller"
Write-Host "SHA256: $hash"
