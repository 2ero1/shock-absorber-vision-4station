#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$InstallRoot,
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
$installRoot = [IO.Path]::GetFullPath($InstallRoot).TrimEnd('\')
$configPath = Join-Path $installRoot 'config\station4.json'
$pythonPath = Join-Path $installRoot 'prerequisites\python-runtime\python.exe'
$detailPath = Join-Path $installRoot 'firewall_setup.log'
$rules = @('CLASER Station4 Modbus TCP', 'CLASER Station4 MVS GigE UDP')
$detail = New-Object System.Collections.Generic.List[string]

function Remove-OwnedRules {
    foreach ($name in $rules) {
        try {
            if (Get-Command Get-NetFirewallRule -ErrorAction SilentlyContinue) {
                Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
            }
        } catch { $detail.Add("PowerShell删除规则失败：$name；$($_.Exception.Message)") }
        & netsh advfirewall firewall delete rule name="$name" | Out-Null
    }
}

function Add-NetshRule {
    param([string]$Name, [string]$Protocol, [string]$LocalPort, [string]$Program, [string]$RemoteIp)
    $netshArgs = @('advfirewall','firewall','add','rule',"name=$Name",'dir=in','action=allow',"protocol=$Protocol",'profile=private')
    if ($LocalPort) { $netshArgs += "localport=$LocalPort" }
    if ($Program) { $netshArgs += "program=$Program" }
    if ($RemoteIp) { $netshArgs += "remoteip=$RemoteIp" }
    & netsh @netshArgs | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "netsh添加规则失败：$Name，退出码=$LASTEXITCODE" }
    $detail.Add("已用netsh添加规则：$Name")
}

function Add-InboundRule {
    param([string]$Name, [string]$Protocol, [int]$LocalPort = 0, [string]$Program = '', [string]$RemoteIp = '')
    try {
        if (-not (Get-Command New-NetFirewallRule -ErrorAction SilentlyContinue)) { throw '系统没有New-NetFirewallRule命令' }
        $params = @{ DisplayName=$Name; Direction='Inbound'; Action='Allow'; Protocol=$Protocol; Profile='Private'; Description='CLASER工位4受限通信规则' }
        if ($LocalPort -gt 0) { $params.LocalPort = $LocalPort }
        if ($Program) { $params.Program = $Program }
        if ($RemoteIp) { $params.RemoteAddress = $RemoteIp }
        New-NetFirewallRule @params | Out-Null
        $detail.Add("已用PowerShell添加规则：$Name")
    }
    catch {
        $detail.Add("PowerShell添加规则失败，改用netsh：$Name；$($_.Exception.Message)")
        Add-NetshRule $Name $Protocol $(if($LocalPort -gt 0){$LocalPort}else{''}) $Program $RemoteIp
    }
}

try {
    Remove-OwnedRules
    if ($Remove) {
        $detail.Add('已移除工位4自有防火墙规则。')
        $detail | Set-Content -LiteralPath $detailPath -Encoding UTF8
        Write-Output '工位4防火墙规则已移除。'
        exit 0
    }
    if (-not (Test-Path -LiteralPath $configPath -PathType Leaf)) { throw "工位4配置不存在：$configPath" }
    $cfg = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($null -ne $cfg.plc -and [bool]$cfg.plc.enabled) {
        $port = [int]$cfg.plc.port
        if ($port -lt 1 -or $port -gt 65535) { throw "Modbus端口无效：$port" }
        Add-InboundRule 'CLASER Station4 Modbus TCP' 'TCP' $port
    }
    $cameraIp = [string]$cfg.camera_ip
    if ($cameraIp -match '^\d{1,3}(\.\d{1,3}){3}$' -and (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
        Add-InboundRule 'CLASER Station4 MVS GigE UDP' 'UDP' 0 $pythonPath $cameraIp
    } else {
        $detail.Add("未创建MVS规则：相机IP或Python路径无效；IP=$cameraIp；Python=$pythonPath")
    }
    $detail.Add('防火墙规则配置完成；未关闭Windows防火墙。')
    $detail | Set-Content -LiteralPath $detailPath -Encoding UTF8
    Write-Output '工位4防火墙规则已配置；未关闭Windows防火墙。'
}
catch {
    $detail.Add("防火墙配置失败：$($_.Exception.Message)")
    $detail | Set-Content -LiteralPath $detailPath -Encoding UTF8
    throw
}
