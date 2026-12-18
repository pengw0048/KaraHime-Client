#include "..\..\dist\windows\credential.iss"
[Setup]
AppId=KaraHimeWindowsPreview
AppName=KaraHime
AppVersion={#ReleaseVersion}
VersionInfoVersion={#ReleaseVersion}.0
AppPublisher=KaraHime
AppPublisherURL=https://karahime.space
DefaultDirName={localappdata}\Programs\KaraHime
DefaultGroupName=KaraHime
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
MinVersion=10.0.19045
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile=..\..\dist\windows\icon.ico
UninstallDisplayIcon={app}\KaraHime.exe
AppMutex=Local\KaraHime.Windows.Test
Compression=lzma2/fast
SolidCompression=yes
OutputDir=..\..\dist
OutputBaseFilename=KaraHime-{#ReleaseVersion}-Windows-x64-Setup
CloseApplications=no
RestartApplications=no

[Files]
Source: "..\..\dist\windows\app\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "__pycache__,*.pyc"
Source: "..\..\dist\windows\WebView2Setup.exe"; Flags: dontcopy

[UninstallDelete]
Type: filesandordirs; Name: "{app}\runtime"

[InstallDelete]
Type: files; Name: "{autoprograms}\KaraHime Preview.lnk"
Type: files; Name: "{autodesktop}\KaraHime Preview.lnk"

[Icons]
Name: "{autoprograms}\KaraHime"; Filename: "{app}\KaraHime.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\KaraHime"; Filename: "{app}\KaraHime.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\KaraHime.exe"; Flags: nowait skipifnotsilent; Check: ShouldReopen
Filename: "{app}\KaraHime.exe"; Description: "Launch KaraHime"; Flags: nowait postinstall skipifsilent

[Code]
function CredDelete(Target: String; Kind, Flags: Cardinal): Boolean;
  external 'CredDeleteW@advapi32.dll stdcall uninstallonly';

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Args, Launcher: String;
  Code: Integer;
begin
  { The standard confirmation and app mutex check have completed. No files removed yet. }
  if Step <> usUninstall then Exit;
  Launcher := ExpandConstant('{app}\KaraHime.exe');
  Args := '--uninstall';
  if UninstallSilent then Args := '--uninstall-silent';
  if FileExists(Launcher) then begin
    if not Exec(Launcher, Args, ExpandConstant('{app}'), SW_SHOWNORMAL, ewWaitUntilTerminated, Code) then
      RaiseException('Could not start KaraHime cleanup.');
    if Code = 2 then Abort;
    if Code <> 0 then RaiseException('Could not clear KaraHime files. Close the app and retry.');
  end;
  { Delete only this edition's generic credential. A user who never signed in has none. }
  if not CredDelete('{#CredentialTarget}', 1, 0) then
    if DLLGetLastError <> 1168 then
      RaiseException('Could not remove the KaraHime sign-in from Windows Credential Manager.');
end;

function ShouldReopen: Boolean;
begin
  Result := ExpandConstant('{param:KARAHIMEUPDATE|0}') = '1';
end;

function HasRuntime(Hive: Integer): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(Hive, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Version)
    and (Version <> '') and (Version <> '0.0.0.0');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  Result := '';
  if not (HasRuntime(HKLM32) or HasRuntime(HKCU)) then begin
    ExtractTemporaryFile('WebView2Setup.exe');
    if not Exec(ExpandConstant('{tmp}\WebView2Setup.exe'), '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, Code)
      or not (HasRuntime(HKLM32) or HasRuntime(HKCU)) then
      Result := 'Install Microsoft Edge WebView2 Runtime and run this installer again.';
  end;
end;
