; GIS 矢量数据 Agent —— Inno Setup 6 安装包脚本
;
; 前置：先跑 PyInstaller 生成 dist\GisAgent\（见 gis_agent.spec / build.ps1），再执行
;   "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" packaging\installer.iss
; 产物：dist\installer\GIS_Vector_Data_Agent_Setup_1.0.1.exe
;
; 安装位置在 %LOCALAPPDATA%\Programs\GisAgent（当前用户，无需管理员）：
; 程序会把 data\（设置、会话库、缓存、日志）写在自己目录旁边，和源码运行时的布局一致，
; 所以必须装到用户可写目录，不能装进 Program Files。
; 文件保存为带 BOM 的 UTF-8，Inno Setup 才会按 Unicode 读取中文。

#define AppName "GIS 矢量数据 Agent"
#define AppVersion "1.0.1"
#define AppExe "GisAgent.exe"
#define AppPublisher "local"

[Setup]
AppId={{7B2E5C4A-9D31-4F62-A8B7-3C1D5E9F2A64}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\GisAgent
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=GIS_Vector_Data_Agent_Setup_{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
SetupIconFile=..\native\assets\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
CloseApplications=yes
RestartApplications=no
AllowNoIcons=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\GisAgent\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; data\ 是程序运行时自己建的（设置、SQLite 会话库、视图缓存、日志），安装包不携带；
; 卸载时按目录整体清掉，避免残留 API Key 与历史记录（用户自己导出的成果文件不受影响）。
Type: filesandordirs; Name: "{app}\data"
