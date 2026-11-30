#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [string]$ConfigPath = "",
    [int]$Port = 0,
    [string]$RemoteAddress = "192.168.6.102",
    [string]$FtpTool = "",
    [switch]$LaunchFtpTool
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($ConfigPath)) {
    $ConfigPath = Join-Path $ProjectRoot "config\runtime.json"
}
$ConfigPath = [IO.Path]::GetFullPath($ConfigPath)
if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
    throw "Runtime configuration not found: $ConfigPath"
}
$Runtime = Get-Content -Raw -LiteralPath $ConfigPath -Encoding UTF8 | ConvertFrom-Json
if ($Port -eq 0) {
    $Port = [int]$Runtime.ftp.listen_port
}
if ([string]::IsNullOrWhiteSpace($FtpTool)) {
    $FtpTool = [string]$Runtime.ftp.server_tool
}
$CredentialPath = Join-Path $ProjectRoot "config\ftp_credentials.json"
$RuleName = "Tongxun Station2 FTP $Port"
$Incoming = [string]$Runtime.station2.incoming_dir

foreach ($directory in @(
    $Incoming,
    [string]$Runtime.station2.processing_dir,
    [string]$Runtime.station2.error_dir,
    [string]$Runtime.output_root
)) {
    New-Item -ItemType Directory -Force -Path $directory | Out-Null
}

if (Test-Path -LiteralPath $CredentialPath -PathType Leaf) {
    $ExistingCredential = Get-Content -Raw -LiteralPath $CredentialPath -Encoding UTF8 | ConvertFrom-Json
    $password = [string]$ExistingCredential.password
    $credentialUsername = [string]$ExistingCredential.username
    if (-not [string]::IsNullOrWhiteSpace($credentialUsername)) {
        $username = $credentialUsername
    }
    else {
        $username = [string]$Runtime.ftp.username
    }
}
else {
    $username = [string]$Runtime.ftp.username
}
if ([string]::IsNullOrWhiteSpace($password)) {
    $bytes = New-Object byte[] 12
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    }
    finally {
        $rng.Dispose()
    }
    $password = ([Convert]::ToBase64String($bytes) -replace "[/+]", "A") + "!7"
}
$CredentialPayload = [ordered]@{
    username = $username
    password = $password
    port = $Port
    save_path = $Incoming
}
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText(
    $CredentialPath,
    (($CredentialPayload | ConvertTo-Json) + [Environment]::NewLine),
    $Utf8NoBom
)

Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue |
    Remove-NetFirewallRule -ErrorAction Stop
New-NetFirewallRule `
    -DisplayName $RuleName `
    -Description "Station 2 camera FTP image upload" `
    -Direction Inbound `
    -Action Allow `
    -Protocol TCP `
    -LocalPort $Port `
    -RemoteAddress $RemoteAddress `
    -Profile Private | Out-Null

Write-Host "FTP firewall rule ready: $RuleName"
Write-Host "FTP receive directory: $Incoming"
Write-Host "FTP credentials file: $CredentialPath"

if ($LaunchFtpTool) {
    if ([string]::IsNullOrWhiteSpace($FtpTool)) {
        throw "SCMVS FTP tool path is not configured."
    }
    if (-not (Test-Path -LiteralPath $FtpTool -PathType Leaf)) {
        throw "SCMVS FTP tool not found: $FtpTool"
    }
    Start-Process -FilePath $FtpTool
}
