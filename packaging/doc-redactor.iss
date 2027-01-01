[Setup]
AppId=doc-redactor
AppName=doc-redactor
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}.0
AppPublisher=Lwan12
AppPublisherURL=https://github.com/Lwan12/doc-redactor
DefaultDirName={localappdata}\Programs\doc-redactor
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\doc-redactor-gui.exe
OutputDir=..\dist
OutputBaseFilename=doc-redactor-setup
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern

[Files]
Source: "..\dist\doc-redactor\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\doc-redactor"; Filename: "{app}\doc-redactor-gui.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\doc-redactor-gui.exe"; Description: "Launch doc-redactor"; Flags: nowait postinstall skipifsilent
