; Windows installer for jirio (Inno Setup 6). Built by .github/workflows/build.yml:
;   iscc /DAppVersion=0.3.0 installer\jirio.iss
; from the PyInstaller one-folder build in dist\jirio.
;
; Installs per user (%LOCALAPPDATA%\Programs\jirio) so no admin rights are
; needed; the first page offers an all-users install for those who have them.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; Never change AppId: it's how upgrades and the uninstaller find the install
AppId={{F48190A9-86D7-4433-8C23-9ECAD8AA1A30}
AppName=jirio
AppVersion={#AppVersion}
AppVerName=jirio {#AppVersion}
AppPublisher=Tom Norton
AppPublisherURL=https://github.com/tmnrtn/jirio
DefaultDirName={autopf}\jirio
DefaultGroupName=jirio
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=jirio-setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\jirio.exe
UninstallDisplayName=jirio

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\jirio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

; An upgrade replaces the whole folder, so files dropped by a newer build don't linger
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\jirio"; Filename: "{app}\jirio.exe"
Name: "{autodesktop}\jirio"; Filename: "{app}\jirio.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\jirio.exe"; Description: "{cm:LaunchProgram,jirio}"; Flags: nowait postinstall skipifsilent
