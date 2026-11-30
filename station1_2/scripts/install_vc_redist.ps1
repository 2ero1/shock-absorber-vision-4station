[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$InstallerPath,
    [string[]]$InstallerArguments = @("/install", "/quiet", "/norestart")
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $InstallerPath -PathType Leaf)) {
    throw "VC++ runtime installer does not exist: $InstallerPath"
}

$process = Start-Process `
    -FilePath $InstallerPath `
    -ArgumentList $InstallerArguments `
    -Wait `
    -PassThru `
    -WindowStyle Hidden

switch ($process.ExitCode) {
    0 {
        Write-Host "VC_REDIST_RESULT:installed"
    }
    1638 {
        Write-Host "VC_REDIST_RESULT:already-installed"
    }
    3010 {
        Write-Host "VC_REDIST_RESULT:installed"
        Write-Host "RESTART_REQUIRED:VC++ runtime"
    }
    default {
        throw "VC++ runtime installer failed with exit code $($process.ExitCode)."
    }
}
