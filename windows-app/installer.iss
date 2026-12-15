; Inno Setup: per-user install (no admin), Start menu entry, optional
; start with Windows, clean uninstall. Build: iscc installer.iss
#define AppVersion GetEnv("FREEFALL_VERSION")
#if AppVersion == ""
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6E7B1F2A-5C1D-4B8E-9A3F-F4EEFA11F0A1}
AppName=Freefall
AppVersion={#AppVersion}
AppPublisher=Freefall for Windows
DefaultDirName={localappdata}\Programs\Freefall
DefaultGroupName=Freefall
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=Freefall-Setup-{#AppVersion}
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\Freefall.exe
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041

[Tasks]
Name: "autostart"; Description: "Start Freefall when I sign in to Windows"; Flags: unchecked
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "dist\Freefall\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Freefall"; Filename: "{app}\Freefall.exe"
Name: "{autodesktop}\Freefall"; Filename: "{app}\Freefall.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "Freefall"; ValueData: """{app}\Freefall.exe"" --minimized"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\Freefall.exe"; Description: "Open Freefall"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "taskkill.exe"; Parameters: "/IM Freefall.exe /F"; Flags: runhidden; RunOnceId: "KillFreefall"
Filename: "taskkill.exe"; Parameters: "/IM freefall-windows.exe /F"; Flags: runhidden; RunOnceId: "KillEngine"
