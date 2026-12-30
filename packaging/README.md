# 打包说明（Windows x64）

把这个 PySide6 桌面程序打成 **绿色版目录 + exe 安装包**。产物：

| 路径 | 说明 |
| --- | --- |
| `dist\GisAgent\` | 绿色版：整个目录拷走即可运行，双击 `GisAgent.exe` |
| `dist\installer\GIS_Vector_Data_Agent_Setup_1.0.1.exe` | 安装包（当前用户安装，无需管理员） |

## 一键构建

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# 只出绿色版、不编译安装包：
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -SkipInstaller
```

前置条件：

- `.venv` 已按 `requirements.txt` 装好依赖；
- PyInstaller（`pip install pyinstaller`）；
- Inno Setup 6（仅安装包需要，默认找 `%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe`）。

## 目录结构与“为什么”

程序里所有模块都用 `Path(__file__).resolve().parent.parent` 定位仓库根，再拼
`data/`、`samples/`、`skills/`、`vendor/`。所以打包时**没有改任何业务代码**，而是让冻结后的
目录结构与源码一致：

- `gis_agent.spec` 给 `EXE(contents_directory=".")`（PyInstaller 6 默认会把支持文件塞进
  `_internal\`；设为 `.` 后 exe 与数据同级）。这样 `sys._MEIPASS` / `__file__` 解析出的
  `ROOT` 就是程序目录，`data\settings.json`、`data\agent.db` 等仍按原逻辑写在程序旁边。
- 因为程序要往自己目录写设置/会话库/缓存，安装包默认装到
  `%LOCALAPPDATA%\Programs\GisAgent`（当前用户可写），**不要**改成 `Program Files`。
- 随包只带运行必需的数据：地名库 `data\.inner-data\china_regions.db`、`samples\`、
  `skills\`、`vendor\sqlite_vec\`、`data\operators\`（自定义算子的 JSON 与源码，
  应用启动时由 `custom_ops` 装回运行时）。开发机上的 `data\settings.json`（含 API Key）、
  `agent.db`、`platform.json`、`knowledge.db`、缓存与日志**一律不打包**，首次启动是干净配置。
- FileGDB 依赖 `pyopenfilegdb`。开发机上是 `pip install -e E:\code\pyopenfilegdb` 的
  editable 安装，PyInstaller 不认这种 PEP 660 finder，所以仓库 `vendor\pyopenfilegdb\`
  放了一份源码副本；spec 把 `vendor\` 加进 `pathex` 并显式收 C 加速器
  `_gdbaccel.cp313-win_amd64.pyd`。**升级这个库时记得同步更新 vendor 副本**，
  否则打包后的 `.gdb` 打不开（会给「请 pip install ...」的提示，而终端用户装不了）。
- GDAL / PROJ 的运行时数据（`rasterio\gdal_data`、`pyogrio\gdal_data`、`pyproj\proj_dir`…）
  与 delvewheel 的 `*.libs` DLL 目录由 spec 按原相对路径补进去；这两个包没有 PyInstaller hook，
  漏了会在读文件/投影时炸。

## 验证

```powershell
# 1) 打包后自检：读 GeoJSON、跑 buffer+投影、开 GeoTIFF、查地名库、加载 sqlite-vec
dist\GisAgent\GisAgent.exe --selftest
Get-Content dist\GisAgent\data\selftest.log

# 2) 正常启动（窗口应出现，数据写在 dist\GisAgent\data\）
dist\GisAgent\GisAgent.exe
```

`--selftest` 是随包一起发布的诊断入口：它不进 Qt 事件循环，只把各项检查写到
`data\selftest.log`（该目录不可写时退到程序目录），退出码 0 表示全部通过。桌面包默认懒加载
geopandas/rasterio，所以“窗口能打开”不能证明地理栈可用，自检才会真正读一次文件。
若本机有测试用 FileGDB，可加 `GIS_AGENT_SELFTEST_GDB=<某个 .gdb 目录>` 让自检顺带打开它。

## 安装包

`installer.iss`（Inno Setup 6）：

- 当前用户安装，`PrivilegesRequired=lowest`，不需要 UAC；
- 装到 `%LOCALAPPDATA%\Programs\GisAgent`，开始菜单 + 可选桌面快捷方式；
- 中文安装界面（`languages\ChineseSimplified.isl`，来自 Inno Setup 官方翻译仓库），
  同时保留英文；
- 卸载时删除 `{app}\data`（本地设置、会话库、缓存、日志），用户自己导出的成果文件不受影响。

改版本号：`installer.iss` 顶部 `AppVersion`、`version_info.txt` 里的版本字段，两处一起改。

## 常见问题

- **SmartScreen 提示“未知发布者”**：exe 没有代码签名。正式分发请购买代码签名证书，再用
  `signtool` 对 `GisAgent.exe` 和安装包签名。
- **杀毒软件误报 PyInstaller 引导器**：onedir + 未加 UPX（spec 里 `upx=False`）已经是最稳妥的
  组合；仍被误报时把安装包提交给厂商白名单。
- **安装后双击没反应**：双击安装目录里的 `调试启动` 不存在（那是源码版的批处理）；
  直接看 `data\app.log`，或用 `GisAgent.exe --selftest` 定位缺哪个依赖。
- **想做成单文件 exe**：可行但每次启动要解压 400+ MB 到临时目录，且程序会往自己目录写数据，
  单文件模式下写入会落到临时目录、退出即丢，不建议。
