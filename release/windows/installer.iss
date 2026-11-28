; Windows installer for one Kairos program (Inno Setup 6.3 or newer).
;
; release/build.py compiles this twice -- once for "Kairos", once for
; "Kairos Server" -- passing the values below with /D. It installs for the
; current person only (no administrator rights needed), into
; %LOCALAPPDATA%\Programs\<name>, with a Start-menu entry, an optional desktop
; icon, and an uninstaller in Settings > Apps.
;
; The program's own data (the server's database, uploads and project files)
; lives in %LOCALAPPDATA%\Kairos\..., not here, so uninstalling or upgrading
; never deletes it.

#ifndef AppName
  #error Build this with release/build.py, which passes AppName, AppId and the rest.
#endif

[Setup]
; AppId must never change for a program: it's how a newer installer finds and
; replaces the version already installed. build.py passes it as "{{GUID}":
; "{{" is how Inno Setup writes a literal "{".
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Technical Difficulties
AppPublisherURL=https://github.com/Ktang2001/Kairos
AppSupportURL=https://github.com/Ktang2001/Kairos/issues
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
LicenseFile={#LicenseFile}
OutputDir={#OutputDir}
OutputBaseFilename={#OutputName}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; An upgrade replaces the program's files completely, so nothing left over
; from an older version gets loaded by mistake.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
