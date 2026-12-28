; PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
; SPDX-License-Identifier: AGPL-3.0-or-later
;
; Official Inno Setup 6 per-user installer for PEP HUD (LZMA2/ultra64, zero UAC, zero UPX).
; ZERO hardcoded personal paths or drive letters: dynamically discovers the first
; writable non-OS fixed drive via Win32 GetLogicalDrives + GetDriveTypeW, falling
; back cleanly to {localappdata}\Programs\PEP HUD when none is available.

#ifndef MyAppVersion
  #define MyAppVersion "1.0.4"
#endif

#ifndef MySourceDir
  #define MySourceDir "..\build\pyi-dist-unified\PEP-HUD-v" + MyAppVersion + "-win64"
#endif

#ifndef MyOutputDir
  #define MyOutputDir "..\dist"
#endif

#define MyAppName "PEP HUD"
#define MyAppPublisher "LongLeo"
#define MyAppURL "https://pep-hud.vercel.app/"
#define MyAppSupportURL "https://github.com/LongLeo287/PEP-HUD/issues"
#define MyAppUpdatesURL "https://github.com/LongLeo287/PEP-HUD/releases"
#define MyAppExeName "PEP-HUD.exe"

[Setup]
AppId={{7D8E5A2B-4F31-4C9E-B2A6-9E6D4F8A1C04}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoProductName={#MyAppName}
VersionInfoDescription=PEP HUD Installer (Official Read-Only Overlay for Petit Planet)
VersionInfoCopyright=Copyright (c) 2026 LongLeo
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppSupportURL}
AppUpdatesURL={#MyAppUpdatesURL}
DefaultDirName={code:GetDefaultInstallDir}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
DisableDirPage=no
UsePreviousAppDir=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
ShowLanguageDialog=yes
UsePreviousLanguage=no
SetupIconFile=..\assets\branding\pep-hud.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
OutputDir={#MyOutputDir}
OutputBaseFilename=PEP-HUD-v{#MyAppVersion}-win64-Setup
CloseApplications=yes
CloseApplicationsFilter=*.exe
RestartApplications=no

[Languages]
Name: "vi"; MessagesFile: "compiler:Default.isl,Vietnamese.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
; Tasks
vi.TaskDesktopIcon=Tạo biểu tượng trên Desktop
en.TaskDesktopIcon=Create a desktop shortcut
vi.TaskStartMenu=Tạo lối tắt trong Start Menu
en.TaskStartMenu=Create a Start Menu shortcut
vi.TaskAutoStartWin=Khởi động PEP HUD cùng Windows (thu gọn vào khay hệ thống)
en.TaskAutoStartWin=Launch PEP HUD when Windows starts (minimized to tray)
vi.TaskAutoStartGame=Tự động mở Overlay khi vào game Petit Planet
en.TaskAutoStartGame=Auto-start Overlay when Petit Planet launches
vi.TaskGroupShortcuts=Lối tắt:
en.TaskGroupShortcuts=Shortcuts:
vi.TaskGroupBehavior=Khởi động & Tự động hóa:
en.TaskGroupBehavior=Startup & Automation:
vi.RunLaunchApp=Mở PEP HUD ngay
en.RunLaunchApp=Launch PEP HUD

; Portable Migration Wizard Page
vi.MigratePageTitle=Chuyển dữ liệu từ bản Portable cũ (tùy chọn)
en.MigratePageTitle=Migrate Data from an Existing Portable Copy (Optional)
vi.MigratePageDesc=Giữ nguyên lịch sử phiên, đơn hàng, hồ sơ UID và gói ngôn ngữ đã tải.
en.MigratePageDesc=Keep your session history, orders, UID profiles, and downloaded language packs.
vi.MigratePageIntro=Nếu bạn từng dùng bản Portable trước đây, chọn thư mục bản Portable hoặc thư mục data của bản cũ để sao chép sang bản cài mới. Bản Portable cũ sẽ được giữ nguyên làm bản sao lưu.
en.MigratePageIntro=If you previously used the Portable edition, pick the Portable folder or its data folder to copy into the new install. Your original Portable folder stays untouched as a backup.
vi.MigrateCheckbox=Chép dữ liệu từ bản Portable cũ sang bản cài mới
en.MigrateCheckbox=Copy data from an existing Portable copy into the new install
vi.MigrateAutoFound=Đã tự động tìm thấy thư mục dữ liệu Portable hợp lệ bên dưới.
en.MigrateAutoFound=Automatically detected an existing valid Portable data folder below.
vi.MigrateBrowseTitle=Chọn thư mục bản PEP HUD Portable cũ hoặc thư mục data
en.MigrateBrowseTitle=Select your existing PEP HUD Portable folder or its data folder
vi.MigrateInvalidDir=Thư mục bạn chọn không chứa dữ liệu PEP HUD hợp lệ (overlay-history.sqlite3, pep_hud.sqlite3, overlay-settings.json, settings.json hoặc orders.json). Vui lòng chọn lại hoặc bỏ tick nếu cài mới hoàn toàn.
en.MigrateInvalidDir=The selected folder does not contain valid PEP HUD data (overlay-history.sqlite3, pep_hud.sqlite3, overlay-settings.json, settings.json, or orders.json). Please select another folder or uncheck migration for a clean install.
vi.MigrateSameDir=Thư mục nguồn trùng với thư mục đích; dữ liệu hiện có sẽ được giữ nguyên tự động.
en.MigrateSameDir=Source folder matches the target install directory; existing data will be preserved automatically.
vi.ReadyMigrate=Sao chép dữ liệu Portable từ:
en.ReadyMigrate=Migrate Portable data from:

; Uninstall prompt
vi.UninstallKeepDataPrompt=Bạn có muốn xóa luôn dữ liệu cá nhân (thư mục data/: lịch sử phiên, đơn hàng, hồ sơ UID, gói ngôn ngữ) không?%n%nChọn "Không" (khuyên dùng) để giữ lại dữ liệu cho lần cài sau.
en.UninstallKeepDataPrompt=Do you also want to delete your personal data (the data/ folder: session history, orders, UID profiles, and language packs)?%n%nChoose "No" (recommended) to keep your data for future installs.

[Tasks]
Name: "desktopicon"; Description: "{cm:TaskDesktopIcon}"; GroupDescription: "{cm:TaskGroupShortcuts}"
Name: "startmenu"; Description: "{cm:TaskStartMenu}"; GroupDescription: "{cm:TaskGroupShortcuts}"
Name: "autostart_win"; Description: "{cm:TaskAutoStartWin}"; GroupDescription: "{cm:TaskGroupBehavior}"; Flags: unchecked
Name: "autostart_game"; Description: "{cm:TaskAutoStartGame}"; GroupDescription: "{cm:TaskGroupBehavior}"

[Files]
; Install all application binaries and assets while strictly excluding any build-time data/ directory
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Excludes: "data,data\*"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userprograms}\{#MyAppName}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: startmenu
Name: "{userprograms}\{#MyAppName}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"; Tasks: startmenu

[Registry]
; Per-user Windows startup (matches ManagerWindow's exact HKCU Run value name 'PEPHUD')
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "PEPHUD"; ValueData: """{app}\{#MyAppExeName}"" --minimized"; Tasks: autostart_win; Flags: uninsdeletevalue
; Per-user local pointer for future upgrades & portable detection (never touches any game key)
Root: HKCU; Subkey: "Software\PEP HUD"; ValueType: string; ValueName: "LastAppDir"; ValueData: "{app}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\PEP HUD"; ValueType: string; ValueName: "LastDataDir"; ValueData: "{app}\data"; Flags: uninsdeletekey

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:RunLaunchApp}"; Flags: nowait postinstall skipifsilent

[Code]
const
  DRIVE_FIXED = 3;

function GetLogicalDrives(): DWORD;
  external 'GetLogicalDrives@kernel32.dll stdcall';

function GetDriveTypeW(lpRootPathName: string): UINT;
  external 'GetDriveTypeW@kernel32.dll stdcall';

var
  MigratePage: TWizardPage;
  MigrateCheck: TNewCheckBox;
  MigrateEdit: TNewEdit;
  MigrateBrowseBtn: TNewButton;
  MigrateHintLabel: TNewStaticText;
  DetectedPortableDir: string;

function CanWriteToDir(const DirPath: string): Boolean;
var
  ProbeFile: string;
begin
  Result := False;
  if not DirExists(DirPath) then
    Exit;
  ProbeFile := AddBackslash(DirPath) + '.pep-hud-write-probe-' + GetDateTimeString('yyyymmddhhnnss', #0, #0) + '.tmp';
  if SaveStringToFile(ProbeFile, 'ok', False) then
  begin
    DeleteFile(ProbeFile);
    Result := True;
  end;
end;

function GetDefaultInstallDir(Param: string): string;
var
  DriveMask: DWORD;
  OsDrive: string;
  Letters: string;
  I: Integer;
  DriveLetter: string;
  DriveRoot: string;
begin
  OsDrive := Uppercase(ExtractFileDrive(ExpandConstant('{win}')));
  Letters := 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
  DriveMask := GetLogicalDrives();
  for I := 1 to 26 do
  begin
    if (DriveMask and 1) <> 0 then
    begin
      DriveLetter := Copy(Letters, I, 1) + ':';
      if Uppercase(DriveLetter) <> OsDrive then
      begin
        DriveRoot := DriveLetter + '\';
        if GetDriveTypeW(DriveRoot) = DRIVE_FIXED then
        begin
          if CanWriteToDir(DriveRoot) then
          begin
            Result := DriveRoot + 'PEP HUD';
            Exit;
          end;
        end;
      end;
    end;
    DriveMask := DriveMask shr 1;
  end;
  Result := ExpandConstant('{localappdata}\Programs\PEP HUD');
end;

function HasValidPepHudData(const DirPath: string): Boolean;
var
  Base: string;
begin
  Result := False;
  if (DirPath = '') or (not DirExists(DirPath)) then
    Exit;
  Base := AddBackslash(DirPath);
  Result :=
    FileExists(Base + 'overlay-history.sqlite3') or
    FileExists(Base + 'pep_hud.sqlite3') or
    FileExists(Base + 'overlay-settings.json') or
    FileExists(Base + 'settings.json') or
    FileExists(Base + 'orders.json');
end;

function ResolvePortableDataDir(const RawPath: string): string;
var
  Clean: string;
  SubData: string;
begin
  Result := '';
  Clean := RemoveBackslashUnlessRoot(Trim(RawPath));
  if (Clean = '') or (not DirExists(Clean)) then
    Exit;
  if HasValidPepHudData(Clean) then
  begin
    Result := Clean;
    Exit;
  end;
  SubData := AddBackslash(Clean) + 'data';
  if HasValidPepHudData(SubData) then
  begin
    Result := SubData;
    Exit;
  end;
end;

function PathsEqual(const LeftPath, RightPath: string): Boolean;
begin
  Result := CompareText(
    RemoveBackslashUnlessRoot(ExpandFileName(LeftPath)),
    RemoveBackslashUnlessRoot(ExpandFileName(RightPath))
  ) = 0;
end;

function ScanFolderForPortableData(const ParentDir, ExcludeDataDir: string): string;
var
  FindRec: TFindRec;
  CandRoot: string;
  CandData: string;
begin
  Result := '';
  if not DirExists(ParentDir) then
    Exit;
  if FindFirst(AddBackslash(ParentDir) + 'PEP*HUD*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
        begin
          if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
          begin
            CandRoot := AddBackslash(ParentDir) + FindRec.Name;
            CandData := ResolvePortableDataDir(CandRoot);
            if (CandData <> '') and ((ExcludeDataDir = '') or (not PathsEqual(CandData, ExcludeDataDir))) then
            begin
              Result := CandData;
              Exit;
            end;
          end;
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

function AutoDetectPortableDataDir(const TargetDataDir: string): string;
var
  RegDataDir: string;
  Resolved: string;
begin
  Result := '';
  if RegQueryStringValue(HKCU, 'Software\PEP HUD', 'LastDataDir', RegDataDir) then
  begin
    Resolved := ResolvePortableDataDir(RegDataDir);
    if (Resolved <> '') and ((TargetDataDir = '') or (not PathsEqual(Resolved, TargetDataDir))) then
    begin
      Result := Resolved;
      Exit;
    end;
  end;

  Resolved := ScanFolderForPortableData(ExpandConstant('{userdesktop}'), TargetDataDir);
  if Resolved <> '' then
  begin
    Result := Resolved;
    Exit;
  end;

  Resolved := ScanFolderForPortableData(ExpandConstant('{userdocs}'), TargetDataDir);
  if Resolved <> '' then
  begin
    Result := Resolved;
    Exit;
  end;
end;

procedure UpdateMigrateControlsEnabled();
var
  En: Boolean;
begin
  En := MigrateCheck.Checked;
  MigrateEdit.Enabled := En;
  MigrateBrowseBtn.Enabled := En;
end;

procedure OnMigrateCheckClick(Sender: TObject);
begin
  UpdateMigrateControlsEnabled();
end;

procedure OnMigrateBrowseClick(Sender: TObject);
var
  Picked: string;
begin
  Picked := Trim(MigrateEdit.Text);
  if BrowseForFolder(CustomMessage('MigrateBrowseTitle'), Picked, False) then
  begin
    MigrateEdit.Text := Picked;
  end;
end;

function HasCmdSwitch(const SwitchName: string): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
  begin
    if CompareText(ParamStr(I), SwitchName) = 0 then
    begin
      Result := True;
      Exit;
    end;
  end;
end;

procedure InitializeWizard();
var
  IntroLbl: TNewStaticText;
  TopY: Integer;
  ExplicitMigrate: string;
begin
  ExplicitMigrate := Trim(ExpandConstant('{param:MIGRATEFROM|}'));
  if HasCmdSwitch('/NOMIGRATE') then
    DetectedPortableDir := ''
  else if ExplicitMigrate <> '' then
    DetectedPortableDir := ResolvePortableDataDir(ExplicitMigrate)
  else
    DetectedPortableDir := AutoDetectPortableDataDir('');

  MigratePage := CreateCustomPage(
    wpSelectDir,
    CustomMessage('MigratePageTitle'),
    CustomMessage('MigratePageDesc')
  );

  IntroLbl := TNewStaticText.Create(MigratePage);
  IntroLbl.Parent := MigratePage.Surface;
  IntroLbl.Left := 0;
  IntroLbl.Top := 0;
  IntroLbl.Width := MigratePage.SurfaceWidth;
  IntroLbl.Height := ScaleY(46);
  IntroLbl.WordWrap := True;
  IntroLbl.Caption := CustomMessage('MigratePageIntro');

  TopY := IntroLbl.Top + IntroLbl.Height + ScaleY(10);

  MigrateCheck := TNewCheckBox.Create(MigratePage);
  MigrateCheck.Parent := MigratePage.Surface;
  MigrateCheck.Left := 0;
  MigrateCheck.Top := TopY;
  MigrateCheck.Width := MigratePage.SurfaceWidth;
  MigrateCheck.Height := ScaleY(20);
  MigrateCheck.Caption := CustomMessage('MigrateCheckbox');
  MigrateCheck.Checked := (DetectedPortableDir <> '');
  MigrateCheck.OnClick := @OnMigrateCheckClick;

  TopY := MigrateCheck.Top + MigrateCheck.Height + ScaleY(10);

  MigrateBrowseBtn := TNewButton.Create(MigratePage);
  MigrateBrowseBtn.Parent := MigratePage.Surface;
  MigrateBrowseBtn.Width := ScaleX(92);
  MigrateBrowseBtn.Height := ScaleY(24);
  MigrateBrowseBtn.Left := MigratePage.SurfaceWidth - MigrateBrowseBtn.Width;
  MigrateBrowseBtn.Top := TopY;
  MigrateBrowseBtn.Caption := SetupMessage(msgButtonWizardBrowse);
  MigrateBrowseBtn.OnClick := @OnMigrateBrowseClick;

  MigrateEdit := TNewEdit.Create(MigratePage);
  MigrateEdit.Parent := MigratePage.Surface;
  MigrateEdit.Left := 0;
  MigrateEdit.Top := TopY + ScaleY(1);
  MigrateEdit.Width := MigrateBrowseBtn.Left - ScaleX(8);
  MigrateEdit.Text := DetectedPortableDir;

  TopY := MigrateBrowseBtn.Top + MigrateBrowseBtn.Height + ScaleY(8);

  MigrateHintLabel := TNewStaticText.Create(MigratePage);
  MigrateHintLabel.Parent := MigratePage.Surface;
  MigrateHintLabel.Left := 0;
  MigrateHintLabel.Top := TopY;
  MigrateHintLabel.Width := MigratePage.SurfaceWidth;
  MigrateHintLabel.Height := ScaleY(36);
  MigrateHintLabel.WordWrap := True;
  if DetectedPortableDir <> '' then
    MigrateHintLabel.Caption := CustomMessage('MigrateAutoFound')
  else
    MigrateHintLabel.Caption := '';

  UpdateMigrateControlsEnabled();
end;

procedure CurPageChanged(CurPageID: Integer);
var
  TargetData: string;
begin
  if CurPageID = MigratePage.ID then
  begin
    TargetData := AddBackslash(WizardDirValue) + 'data';
    if (MigrateEdit.Text <> '') and PathsEqual(ResolvePortableDataDir(MigrateEdit.Text), TargetData) then
    begin
      MigrateCheck.Checked := False;
      MigrateEdit.Text := '';
      MigrateHintLabel.Caption := CustomMessage('MigrateSameDir');
      UpdateMigrateControlsEnabled();
    end;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  ResolvedSrc: string;
  TargetData: string;
begin
  Result := True;
  if CurPageID = MigratePage.ID then
  begin
    if MigrateCheck.Checked then
    begin
      ResolvedSrc := ResolvePortableDataDir(MigrateEdit.Text);
      if ResolvedSrc = '' then
      begin
        MsgBox(CustomMessage('MigrateInvalidDir'), mbError, MB_OK);
        Result := False;
        Exit;
      end;
      TargetData := AddBackslash(WizardDirValue) + 'data';
      if PathsEqual(ResolvedSrc, TargetData) then
      begin
        MigrateCheck.Checked := False;
        UpdateMigrateControlsEnabled();
      end;
    end;
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo,
  MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: string): string;
var
  S: string;
  ResolvedSrc: string;
begin
  S := '';
  if MemoDirInfo <> '' then
    S := S + MemoDirInfo + NewLine + NewLine;
  if MigrateCheck.Checked then
  begin
    ResolvedSrc := ResolvePortableDataDir(MigrateEdit.Text);
    if ResolvedSrc <> '' then
      S := S + CustomMessage('ReadyMigrate') + NewLine + Space + ResolvedSrc + NewLine + NewLine;
  end;
  if MemoTasksInfo <> '' then
    S := S + MemoTasksInfo + NewLine;
  Result := S;
end;

procedure CopyDirRecursive(const SrcDir, DstDir: string);
var
  FindRec: TFindRec;
  SrcItem: string;
  DstItem: string;
begin
  if not DirExists(SrcDir) then
    Exit;
  ForceDirectories(DstDir);
  if FindFirst(AddBackslash(SrcDir) + '*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Name = '.') or (FindRec.Name = '..') then
          Continue;
        SrcItem := AddBackslash(SrcDir) + FindRec.Name;
        DstItem := AddBackslash(DstDir) + FindRec.Name;
        if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0 then
        begin
          CopyDirRecursive(SrcItem, DstItem);
        end
        else
        begin
          CopyFile(SrcItem, DstItem, False);
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

procedure CopyPortableDataSafely(const SrcDataDir, DstDataDir: string);
var
  FindRec: TFindRec;
  ExtLow: string;
  SrcFile: string;
  DstFile: string;
begin
  if (SrcDataDir = '') or (not DirExists(SrcDataDir)) or PathsEqual(SrcDataDir, DstDataDir) then
    Exit;
  ForceDirectories(DstDataDir);

  { Copy top-level user databases (*.sqlite3) and config files (*.json) }
  if FindFirst(AddBackslash(SrcDataDir) + '*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Attributes and FILE_ATTRIBUTE_DIRECTORY) = 0 then
        begin
          ExtLow := Lowercase(ExtractFileExt(FindRec.Name));
          if (ExtLow = '.sqlite3') or (ExtLow = '.json') then
          begin
            SrcFile := AddBackslash(SrcDataDir) + FindRec.Name;
            DstFile := AddBackslash(DstDataDir) + FindRec.Name;
            CopyFile(SrcFile, DstFile, False);
          end;
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;

  { Copy downloaded language packs and local backups without touching logs/cache/tmp }
  if DirExists(AddBackslash(SrcDataDir) + 'lang_packs') then
    CopyDirRecursive(AddBackslash(SrcDataDir) + 'lang_packs', AddBackslash(DstDataDir) + 'lang_packs');
  if DirExists(AddBackslash(SrcDataDir) + 'backups') then
    CopyDirRecursive(AddBackslash(SrcDataDir) + 'backups', AddBackslash(DstDataDir) + 'backups');
end;

function BoolToJson(const V: Boolean): string;
begin
  if V then
    Result := 'true'
  else
    Result := 'false';
end;

procedure WriteInstallerSeedSettings(const DstDataDir: string);
var
  OverlaySettingsPath: string;
  SeedPath: string;
  LangCode: string;
  AutoWin: Boolean;
  AutoGame: Boolean;
  JsonText: string;
begin
  ForceDirectories(DstDataDir);
  OverlaySettingsPath := AddBackslash(DstDataDir) + 'overlay-settings.json';
  SeedPath := AddBackslash(DstDataDir) + 'settings.json';
  { Never overwrite existing user settings on upgrade or after portable migration }
  if FileExists(OverlaySettingsPath) or FileExists(SeedPath) then
    Exit;

  LangCode := Lowercase(ActiveLanguage());
  if (LangCode <> 'vi') and (LangCode <> 'en') then
    LangCode := 'vi';

  AutoWin := WizardIsTaskSelected('autostart_win');
  AutoGame := WizardIsTaskSelected('autostart_game');

  JsonText :=
    '{' + #13#10 +
    '  "ui_language": "' + LangCode + '",' + #13#10 +
    '  "auto_start_with_windows": ' + BoolToJson(AutoWin) + ',' + #13#10 +
    '  "auto_start_overlay_with_game": ' + BoolToJson(AutoGame) + ',' + #13#10 +
    '  "seeded_by_installer": true' + #13#10 +
    '}' + #13#10;
  SaveStringToFile(SeedPath, JsonText, False);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  DstDataDir: string;
  SrcDataDir: string;
begin
  if CurStep = ssPostInstall then
  begin
    DstDataDir := ExpandConstant('{app}\data');
    ForceDirectories(DstDataDir);

    if MigrateCheck.Checked then
    begin
      SrcDataDir := ResolvePortableDataDir(MigrateEdit.Text);
      if SrcDataDir <> '' then
        CopyPortableDataSafely(SrcDataDir, DstDataDir);
    end;

    WriteInstallerSeedSettings(DstDataDir);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: string;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    { Clean up per-user Run entry & app pointer cleanly }
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'PEPHUD');
    RegDeleteKeyIncludingSubkeys(HKCU, 'Software\PEP HUD');

    DataDir := ExpandConstant('{app}\data');
    if DirExists(DataDir) then
    begin
      if (not UninstallSilent) and
         (MsgBox(CustomMessage('UninstallKeepDataPrompt'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES) then
      begin
        DelTree(DataDir, True, True, True);
        RemoveDir(ExpandConstant('{app}'));
      end;
    end;
  end;
end;
