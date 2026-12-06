; Key Condom installer for Windows (Inno Setup). Installs for the current user, no administrator rights.
#define V GetEnv("KC_VERSION")
; The folder that the workflow fills (PyInstaller output, claw.exe, the WebView2 files, app.html). A file that is not
; there stops the build here, not on the computer of a person.
#if !FileExists(SourcePath + "..\build\pyi\keycondom\keycondom.exe")
  #error keycondom.exe is not in build\pyi\keycondom
#endif
#if !FileExists(SourcePath + "..\build\pyi\keycondom\claw.exe")
  #error claw.exe is not in build\pyi\keycondom
#endif
#if !FileExists(SourcePath + "..\build\pyi\keycondom\app.html")
  #error app.html is not in build\pyi\keycondom
#endif
#if !FileExists(SourcePath + "..\build\pyi\keycondom\Microsoft.Web.WebView2.Core.dll")
  #error Microsoft.Web.WebView2.Core.dll is not in build\pyi\keycondom
#endif
#if !FileExists(SourcePath + "..\build\pyi\keycondom\Microsoft.Web.WebView2.WinForms.dll")
  #error Microsoft.Web.WebView2.WinForms.dll is not in build\pyi\keycondom
#endif
#if !FileExists(SourcePath + "..\build\pyi\keycondom\WebView2Loader.dll")
  #error WebView2Loader.dll is not in build\pyi\keycondom
#endif

[Setup]
AppId={{6E1B7C0A-5C1D-4C55-9A61-KEYCONDOM001}
AppName=Key Condom
AppVersion={#V}
AppPublisher=publik
AppPublisherURL=https://publikhq.com/key-condom
DefaultDirName={localappdata}\Programs\Key Condom
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
DisableDirPage=yes
OutputDir=..\dist
OutputBaseFilename=key-condom-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=Key Condom
; a terminal that is opened after the install must see the new PATH entry (the entry itself is made by "keycondom path --add")
ChangesEnvironment=yes

[Files]
; all of the folder: keycondom.exe and its files, claw.exe, app.html, the three WebView2 files, the skill text
Source: "..\build\pyi\keycondom\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
; claw.exe is a window program: no console flashes. When the web view cannot open, claw.exe starts "keycondom.exe onboard" in a console itself.
Name: "{autoprograms}\Key Condom"; Filename: "{app}\claw.exe"; Parameters: "open"; WorkingDir: "{app}"

[Run]
; after the files are copied, also in a silent install: the command file of the installed program, then the PATH entry (once)
Filename: "{app}\keycondom.exe"; Parameters: "refresh"; Flags: runhidden waituntilterminated
Filename: "{app}\keycondom.exe"; Parameters: "path --add"; Flags: runhidden waituntilterminated
; the last page
Filename: "{app}\claw.exe"; Parameters: "open"; WorkingDir: "{app}"; Description: "Set up Key Condom (sign in and add it to your agent)"; Flags: postinstall nowait skipifsilent

[UninstallRun]
; first: delete keys with an expiry pending, clear a matching clipboard, and end running workers so keycondom.exe is not open
Filename: "{app}\keycondom.exe"; Parameters: "_stop"; Flags: runhidden waituntilterminated; RunOnceId: "KeyCondomStop"
; while keycondom.exe is still there: take the folder of the command out of the PATH of the user (only that one entry)
Filename: "{app}\keycondom.exe"; Parameters: "path --remove"; Flags: runhidden waituntilterminated; RunOnceId: "KeyCondomPathRemove"
; then the command file keycondom.cmd (in the default place; the [Code] part below also does the place of KEYCONDOM_HOME)
Filename: "{cmd}"; Parameters: "/C del /F /Q ""{%USERPROFILE}\.keycondom\bin\keycondom.cmd"""; Flags: runhidden waituntilterminated; RunOnceId: "KeyCondomCmdRemove"

[UninstallDelete]
Type: files; Name: "{%USERPROFILE}\.keycondom\bin\keycondom.cmd"

[Code]
// Remove the command file keycondom.cmd in the folder of KEYCONDOM_HOME (if set) and in the default folder.
// .keycondom (index.json without the expired keys, publik.json) and the skill files stay, as before.
procedure RemoveCommandFile(Home: String);
begin
  if Home <> '' then
  begin
    DeleteFile(Home + '\bin\keycondom.cmd');
    RemoveDir(Home + '\bin');
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usUninstall) or (CurUninstallStep = usPostUninstall) then
  begin
    RemoveCommandFile(GetEnv('KEYCONDOM_HOME'));
    RemoveCommandFile(GetEnv('USERPROFILE') + '\.keycondom');
  end;
end;
