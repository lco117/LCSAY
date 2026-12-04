; LCSAY 安装程序（Inno Setup 6）
; 编译：ISCC.exe /DMyAppVersion=1.0.0 installer\LCSAY.iss
; 产物：dist\LCSAY-<版本>-win64-Setup.exe
;
; 设计约束：安装过程里**不下载模型**。
; 早期版本在 [Tasks] 里放过「安装后下载识别模型」，对应 [Run] 用
; runhidden + waituntilterminated 跑 `LCSAY.exe --fetch-model`。后果是向导停在
; 「正在完成安装」一动不动（既没有窗口也没有进度），811 MiB 在国内单连接要十几分钟，
; 用户不知道是卡死还是在下载，直接杀进程 —— .part 留在硬盘上，用户以为装坏了。
; 现在安装只管落盘 + 建快捷方式，模型下载全部交给程序界面：
; 首次启动会问一次，之后随时可以在设置页点「下载模型」。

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
; 让用户自己选装到哪（默认 %LOCALAPPDATA%\Programs\LCSAY）
DisableDirPage=no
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
; 简体中文翻译随仓库带一份（Inno Setup 仓库的 Files/Languages/ChineseSimplified.isl），
; 不依赖编译机装了哪些语言
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
chinesesimplified.DesktopIcon=创建桌面快捷方式
english.DesktopIcon=Create a desktop shortcut
chinesesimplified.ExtraTasks=附加任务：
english.ExtraTasks=Additional tasks:
chinesesimplified.OpenData=打开数据目录
english.OpenData=Open data folder
chinesesimplified.LaunchApp=启动 LCSAY
english.LaunchApp=Launch LCSAY
chinesesimplified.NotWritable=这个目录当前用户写不进去（可能需要管理员权限）。%n请换一个目录，例如 D:\LCSAY，或用户目录下的位置。
english.NotWritable=This folder is not writable for the current user (it may need administrator rights).%nPick another one, such as D:\LCSAY or somewhere in your user folder.
chinesesimplified.FinishedNote=安装目录：%1%n程序数据（配置、日志、识别模型）都在其中的 data 文件夹里。%n%n识别模型（约 811 MiB）不在安装包内：首次启动时会询问是否下载，支持断点续传。
english.FinishedNote=Installed to: %1%nSettings, logs and the speech model live in its data folder.%n%nThe speech model (about 811 MiB) is not part of this installer: the app asks to download it on first launch (resumable).

[Tasks]
Name: "desktopicon"; Description: "{cm:DesktopIcon}"; GroupDescription: "{cm:ExtraTasks}"

[Files]
Source: "..\dist\LCSAY\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README_CN.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:OpenData}"; Filename: "{app}\data"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; 只留一个「启动」勾选项，装完就结束，绝不在向导里等下载
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchApp}"; \
  Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\data"

[Code]
{ 安装目录里放一个 portable.txt：程序见到它就把 data/（配置、日志、模型）放在
  安装目录下，而不是 %LOCALAPPDATA%\LCSAY。这样「装到哪个盘，模型就在哪个盘」，
  卸载时 [UninstallDelete] 会连 data 一起清掉。 }
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    SaveStringToFile(ExpandConstant('{app}\portable.txt'),
      'LCSAY portable data marker: config, logs and the ASR model live in the data folder next to this file.' + #13#10,
      False);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  probe: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    ForceDirectories(WizardDirValue);
    probe := AddBackslash(WizardDirValue) + '.lcsay-write-test';
    if SaveStringToFile(probe, 'ok', False) then
      DeleteFile(probe)
    else
    begin
      MsgBox(CustomMessage('NotWritable'), mbError, MB_OK);
      Result := False;
    end;
  end;
end;

{ 卸载时报告一次安装编号（docs/TELEMETRY.md）。统计关着或从没发过数据时没有这个文件。
  任何失败都忽略，不能拦着用户卸载。 }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Id: AnsiString;
  Http: Variant;
begin
  if (CurUninstallStep = usUninstall) and
     LoadStringFromFile(ExpandConstant('{app}\data\telemetry-id'), Id) then
  try
    Http := CreateOleObject('WinHttp.WinHttpRequest.5.1');
    Http.SetTimeouts(3000, 3000, 3000, 3000);
    Http.Open('POST', 'https://lcsay.lamacoco.live/v1/uninstall', False);
    Http.SetRequestHeader('Content-Type', 'application/json');
    Http.Send('{"installId":"' + Trim(String(Id)) + '"}');
  except
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpFinished then
    WizardForm.FinishedLabel.Caption :=
      WizardForm.FinishedLabel.Caption + #13#10#13#10 +
      FmtMessage(CustomMessage('FinishedNote'), [ExpandConstant('{app}')]);
end;
