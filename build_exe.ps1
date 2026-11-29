# API砖家 ZhuanJia —— 构建脚本
# 输出目录布局：
#   dist/
#   ├── API-Expert.exe        ← Launcher（根入口）
#   ├── portable              ← 便携标志
#   ├── Program/
#   │   └── ZhuanJia/         ← 主程序 onedir
#   │       ├── ZhuanJia.exe
#   │       ├── dashboard/
#   │       └── ...
#   └── Data/                 ← 用户数据（运行时自动填充）
# 用法: powershell -ExecutionPolicy Bypass -File build_exe.ps1 [-SkipInstaller]
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$dist = "$root\dist"
$programDir = "$dist\Program"
$dataDir = "$dist\Data"

Write-Host "==> 1/5 生成图标" -ForegroundColor Cyan
python -I scripts/make_icon.py

Write-Host "==> 2/5 清理旧产物" -ForegroundColor Cyan
Remove-Item -Recurse -Force "$dist" -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Path "$programDir" -Force | Out-Null
New-Item -ItemType Directory -Path "$dataDir" -Force | Out-Null

Write-Host "==> 3/5 PyInstaller 主程序 (onedir → dist/ZhuanJia/)" -ForegroundColor Cyan
pyinstaller --noconfirm --clean --onedir --noconsole --name ZhuanJia `
  --icon assets/zhuanjia.ico `
  --add-data "dashboard;dashboard" --add-data "assets;assets" `
  --collect-all uvicorn --collect-all pystray --hidden-import certifi run.py

Write-Host "==> 4/5 PyInstaller Launcher (onefile → API-Expert.exe)" -ForegroundColor Cyan
pyinstaller --noconfirm --clean --onefile --noconsole --name API-Expert `
  --icon assets/zhuanjia.ico launcher.py

Write-Host "==> 5/5 组装便携版目录" -ForegroundColor Cyan
# 移动主程序到 Program/ZhuanJia/
Move-Item -Path "$dist\ZhuanJia" -Destination "$programDir\ZhuanJia" -Force

# Launcher 已经在 dist/API-Expert.exe
# 创建 portable 标志文件
New-Item -ItemType File -Path "$dist\portable" -Force | Out-Null

# 清理临时文件
Remove-Item -Recurse -Force "$root\build" -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force "$root\__pycache__" -ErrorAction SilentlyContinue
Get-ChildItem -Path "$root\backend" -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

if (-not ($PSBoundParameters.ContainsKey("SkipInstaller"))) {
    Write-Host "==> 6/6 Inno Setup 编译安装包（跳过便携组装）" -ForegroundColor Cyan
    $iscc = "$root\..\buildtools-inno\ISCC.exe"
    if (-not (Test-Path $iscc)) { $iscc = "C:\Users\Administrator\buildtools-inno\ISCC.exe" }
    if (Test-Path $iscc) {
        & $iscc "$root\installer\ZhuanJia.iss"
    } else {
        Write-Host "  (跳过：未找到 Inno Setup 编译器)" -ForegroundColor DarkGray
    }
}

Write-Host ""
Write-Host "✓ 构建完成。便携版产物：" -ForegroundColor Green
Write-Host "  $dist\"
Write-Host "  ├── API-Expert.exe"
Write-Host "  ├── portable"
Write-Host "  ├── Program\ZhuanJia\"
Write-Host "  └── Data\"
Write-Host ""
Get-ChildItem "$dist" -Recurse | Where-Object { -not $_.PSIsContainer } | Select-Object FullName, Length | Format-Table -AutoSize
