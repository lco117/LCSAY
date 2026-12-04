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
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"

[Files]
Source: "..\dist\LCSAY\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README_CN.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\打开数据目录"; Filename: "{app}\data"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; 只留一个「启动」勾选项，装完就结束，绝不在向导里等下载
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; \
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
      MsgBox('这个目录当前用户写不进去（可能需要管理员权限）。' + #13#10 +
             '请换一个目录，例如 D:\LCSAY，或用户目录下的位置。',
             mbError, MB_OK);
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
      '安装目录：' + ExpandConstant('{app}') + #13#10 +
      '程序数据（配置、日志、识别模型）都在 ' + ExpandConstant('{app}') +
      '\data 下，模型下载后约 811 MiB。' + #13#10#13#10 +
      'The speech model (Qwen3-ASR, about 811 MiB) is not part of this installer. ' +
      'On first launch the app asks to download it (multi-threaded, resumable), ' +
      'and you can start it any time from Settings > Download model.';
end;
