[CmdletBinding()]
param(
    [string]$OutputDirectory = "",
    [string]$NuGetSource = "",
    [string]$NuGetPackagesDirectory = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$ProjectFile = Join-Path $ProjectRoot "dotnet\InspectionConsole\InspectionConsole.csproj"
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $ProjectRoot "work\dotnet-publish"
}
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null

$restoreArguments = @(
    "restore", $ProjectFile,
    "--runtime", "win-x64",
    "--disable-parallel",
    "-p:NuGetAudit=false"
)
if (-not [string]::IsNullOrWhiteSpace($NuGetSource)) {
    $restoreArguments += @("--source", ([IO.Path]::GetFullPath($NuGetSource)))
}
if (-not [string]::IsNullOrWhiteSpace($NuGetPackagesDirectory)) {
    $restoreArguments += @("--packages", ([IO.Path]::GetFullPath($NuGetPackagesDirectory)))
}
$env:DOTNET_SKIP_FIRST_TIME_EXPERIENCE = "1"
$env:DOTNET_CLI_TELEMETRY_OPTOUT = "1"
$env:DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE = "1"
& dotnet @restoreArguments
if ($LASTEXITCODE -ne 0) {
    throw "dotnet restore failed with exit code $LASTEXITCODE"
}

& dotnet publish $ProjectFile `
    --configuration Release `
    --runtime win-x64 `
    --self-contained true `
    --no-restore `
    --output $OutputDirectory `
    -p:PublishSingleFile=true `
    -p:IncludeNativeLibrariesForSelfExtract=true `
    -p:DebugType=None `
    -p:DebugSymbols=false
if ($LASTEXITCODE -ne 0) {
    throw "dotnet publish failed with exit code $LASTEXITCODE"
}

$Executable = Join-Path $OutputDirectory "InspectionConsole.exe"
if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) {
    throw "Published executable was not created: $Executable"
}
Write-Host "Standalone UI published: $Executable"
