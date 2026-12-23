[Setup]
AppId=StellarStar255.StellarImageViewer
AppName=Stellar Image Viewer
AppVersion=1.0.0
AppPublisher=StellarStar255
DefaultDirName={localappdata}\Programs\Stellar Image Viewer
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\release
OutputBaseFilename=StellarImageViewer-1.0.0-Windows-x64-Setup
SetupIconFile=..\build\viewer.ico
UninstallDisplayIcon={app}\StellarImageViewer.exe
Compression=lzma2/fast
SolidCompression=yes
ChangesAssociations=yes

[Files]
Source: "..\dist\StellarImageViewer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Stellar Image Viewer"; Filename: "{app}\StellarImageViewer.exe"
Name: "{autodesktop}\Stellar Image Viewer"; Filename: "{app}\StellarImageViewer.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Registry]
Root: HKCU; Subkey: "Software\Classes\Applications\StellarImageViewer.exe"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "Stellar Image Viewer"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\Applications\StellarImageViewer.exe\shell\open\command"; ValueType: string; ValueData: """{app}\StellarImageViewer.exe"" ""%1"""
