#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [int]$Port = 2000,
    [string]$RemoteAddress = "192.168.6.6"
)

$ErrorActionPreference = "Stop"
$RuleName = "Tongxun Modbus TCP Server 2000"

Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue |
    Remove-NetFirewallRule -ErrorAction Stop
New-NetFirewallRule `
    -DisplayName $RuleName `
    -Description "Tongxun inspection Modbus TCP server for PLC" `
    -Direction Inbound `
    -Action Allow `
    -Protocol TCP `
    -LocalPort $Port `
    -RemoteAddress $RemoteAddress `
    -Profile Private | Out-Null

Write-Host "Modbus firewall rule ready: $RuleName"
