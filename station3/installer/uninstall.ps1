param([switch]$IsolatedTest)
$ErrorActionPreference = 'Stop'
$installRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$programExe = Join-Path $installRoot 'app\Station3OperatorPreview.exe'
$marker = Join-Path $installRoot 'INSTALL_INFO.txt'
if (-not (Test-Path -LiteralPath $marker -PathType Leaf) -or -not (Get-Content -LiteralPath $marker -Raw -Encoding UTF8).Contains('Product=Zhihui Station3 Vision')) { throw '卸载失败：目录不是已识别的工位3安装目录。' }

Get-Process -Name 'Station3OperatorPreview' -ErrorAction SilentlyContinue | ForEach-Object {
    try {
        if ($_.Path -and ([IO.Path]::GetFullPath($_.Path)).StartsWith([IO.Path]::GetFullPath($installRoot), [StringComparison]::OrdinalIgnoreCase)) {
            Stop-Process -Id $_.Id -Force
        }
    } catch { }
}

if (-not $IsolatedTest) {
$desktopLinks = @('Station3 Vision.lnk','减震器第三工位.lnk','减震器工位3.lnk') | ForEach-Object { Join-Path ([Environment]::GetFolderPath('Desktop')) $_ }
$startMenuLinks = @(
    (Join-Path (Join-Path ([Environment]::GetFolderPath('Programs')) 'ZhihuiVision') 'Station3 Vision.lnk'),
    (Join-Path (Join-Path ([Environment]::GetFolderPath('Programs')) '智惠减震器') '工位3检测控制台.lnk')
)
$startupLink = Join-Path ([Environment]::GetFolderPath('Startup')) 'Station3 Vision.lnk'
foreach($link in $desktopLinks + $startMenuLinks){ Remove-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue }
Remove-Item -LiteralPath $startupLink -Force -ErrorAction SilentlyContinue
Remove-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'ZhihuiStation3Vision' -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ZhihuiStation3Vision' -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\ZhihuiStation3' -Recurse -Force -ErrorAction SilentlyContinue

}

$programItems = @(
    'app', 'python-runtime', 'station3_app', 'models', 'vendor', 'samples',
    'config.json', 'python_env.txt', 'DEPLOYMENT_README.txt', 'VERSION.txt', 'INSTALL_INFO.txt'
)
foreach ($item in $programItems) {
    $path = Join-Path $installRoot $item
    Remove-Item -LiteralPath $path -Recurse -Force -ErrorAction SilentlyContinue
}

$self = $MyInvocation.MyCommand.Path
Remove-Item -LiteralPath $self -Force -ErrorAction SilentlyContinue
if (Test-Path -LiteralPath $self) {
    Write-Warning '程序文件已卸载，但卸载脚本未能自清理；data 与 _upgrade_backup 目录已保留。'
} else {
    Write-Host '程序文件已卸载。data 与 _upgrade_backup 目录已保留。'
}
