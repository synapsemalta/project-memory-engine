; Copyright 2026 Synapse Malta (Liam Debono)
; SPDX-License-Identifier: Apache-2.0
#ifndef ProductVersion
  #define ProductVersion "6.3.3"
#endif

[Setup]
AppId={{A2D8FE90-1B82-4BC6-83CC-7FE8F9B1B560}
AppName=Project Memory Setup
AppVersion={#ProductVersion}
AppPublisher=Project Memory
DefaultDirName={localappdata}\Programs\Project Memory Setup
DefaultGroupName=Project Memory
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Project-Memory-{#ProductVersion}-Windows-Setup-candidate
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=app-icon.ico
UninstallDisplayIcon={app}\Project Memory Setup.exe
; 6.7.0 Windows build 2 (W26): the installer never closes a program. If Project Memory Setup
; itself is open (it holds this mutex), the installer asks the person to close it first.
CloseApplications=no
RestartApplications=no
AppMutex=ProjectMemorySetupRunning

[Files]
Source: "..\dist\Project Memory Setup\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Project Memory Setup"; Filename: "{app}\Project Memory Setup.exe"

[Run]
Filename: "{app}\Project Memory Setup.exe"; Description: "Open Project Memory Setup"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\Project Memory Setup.exe"; Parameters: "--uninstall"; RunOnceId: "ProjectMemoryIntegrationReview"; Flags: waituntilterminated skipifdoesntexist

; Only this application's files are uninstalled by Windows. Managed integrations
; are removed through its Uninstall screen. Project data and shared runtimes live
; outside {app} and are intentionally never deleted by this installer.

[Code]
function VersionPart(var Value: String): Integer;
var Dot: Integer; Part: String;
begin
  Dot := Pos('.', Value);
  if Dot = 0 then begin Part := Value; Value := ''; end
  else begin Part := Copy(Value, 1, Dot - 1); Delete(Value, 1, Dot); end;
  Result := StrToIntDef(Part, -1);
end;

function InitializeSetup(): Boolean;
var Existing, Target: String; I, A, B, Comparison: Integer;
begin
  Result := True;
  if not RegQueryStringValue(HKCU64,
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\{A2D8FE90-1B82-4BC6-83CC-7FE8F9B1B560}_is1',
    'DisplayVersion', Existing) then Exit;
  Target := '{#ProductVersion}'; Comparison := 0;
  for I := 1 to 3 do begin
    A := VersionPart(Existing); B := VersionPart(Target);
    if (A < 0) or (B < 0) then begin
      MsgBox('The installed Project Memory version needs review. Use its setup app before replacing it.', mbError, MB_OK);
      Result := False; Exit;
    end;
    if Comparison = 0 then begin
      if A > B then Comparison := 1;
      if A < B then Comparison := -1;
    end;
  end;
  if (Existing <> '') or (Comparison > 0) then begin
    MsgBox('A newer or unrecognized Project Memory setup is installed. This older package will not replace it.', mbError, MB_OK);
    Result := False;
  end;
end;
