; Inno Setup 7.1.1. Per-user app files only; never touch private evidence.
#ifndef Bundle
  #error Bundle is required
#endif
#ifndef Output
  #error Output is required
#endif
[Setup]
AppId={{8BB2B30E-43CE-4C10-970E-C980D05868A9}
AppName=ARCADE Local Experiment
AppVersion=1.0.0
DefaultDirName={localappdata}\Programs\ARCADE Local Experiment
DefaultGroupName=ARCADE Local Experiment
PrivilegesRequired=lowest
OutputDir={#Output}
OutputBaseFilename=ARCADE-Local-Experiment-windows-{#Arch}-setup
SetupIconFile={#AppIcon}
UninstallDisplayIcon={app}\ARCADE Local Experiment.exe
CloseApplications=no
RestartApplications=no
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
ArchitecturesAllowed={#AllowedArch}
SetupArchitecture=x64
ArchitecturesInstallIn64BitMode={#AllowedArch}
MinVersion=10.0
InfoAfterFile={#Guide}

[Files]
Source: "{#Bundle}\*"; DestDir: "{app}"; Excludes: "install.lock"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\ARCADE Local Experiment"; Filename: "{app}\ARCADE Local Experiment.exe"
Name: "{group}\Uninstall ARCADE Local Experiment"; Filename: "{uninstallexe}"

[Code]
const
  INVALID_HANDLE_VALUE = -1;
var
  Lease: THandle;
function CreateFileW(Name: String; Access, Share: LongWord; Security: Integer; Creation, Flags: LongWord; Template: Integer): THandle;
  external 'CreateFileW@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';

function LockInstall(): Boolean;
var
  Folder: String;
begin
  Folder := ExpandConstant('{app}');
  ForceDirectories(Folder);
  Lease := CreateFileW(Folder + '\install.lock', $C0000000, 0, 0, 4, $80, 0);
  Result := Lease <> INVALID_HANDLE_VALUE;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if not LockInstall() then
    Result := 'ARCADE is running or its installation cannot be locked. Stop experiments and schedules, use Stop when idle, then close all launchers. Nothing was replaced.';
end;

function InitializeUninstall(): Boolean;
begin
  Result := LockInstall();
  if not Result then
    SuppressibleMsgBox('ARCADE is running or its installation cannot be locked. Stop its worker and close all launchers before uninstalling. Your saved data was retained.', mbError, MB_OK, IDOK);
end;

procedure DeinitializeSetup();
begin
  if (Lease <> 0) and (Lease <> INVALID_HANDLE_VALUE) then CloseHandle(Lease);
end;

procedure DeinitializeUninstall();
begin
  if (Lease <> 0) and (Lease <> INVALID_HANDLE_VALUE) then begin
    CloseHandle(Lease);
    DeleteFile(ExpandConstant('{app}\install.lock'));
    RemoveDir(ExpandConstant('{app}'));
  end;
end;
