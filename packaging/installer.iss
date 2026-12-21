; Inno Setup script for MTGBot Tracker. Built by packaging\build.ps1 or the GitHub workflow.
; Installs for the current user only (no admin prompt). Your stats live in %LOCALAPPDATA%\mtgbot
; and are kept when you uninstall.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F0B7C1E-5B7A-4E44-9C3E-2B8E5A1D7C41}
AppName=MTGBot Tracker
AppVersion={#AppVersion}
AppPublisher=MTGBot
DefaultDirName={localappdata}\Programs\MTGBot Tracker
DefaultGroupName=MTGBot Tracker
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=Output
OutputBaseFilename=MTGBotTracker-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
UninstallDisplayIcon={app}\MTGBotTracker.exe
VersionInfoVersion={#AppVersion}
VersionInfoCompany=MTGBot
VersionInfoDescription=MTGBot Tracker installer
VersionInfoProductName=MTGBot Tracker
AppPublisherURL=https://github.com/D2Inc/MTGBot_Tracker

[Tasks]
Name: "startup"; Description: "Start MTGBot Tracker when Windows starts (minimized)"
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "dist\MTGBotTracker\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\MTGBot Tracker"; Filename: "{app}\MTGBotTracker.exe"
Name: "{userdesktop}\MTGBot Tracker"; Filename: "{app}\MTGBotTracker.exe"; Tasks: desktopicon
Name: "{userstartup}\MTGBot Tracker"; Filename: "{app}\MTGBotTracker.exe"; Parameters: "--minimized"; Tasks: startup

[Run]
Filename: "{app}\MTGBotTracker.exe"; Description: "Open MTGBot Tracker now"; Flags: nowait postinstall skipifsilent
; After an in-app update (silent install), reopen the app.
Filename: "{app}\MTGBotTracker.exe"; Flags: nowait; Check: WizardSilent
