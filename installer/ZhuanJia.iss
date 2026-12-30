; API砖家 ZhuanJia Windows 安装包脚本（Inno Setup 7）
; 编译: ISCC.exe ZhuanJia.iss

#define MyAppName "API砖家 ZhuanJia"
#define MyAppVersion "1.2.1"
#define MyAppPublisher "ZhuanJia"
#define MyAppExeName "ZhuanJia.exe"

[Setup]
AppId={{A7C3E5D9-4B21-4F88-9E36-1D0C7B4A5F12}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\ZhuanJia
DefaultGroupName={#MyAppName}
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
OutputDir=..\dist
OutputBaseFilename=ZhuanJia-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\zhuanjia.ico
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
MinVersion=6.1sp1

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式(&D)"; GroupDescription: "附加图标:"

[Files]
Source: "..\dist\ZhuanJia\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\打开管理面板"; Filename: "http://127.0.0.1:20128/admin"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[Messages]
WelcomeLabel2=这将安装 [name/ver] 到你的电脑。%n%n%n它是运行在本机的 AI API 聚合智能路由网关：把 OpenAI / DeepSeek / Kimi / 通义 / 智谱 / Ollama / 中转站等统一到单个 OpenAI 兼容端点，自动降级与熔断，内置免费资源目录，并配有中文管理面板。%n%n%n安装完成后，双击桌面图标启动主窗口，服务随窗口自动运行，关闭窗口即完全退出。
FinishedLabelNoIcons=程序已安装到 [name]。%n%n点击“完成”启动 API砖家，在主窗口点击「打开管理面板」开始配置渠道。
FinishedLabel=[name] 已安装。%n%n点击“完成”启动 API砖家，在主窗口点击「打开管理面板」开始配置渠道。
