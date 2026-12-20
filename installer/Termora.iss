; Inno Setup script for Termora SSH Manager.
; Build:  scripts\build.ps1 -Installer   (or: ISCC.exe installer\Termora.iss after a PyInstaller build)
; Input:  dist_release\Termora\  (override with /DDistDir=...)
; Output: dist_release\Termora-Setup-<version>.exe
;
; Upgrades from "OpenSSH Manager" (the product's former name): the AppId is unchanged, so this
; installer replaces that installation, removes its old program folder and shortcuts, and the app
; migrates the user data folder on first start. Saved passwords and API keys are kept.

#define AppName "Termora"
#define AppFullName "Termora SSH Manager"
#define AppExe "Termora.exe"
#define LegacyExe "OpenSSHManager.exe"
#ifndef DistDir
  #define DistDir "..\dist_release\Termora"
#endif
#ifndef OutDir
  #define OutDir "..\dist_release"
#endif
#define AppVersion GetStringFileInfo(DistDir + "\" + AppExe, "ProductVersion")
#if AppVersion == ""
  #error Termora.exe must contain its product version
#endif

[Setup]
AppId={{6B2F3C1E-8A4D-4C7B-9E21-0F5A7D3B9C44}
AppName={#AppFullName}
AppVersion={#AppVersion}
AppVerName={#AppFullName} {#AppVersion}
AppPublisher=Tanvir
AppPublisherURL=https://github.com/Tanvir-yzu/Termora-SSH-Manager
AppCopyright=Copyright (c) 2026 Tanvir. All rights reserved.
; Users must accept the proprietary license before installing.
LicenseFile=..\LICENSE
AppComments=Your Servers. One Terminal.
; Per-user install: no administrator rights needed. User data lives in %LOCALAPPDATA%\Termora.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DefaultDirName={autopf}\{#AppName}
UsePreviousAppDir=yes
UsePreviousTasks=yes
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#OutDir}
OutputBaseFilename=Termora-Setup-{#AppVersion}
SetupIconFile=..\resources\icons\app.ico
WizardImageFile=..\resources\brand\installer_large.bmp,..\resources\brand\installer_large@2x.bmp
WizardSmallImageFile=..\resources\brand\installer_small.bmp,..\resources\brand\installer_small@2x.bmp
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppFullName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"
Name: "explorer"; Description: "Type “termora” in File Explorer's address bar or Win+R to open a terminal in that folder"; GroupDescription: "Explorer integration:"
Name: "foldermenu"; Description: "Add “Open in Termora” to the folder right-click menu"; GroupDescription: "Explorer integration:"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; WorkingDir = install folder: a normal start opens the app; a start from another folder opens a terminal there.
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; AppUserModelID: "Termora.SSHManager"; Comment: "Your Servers. One Terminal."
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; AppUserModelID: "Termora.SSHManager"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\termora.exe"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExe}"; Flags: uninsdeletekey; Tasks: explorer
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\App Paths\termora.exe"; ValueType: string; ValueName: "Path"; ValueData: "{app}"; Tasks: explorer
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\Termora"; ValueType: string; ValueName: ""; ValueData: "Open in Termora"; Flags: uninsdeletekey; Tasks: foldermenu
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\Termora"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\{#AppExe}"",0"; Tasks: foldermenu
Root: HKCU; Subkey: "Software\Classes\Directory\Background\shell\Termora\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" --dir ""%V"""; Tasks: foldermenu
Root: HKCU; Subkey: "Software\Classes\Directory\shell\Termora"; ValueType: string; ValueName: ""; ValueData: "Open in Termora"; Flags: uninsdeletekey; Tasks: foldermenu
Root: HKCU; Subkey: "Software\Classes\Directory\shell\Termora"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\{#AppExe}"",0"; Tasks: foldermenu
Root: HKCU; Subkey: "Software\Classes\Directory\shell\Termora\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" --dir ""%1"""; Tasks: foldermenu

[InstallDelete]
; Shortcuts of the former "OpenSSH Manager" name.
Type: files; Name: "{autoprograms}\OpenSSH Manager.lnk"
Type: files; Name: "{autodesktop}\OpenSSH Manager.lnk"
; Former executables, in case the previous version lived in this folder.
Type: files; Name: "{app}\{#LegacyExe}"
Type: files; Name: "{app}\osm-askpass.exe"

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#AppExe}"; Parameters: "--no-terminal"; WorkingDir: "{app}"; Flags: nowait skipifnotsilent; Check: RelaunchRequested

[UninstallDelete]
Type: filesandordirs; Name: "{app}\runtime"

[Code]
function RelaunchRequested(): Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

function OpenProcess(Access: Cardinal; Inherit: Boolean; PID: Cardinal): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(Handle: THandle; Milliseconds: Cardinal): Cardinal;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

{ The updater starts Setup during a normal exit. Wait for the parent to release
  its executable and DLLs without forcing a terminal or transfer to close. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  PID: Integer;
  Parent: THandle;
begin
  Result := '';
  PID := StrToIntDef(ExpandConstant('{param:WAITPID|0}'), 0);
  if PID <= 0 then exit;
  Parent := OpenProcess($00100000, False, PID);
  if Parent <> 0 then
  begin
    if WaitForSingleObject(Parent, 60000) <> 0 then
      Result := 'Termora is still running. Close it before updating.';
    CloseHandle(Parent);
  end;
end;

function OpenSSHPresent(): Boolean;
begin
  Result := FileExists(ExpandConstant('{sys}\OpenSSH\ssh.exe'));
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  if not OpenSSHPresent() then
    Result := SuppressibleMsgBox(
      'The Windows "OpenSSH Client" was not found (C:\Windows\System32\OpenSSH\ssh.exe).' + #13#10#13#10 +
      'Termora needs it. Install it from:' + #13#10 +
      '  Settings > System > Optional features > Add a feature > OpenSSH Client' + #13#10 +
      'or in an administrator PowerShell:' + #13#10 +
      '  Add-WindowsCapability -Online -Name OpenSSH.Client~~~~0.0.1.0' + #13#10#13#10 +
      'Continue installing anyway?', mbConfirmation, MB_YESNO, IDYES) = IDYES;
end;

{ Remove the program folder of the former "OpenSSH Manager" installation (same AppId, other folder).
  Only a folder that really contains the old executable is removed; user data is elsewhere. }
procedure RemoveLegacyProgramFolder();
var
  OldDir: String;
begin
  if not RegQueryStringValue(HKA, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{6B2F3C1E-8A4D-4C7B-9E21-0F5A7D3B9C44}_is1',
                             'Inno Setup: App Path', OldDir) then
    exit;
  if (OldDir = '') or (CompareText(RemoveBackslashUnlessRoot(OldDir), RemoveBackslashUnlessRoot(ExpandConstant('{app}'))) = 0) then
    exit;
  if FileExists(AddBackslash(OldDir) + '{#LegacyExe}') then
    DelTree(OldDir, True, True, True);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    RemoveLegacyProgramFolder();
end;
