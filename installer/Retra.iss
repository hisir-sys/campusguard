; Retra Windows installer (Inno Setup 6).
; Built by .github/workflows/windows-release.yml:
;   iscc /DAppVersion=<build number> installer\Retra.iss

#ifndef AppVersion
  #define AppVersion "0"
#endif

[Setup]
AppId={{6F1C7B3E-4A52-4D8B-9E37-2B0A5C91D4F8}
AppName=Retra
AppVersion={#AppVersion}
AppVerName=Retra {#AppVersion}
AppPublisher=Retra
AppPublisherURL=https://campusguardweb.vercel.app
AppSupportURL=https://campusguardweb.vercel.app
; Per-user install: no administrator prompt, so silent auto-updates just work.
PrivilegesRequired=lowest
DefaultDirName={autopf}\Retra
DefaultGroupName=Retra
DisableProgramGroupPage=yes
LicenseFile=terms.txt
SetupIconFile=..\assets\campusguard.ico
UninstallDisplayIcon={app}\Retra.exe
OutputDir=..\dist
OutputBaseFilename=Retra-Setup
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\dist\Retra\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Leftovers from the app's old name (CampusGuard).
Type: files; Name: "{app}\CampusGuard.exe"
Type: files; Name: "{autoprograms}\CampusGuard.lnk"
Type: files; Name: "{autodesktop}\CampusGuard.lnk"

[Icons]
Name: "{autoprograms}\Retra"; Filename: "{app}\Retra.exe"
Name: "{autodesktop}\Retra"; Filename: "{app}\Retra.exe"; Tasks: desktopicon

[Run]
; Interactive install: offer to start Retra on the last page.
Filename: "{app}\Retra.exe"; Description: "Launch Retra"; Flags: nowait postinstall skipifsilent
; Silent update (started by the app itself): reopen Retra automatically.
Filename: "{app}\Retra.exe"; Flags: nowait; Check: WizardSilent
