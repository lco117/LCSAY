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
; 语言框默认选 Windows 的显示语言，认不出就是第一项 English（覆盖安装时仍沿用上次选的）
ShowLanguageDialog=yes
LanguageDetectionMethod=uilanguage
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; 允许覆盖安装：老版本进程先退出
CloseApplications=yes
RestartApplications=no

[Languages]
; 和界面语言一致（src/lcsay/i18n.py 的 LANGUAGES，共七种）。
; English 必须排第一：系统语言不在清单里时语言框默认选中第一项。
; 简体中文翻译随仓库带一份（Inno Setup 仓库的 Files/Languages/ChineseSimplified.isl），
; 其余用编译机上 Inno Setup 自带的
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[CustomMessages]
english.DesktopIcon=Create a desktop shortcut
chinesesimplified.DesktopIcon=创建桌面快捷方式
japanese.DesktopIcon=デスクトップにショートカットを作成する
german.DesktopIcon=Desktop-Verknüpfung erstellen
korean.DesktopIcon=바탕 화면에 바로 가기 만들기
spanish.DesktopIcon=Crear un acceso directo en el escritorio
russian.DesktopIcon=Создать ярлык на рабочем столе
english.UsageStats=Send anonymous usage statistics (no audio or text; can be changed in Settings)
chinesesimplified.UsageStats=发送匿名使用统计（不含语音和文字，可随时在设置里关闭）
japanese.UsageStats=匿名の利用統計を送信する（音声やテキストは含まれません。設定でいつでも変更できます）
german.UsageStats=Anonyme Nutzungsstatistik senden (ohne Audio und Text; jederzeit in den Einstellungen änderbar)
korean.UsageStats=익명 사용 통계 보내기(음성·텍스트 미포함, 설정에서 언제든 변경 가능)
spanish.UsageStats=Enviar estadísticas de uso anónimas (sin audio ni texto; se puede cambiar en Ajustes)
russian.UsageStats=Отправлять анонимную статистику использования (без аудио и текста; можно изменить в настройках)

english.ExtraTasks=Additional tasks:
chinesesimplified.ExtraTasks=附加任务：
japanese.ExtraTasks=追加タスク:
german.ExtraTasks=Zusätzliche Aufgaben:
korean.ExtraTasks=추가 작업:
spanish.ExtraTasks=Tareas adicionales:
russian.ExtraTasks=Дополнительные задачи:

english.OpenData=Open data folder
chinesesimplified.OpenData=打开数据目录
japanese.OpenData=データフォルダーを開く
german.OpenData=Datenordner öffnen
korean.OpenData=데이터 폴더 열기
spanish.OpenData=Abrir la carpeta de datos
russian.OpenData=Открыть папку данных

english.LaunchApp=Launch LCSAY
chinesesimplified.LaunchApp=启动 LCSAY
japanese.LaunchApp=LCSAY を起動する
german.LaunchApp=LCSAY starten
korean.LaunchApp=LCSAY 실행
spanish.LaunchApp=Iniciar LCSAY
russian.LaunchApp=Запустить LCSAY

english.NotWritable=This folder is not writable for the current user (it may need administrator rights).%nPick another one, such as D:\LCSAY or somewhere in your user folder.
chinesesimplified.NotWritable=这个目录当前用户写不进去（可能需要管理员权限）。%n请换一个目录，例如 D:\LCSAY，或用户目录下的位置。
japanese.NotWritable=このフォルダーには現在のユーザーで書き込めません（管理者権限が必要な可能性があります）。%nD:\LCSAY やユーザーフォルダー内など、別の場所を選んでください。
german.NotWritable=In diesen Ordner kann der aktuelle Benutzer nicht schreiben (eventuell sind Administratorrechte nötig).%nWählen Sie einen anderen, zum Beispiel D:\LCSAY oder einen Ort in Ihrem Benutzerordner.
korean.NotWritable=현재 사용자는 이 폴더에 쓸 수 없습니다(관리자 권한이 필요할 수 있습니다).%nD:\LCSAY 또는 사용자 폴더 안의 위치처럼 다른 폴더를 선택하세요.
spanish.NotWritable=El usuario actual no puede escribir en esta carpeta (puede requerir permisos de administrador).%nElija otra, por ejemplo D:\LCSAY o una ubicación dentro de su carpeta de usuario.
russian.NotWritable=Текущий пользователь не может записывать в эту папку (возможно, нужны права администратора).%nВыберите другую, например D:\LCSAY или место в папке пользователя.

english.FinishedNote=Installed to: %1%nSettings, logs and the speech model live in its data folder.%n%nThe speech model (about 811 MiB) is not part of this installer: the app asks to download it on first launch (resumable).
chinesesimplified.FinishedNote=安装目录：%1%n程序数据（配置、日志、识别模型）都在其中的 data 文件夹里。%n%n识别模型（约 811 MiB）不在安装包内：首次启动时会询问是否下载，支持断点续传。
japanese.FinishedNote=インストール先: %1%n設定、ログ、音声認識モデルはその中の data フォルダーに保存されます。%n%n音声認識モデル（約 811 MiB）はインストーラーに含まれていません。初回起動時にダウンロードするか確認します（中断しても再開できます）。
german.FinishedNote=Installiert in: %1%nEinstellungen, Protokolle und das Sprachmodell liegen im Unterordner data.%n%nDas Sprachmodell (etwa 811 MiB) ist nicht im Installationsprogramm enthalten: Beim ersten Start fragt die App, ob es heruntergeladen werden soll (fortsetzbar).
korean.FinishedNote=설치 위치: %1%n설정, 로그, 음성 인식 모델은 그 안의 data 폴더에 저장됩니다.%n%n음성 인식 모델(약 811 MiB)은 설치 프로그램에 포함되어 있지 않습니다. 처음 실행할 때 다운로드할지 묻습니다(이어받기 지원).
spanish.FinishedNote=Instalado en: %1%nLa configuración, los registros y el modelo de voz se guardan en su carpeta data.%n%nEl modelo de voz (unos 811 MiB) no está incluido en este instalador: la aplicación preguntará si desea descargarlo en el primer inicio (la descarga se puede reanudar).
russian.FinishedNote=Установлено в: %1%nНастройки, журналы и модель распознавания речи хранятся в папке data внутри неё.%n%nМодель распознавания (около 811 MiB) не входит в установщик: при первом запуске приложение предложит её скачать (с докачкой).

[Tasks]
Name: "desktopicon"; Description: "{cm:DesktopIcon}"; GroupDescription: "{cm:ExtraTasks}"
; 默认勾选：统计默认开启。取消勾选只影响全新安装（见 CurStepChanged）。详情 docs/PRIVACY.md
Name: "usagestats"; Description: "{cm:UsageStats}"; GroupDescription: "{cm:ExtraTasks}"

[InstallDelete]
; 覆盖安装（升级、降级）前清掉上一版的程序文件，免得两版的库混在一起。data 不在这里面
Type: filesandordirs; Name: "{app}\_internal"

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
  begin
    SaveStringToFile(ExpandConstant('{app}\portable.txt'),
      'LCSAY portable data marker: config, logs and the ASR model live in the data folder next to this file.' + #13#10,
      False);
    { 取消勾选「匿名使用统计」：只在全新安装（还没有 config.json）时留一个标记，
      程序首次读配置时据此把统计关掉并删掉标记。升级安装不动用户已有的设置。
      静默安装（/S）按默认处理（勾选）；要关用 /TASKS="!usagestats"。 }
    if (not WizardIsTaskSelected('usagestats')) and
       (not FileExists(ExpandConstant('{app}\data\config.json'))) then
    begin
      ForceDirectories(ExpandConstant('{app}\data'));
      SaveStringToFile(ExpandConstant('{app}\data\install-no-stats'), '1' + #13#10, False);
    end;
  end;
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
