; The Windows setup file. Built by build.py, which passes Version, Site and Stage.
#define App "ModelVault"

[Setup]
AppId={{7E0B0E3B-5D0C-4E8E-9C39-6B1C5C1D2A47}
AppName={#App}
AppVersion={#Version}
AppVerName={#App}
AppPublisher={#App}
DefaultDirName={localappdata}\Programs\{#App}
PrivilegesRequired=lowest
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableWelcomePage=no
DisableDirPage=yes
DisableProgramGroupPage=yes
CloseApplications=no
WizardStyle=modern
SetupIconFile={#Stage}\app\modelvault.ico
UninstallDisplayIcon={app}\app\modelvault.ico
OutputBaseFilename=ModelVault-Setup
Compression=lzma2/max
SolidCompression=yes

[Messages]
WelcomeLabel2=This installs ModelVault, so your website can store Hugging Face models in your Telegram channel from this PC.%n%nIt is installed for you only and doesn't need an administrator. If ModelVault is already installed, this updates it and keeps your Telegram login and your list of models.

[InstallDelete]
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userprograms}\ModelVault\ModelVault"; Filename: "{app}\python\python.exe"; Parameters: """{app}\app\modelvault.py"" web"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\modelvault.ico"; Comment: "Everything ModelVault can do, on a page on this PC"
Name: "{userprograms}\ModelVault\ModelVault Telegram setup"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\modelvault.py"" setup --web"; WorkingDir: "{app}\app"; IconFilename: "{app}\app\modelvault.ico"; Comment: "Log in to Telegram and choose the channel"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\app\modelvault.py"" setup --web"; WorkingDir: "{app}\app"; Description: "Connect Telegram now (opens a page in your browser)"; Flags: postinstall nowait skipifsilent; Check: not TelegramReady
Filename: "{#Site}"; Description: "Open the website"; Flags: postinstall shellexec nowait skipifsilent; Check: TelegramReady

[UninstallDelete]
Type: filesandordirs; Name: "{app}\app"
Type: filesandordirs; Name: "{app}\python"

[Code]
function DataFolder: String;
begin
  Result := GetEnv('MODELVAULT_HOME');
  if Result = '' then
    Result := GetEnv('USERPROFILE') + '\.modelvault';
end;

function TelegramReady: Boolean;
var
  Saved: AnsiString;
begin
  Result := LoadStringFromFile(DataFolder + '\config.json', Saved) and (Pos('"channel"', String(Saved)) > 0);
end;

{ Windows won't open a program for writing while it runs. Never closes ModelVault itself, because it may be storing a model. }
function Running: Boolean;
var
  Name: String;
  Index: Integer;
  Test: TFileStream;
begin
  Result := False;
  for Index := 0 to 1 do
  begin
    if Index = 0 then Name := 'python.exe' else Name := 'pythonw.exe';
    Name := ExpandConstant('{app}\python\') + Name;
    if FileExists(Name) then
      try
        Test := TFileStream.Create(Name, fmOpenReadWrite);
        Test.Free;
      except
        Result := True;
      end;
  end;
end;

const
  StillRunning = 'ModelVault is still running. If it is storing a model, wait until it has finished. Then click Disconnect on the website, close any ModelVault window, and try again.';

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if Running then Result := StillRunning else Result := '';
end;

function ModelVault(Arguments: String): Boolean;
var
  Code: Integer;
begin
  Result := Exec(ExpandConstant('{app}\python\python.exe'), ExpandConstant('"{app}\app\modelvault.py" ') + Arguments,
                 ExpandConstant('{app}\app'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and not ModelVault('connect {#Site}') then
    SuppressibleMsgBox('ModelVault was installed, but the Connect to PC button could not be set up. Run this setup again. If that does not help, your antivirus may be blocking it.',
                       mbError, MB_OK, IDOK);
end;

function InitializeUninstall: Boolean;
begin
  Result := not Running;
  if not Result then
    SuppressibleMsgBox(StillRunning, mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Command: String;
begin
  { Only undo the Connect button if it starts this copy, not one installed some other way. }
  if (CurUninstallStep = usUninstall)
     and RegQueryStringValue(HKEY_CURRENT_USER, 'Software\Classes\modelvault\shell\open\command', '', Command)
     and (Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Command)) > 0) then
    ModelVault('connect --remove');
  if CurUninstallStep = usPostUninstall then
    SuppressibleMsgBox('ModelVault is removed. Your stored models are still in Telegram.' #13#10#13#10
                       'Your Telegram login and list of models are still on this PC, in case you install it again:' #13#10 + DataFolder,
                       mbInformation, MB_OK, IDOK);
end;
