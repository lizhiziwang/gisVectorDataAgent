# GIS 矢量数据 Agent —— 一键打包脚本（Windows x64）
#
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -SkipInstaller   # 只出绿色版
#
# 产物：
#   dist\GisAgent\                             绿色版目录（双击 GisAgent.exe 即可运行）
#   dist\installer\GIS_Vector_Data_Agent_Setup_<版本>.exe   安装包（版本见 installer.iss）
#
# 依赖：.venv 已按 requirements.txt 装好；PyInstaller 与 Inno Setup 6（编译安装包用）。
# 如果 PyInstaller 没装进 .venv，会退回到仓库内的 tmp\pyi-packages（本机 pip 受限时的做法）。
# 本文件带 UTF-8 BOM，Windows PowerShell 5.1 才会按 Unicode 读取中文，勿去掉 BOM。

[CmdletBinding()]
param(
    [switch]$SkipInstaller
)

# 外部命令（PyInstaller / ISCC）会往 stderr 写日志，PowerShell 5.1 在 Stop 模式下
# 会把它当成终止性错误，所以这里统一用 Continue，失败与否看 $LASTEXITCODE。
$ErrorActionPreference = "Continue"

$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$dist = Join-Path $root "dist"
$work = Join-Path $root "build"
$spec = Join-Path $PSScriptRoot "gis_agent.spec"

if (-not (Test-Path $py)) {
    throw "找不到 $py。先运行：python -m venv .venv; .venv\Scripts\python.exe -m pip install -r requirements.txt"
}

# pip 在受限环境里可能无法写系统临时目录，统一指到仓库内，顺便避免残留。
$env:TMP = Join-Path $root "tmp\pip-tmp"
$env:TEMP = $env:TMP
New-Item -ItemType Directory -Force $env:TMP | Out-Null

Write-Host "==> 检查 PyInstaller" -ForegroundColor Cyan
$pyiInVenv = Join-Path $root ".venv\Lib\site-packages\PyInstaller"
if (-not (Test-Path $pyiInVenv)) {
    $pyiVendor = Join-Path $root "tmp\pyi-packages"
    if (Test-Path (Join-Path $pyiVendor "PyInstaller")) {
        Write-Host "    .venv 里没有 PyInstaller，改用 $pyiVendor" -ForegroundColor Yellow
        $env:PYTHONPATH = $pyiVendor
    } else {
        throw "未找到 PyInstaller。请执行：$py -m pip install pyinstaller"
    }
}

Write-Host "==> 1/2  PyInstaller 打包（onedir）" -ForegroundColor Cyan
& $py -m PyInstaller --noconfirm --clean --distpath $dist --workpath $work $spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败，见 $work\build.log / 上方输出" }

$exe = Join-Path $dist "GisAgent\GisAgent.exe"
if (-not (Test-Path $exe)) { throw "打包完成但没找到 $exe" }
$greenSize = (Get-ChildItem (Split-Path $exe -Parent) -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("    绿色版：{0}（{1:N0} MB）" -f (Split-Path $exe -Parent), $greenSize) -ForegroundColor Green

if ($SkipInstaller) {
    Write-Host "==> 跳过安装包（-SkipInstaller）" -ForegroundColor Yellow
    exit 0
}

# 自检 / 试跑会在绿色版目录留下运行时文件；它们属于用户数据，不能进安装包
# （尤其 settings.json 可能含 API Key）。data\.inner-data 必须保留。
$runtime = Join-Path $dist "GisAgent\data"
foreach ($name in @("selftest.log", "app.log", "settings.json", "platform.json",
                    "knowledge.db", "agent.db", "agent.db-wal", "agent.db-shm",
                    "cache", "views", "flows", "audit.jsonl", "runs.jsonl")) {
    Remove-Item (Join-Path $runtime $name) -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "==> 2/2  Inno Setup 编译安装包" -ForegroundColor Cyan
$isccCandidates = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    throw "未找到 ISCC.exe。请安装 Inno Setup 6：https://jrsoftware.org/isdl.php"
}
& $iscc (Join-Path $PSScriptRoot "installer.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup 编译失败" }

$setup = Get-ChildItem (Join-Path $dist "installer") -Filter "*.exe" |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $setup) { throw "Inno Setup 没有产出安装包" }
Write-Host ("完成：{0}（{1:N0} MB）" -f $setup.FullName, ($setup.Length / 1MB)) -ForegroundColor Green
