#ifndef BundleDir
  #error Compile using build.ps1 with the Inno Setup compiler path.
#endif

[Setup]
AppId=RunnerData.LocalDesktop
AppName=长风赴遥 · StrideFlux
AppPublisher=GbComG
AppVersion=1.5.0
DefaultDirName={localappdata}\Programs\RunnerData
DefaultGroupName=StrideFlux
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputBaseFilename=StrideFlux-Setup
VersionInfoDescription=长风赴遥 · StrideFlux 安装程序
VersionInfoVersion=1.5.0.0
VersionInfoProductName=长风赴遥 · StrideFlux
SetupIconFile=brand\RunnerData.ico
UninstallDisplayIcon={app}\RunnerData.exe,0
CloseApplications=yes
RestartApplications=no
DisableProgramGroupPage=yes

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"

[Icons]
Name: "{autoprograms}\长风赴遥 · StrideFlux"; Filename: "{app}\RunnerData.exe"; WorkingDir: "{app}"; IconFilename: "{app}\RunnerData.exe"; IconIndex: 0; AppUserModelID: "RunnerData.LocalDesktop"
Name: "{autodesktop}\长风赴遥 · StrideFlux"; Filename: "{app}\RunnerData.exe"; WorkingDir: "{app}"; IconFilename: "{app}\RunnerData.exe"; IconIndex: 0; AppUserModelID: "RunnerData.LocalDesktop"; Tasks: desktopicon

Name: "{autoprograms}\StrideFlux 备份"; Filename: "{app}\RunnerData.exe"; Parameters: "--maintenance backup"; WorkingDir: "{app}"; IconFilename: "{app}\RunnerData.exe"; IconIndex: 0; AppUserModelID: "RunnerData.LocalDesktop"
Name: "{autoprograms}\StrideFlux 恢复"; Filename: "{app}\RunnerData.exe"; Parameters: "--maintenance restore"; WorkingDir: "{app}"; IconFilename: "{app}\RunnerData.exe"; IconIndex: 0; AppUserModelID: "RunnerData.LocalDesktop"
Name: "{autoprograms}\StrideFlux 打开恢复副本"; Filename: "{app}\RunnerData.exe"; Parameters: "--maintenance open-copy"; WorkingDir: "{app}"; IconFilename: "{app}\RunnerData.exe"; IconIndex: 0; AppUserModelID: "RunnerData.LocalDesktop"

[InstallDelete]
Type: files; Name: "{autodesktop}\RunnerData.lnk"; Check: IsRunnerDataShortcut('{autodesktop}\RunnerData.lnk', '')
Type: files; Name: "{autoprograms}\RunnerData.lnk"; Check: IsRunnerDataShortcut('{autoprograms}\RunnerData.lnk', '')
Type: files; Name: "{autoprograms}\RunnerData Backup.lnk"; Check: IsRunnerDataShortcut('{autoprograms}\RunnerData Backup.lnk', '--maintenance backup')
Type: files; Name: "{autoprograms}\RunnerData Restore.lnk"; Check: IsRunnerDataShortcut('{autoprograms}\RunnerData Restore.lnk', '--maintenance restore')
Type: files; Name: "{autoprograms}\RunnerData Open Recovered Copy.lnk"; Check: IsRunnerDataShortcut('{autoprograms}\RunnerData Open Recovered Copy.lnk', '--maintenance open-copy')

[Run]
Filename: "{app}\RunnerData.exe"; WorkingDir: "{app}"; Description: "打开长风赴遥 · StrideFlux"; Flags: nowait postinstall skipifsilent


[Code]
function IsRunnerDataShortcut(ConstExpr, StockArguments: String): Boolean;
var
  Shell, Link: Variant;
  Path: String;
begin
  Result := False;
  Path := ExpandConstant(ConstExpr);
  if not FileExists(Path) then Exit;
  try
    Shell := CreateOleObject('WScript.Shell');
    Link := Shell.CreateShortcut(Path);
    Result := (CompareText(Link.TargetPath, ExpandConstant('{app}\RunnerData.exe')) = 0)
      and (CompareText(Link.WorkingDirectory, ExpandConstant('{app}')) = 0)
      and (Link.Arguments = StockArguments);
  except
    Log('Legacy shortcut target could not be verified.');
  end;
end;
