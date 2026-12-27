$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root

$Py = Join-Path $Root ".venv\Scripts\python.exe"
$PyI = Join-Path $Root ".venv\Scripts\pyinstaller.exe"

if (!(Test-Path $PyI)) {
    throw "未找到 $PyI，请先创建 .venv 并安装 dev 依赖。"
}

# 清洗当前进程 PATH，防止 PyInstaller 误抓 Anaconda/Miniconda 的旧版 OpenSSL DLL
$BasePrefix = (& $Py -c "import sys; print(sys.base_prefix)").Trim()
$PyDlls = Join-Path $BasePrefix "DLLs"
$CleanPathParts = $env:PATH -split ";" | Where-Object { $_ -and ($_ -notmatch "anaconda|miniconda") }
$env:PATH = (@($PyDlls, $BasePrefix) + $CleanPathParts) -join ";"
Write-Host "==> 已清洗构建 PATH，优先使用: $PyDlls"

# 备份已有本地 config.json（避免重打包清空用户密钥和快捷键，且绝不打包进同事分享包）
$ExistingCfg = Join-Path $Root "dist\config.json"
$CfgBackup = $null
if (Test-Path -LiteralPath $ExistingCfg) {
    $CfgBackup = [System.IO.File]::ReadAllText($ExistingCfg, [System.Text.Encoding]::UTF8)
    Write-Host "==> 已临时备份本地 dist\config.json（打包后自动恢复，不会进入分享包）"
}

Write-Host "==> 清理旧构建目录..."
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue (Join-Path $Root "build"), (Join-Path $Root "dist")

Write-Host "==> 开始 PyInstaller 打包..."
& $PyI --clean --noconfirm (Join-Path $Root "build.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败 ($LASTEXITCODE)" }

$ExePath = Join-Path $Root "dist\SolerTools.exe"
if (!(Test-Path $ExePath)) { throw "未生成 $ExePath" }

$SizeMB = [Math]::Round((Get-Item $ExePath).Length / 1MB, 2)
Write-Host "==> 打包成功: $ExePath ($SizeMB MB)"

if ($null -ne $CfgBackup) {
    [System.IO.File]::WriteAllText($ExistingCfg, $CfgBackup, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "==> 已恢复本地 dist\config.json"
}

Write-Host "==> 生成脱敏同事分享包..."
$ShareDir = Join-Path $Root "dist\_share_tmp"
New-Item -ItemType Directory -Path $ShareDir -Force | Out-Null
Copy-Item -LiteralPath $ExePath -Destination (Join-Path $ShareDir "SolerTools.exe") -Force
Copy-Item -LiteralPath (Join-Path $Root "config.example.json") -Destination (Join-Path $ShareDir "config.json") -Force

$Readme = @"
SolerTools v1.0.0（绿色便携版）
========================================

【使用说明】
1. 把整个文件夹放到桌面或 D 盘（不要放 Program Files），双击「SolerTools.exe」即可。
2. 首次启动会自动在同目录生成 config.json；若无写权限会自动回退到 %LOCALAPPDATA%\SolerTools。
3. 本分享包已清空所有个人 API 密钥。如需使用语音输入或中译英，请在主面板「截图标注」页填入自己的密钥，保存立即生效，无需重启。
4. 默认全局快捷键（均可在主面板自定义）：
   - 开始截图：Alt+A
   - 护眼舒适档切换：Ctrl+Alt+G
   - 手动同步当前文件对话框目录：Ctrl+Alt+D
5. 点击窗口右上角 X 会收进右下角系统托盘常驻后台；右键托盘图标「退出」可彻底退出并自动还原屏幕色彩。
6. 无需管理员权限，不强制复制自身或静默写入注册表；开机自启可按需勾选。
"@
Set-Content -LiteralPath (Join-Path $ShareDir "使用说明.txt") -Value $Readme -Encoding UTF8

$ZipPath = Join-Path $Root "dist\SolerTools_同事分享包.zip"
Compress-Archive -Path "$ShareDir\*" -DestinationPath $ZipPath -Force
Remove-Item -Recurse -Force $ShareDir

$ZipMB = [Math]::Round((Get-Item $ZipPath).Length / 1MB, 2)
Write-Host "==> 同事分享包已生成: $ZipPath ($ZipMB MB)"
