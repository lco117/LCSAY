; LCSAY 安装程序（Inno Setup 6）
; 编译：ISCC.exe /DMyAppVersion=1.0.0 installer\LCSAY.iss
; 产物：dist\LCSAY-<版本>-win64-Setup.exe

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppName "LCSAY"
#define MyAppPublisher "LCSAY contributors"
#define MyAppURL "https://github.com/lco117/LCSAY"
#define MyAppExeName "LCSAY.exe"

[Setup]
AppId={{8E31C2A7-5B4D-4E1B-9C3A-7D6F2A9B8C10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=LCSAY-{#MyAppVersion}-win64-Setup
SetupIconFile=..\assets\lcsay.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; 允许覆盖安装：老版本进程先退出
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"
Name: "fetchmodel"; Description: "安装后下载识别模型（约 811 MB，可断点续传）"; GroupDescription: "附加任务:"; Flags: checkedonce

[Files]
Source: "..\dist\LCSAY\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README_CN.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\打开数据目录"; Filename: "{localappdata}\LCSAY"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Parameters: "--fetch-model"; \
  Description: "下载识别模型"; Flags: runhidden waituntilterminated; Tasks: fetchmodel
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; \
  Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\data"
