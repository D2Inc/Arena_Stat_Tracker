; Inno Setup script for Arena Stat Tracker. Built by packaging\build.ps1 or the GitHub workflow.
; Installs for the current user only (no admin prompt). Your stats live in %LOCALAPPDATA%\ArenaStatTracker (or the folder older versions used)
; and are kept when you uninstall.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F0B7C1E-5B7A-4E44-9C3E-2B8E5A1D7C41}
AppName=Arena Stat Tracker
AppVersion={#AppVersion}
AppPublisher=Arena Stat Tracker
DefaultDirName={localappdata}\Programs\Arena Stat Tracker
DefaultGroupName=Arena Stat Tracker
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=Output
OutputBaseFilename=ArenaStatTracker-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=app.ico
CloseApplications=yes
UninstallDisplayIcon={app}\ArenaStatTracker.exe
VersionInfoVersion={#AppVersion}
VersionInfoCompany=Arena Stat Tracker
VersionInfoDescription=Arena Stat Tracker installer
VersionInfoProductName=Arena Stat Tracker
AppPublisherURL=https://github.com/D2Studios/Arena_Stat_Tracker

[Tasks]
Name: "startup"; Description: "Start Arena Stat Tracker when Windows starts (minimized)"
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "dist\ArenaStatTracker\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; The app was called MTGBot Tracker up to 0.6.4: remove its old exe and shortcuts on upgrade.
Type: files; Name: "{app}\MTGBotTracker.exe"
Type: files; Name: "{group}\MTGBot Tracker.lnk"
Type: files; Name: "{userdesktop}\MTGBot Tracker.lnk"
Type: files; Name: "{userstartup}\MTGBot Tracker.lnk"

[Icons]
Name: "{group}\Arena Stat Tracker"; Filename: "{app}\ArenaStatTracker.exe"
Name: "{userdesktop}\Arena Stat Tracker"; Filename: "{app}\ArenaStatTracker.exe"; Tasks: desktopicon
Name: "{userstartup}\Arena Stat Tracker"; Filename: "{app}\ArenaStatTracker.exe"; Parameters: "--minimized"; Tasks: startup

[Run]
Filename: "{app}\ArenaStatTracker.exe"; Description: "Open Arena Stat Tracker now"; Flags: nowait postinstall skipifsilent
; After an in-app update (silent install), reopen the app.
Filename: "{app}\ArenaStatTracker.exe"; Flags: nowait; Check: WizardSilent
