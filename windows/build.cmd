@echo off
rem Build claw.exe, the Windows helper of Key Condom, into the folder of keycondom.py.
rem The C# compiler of the .NET Framework 4 is on each Windows 10 and 11: nothing to install.
rem The web view is Microsoft Edge WebView2. This script fetches one pinned version of the official
rem Microsoft.Web.WebView2 package from nuget.org, checks its SHA-256 (as build-app.sh does for Sparkle),
rem and copies the three files that claw.exe needs next to claw.exe:
rem   Microsoft.Web.WebView2.Core.dll, Microsoft.Web.WebView2.WinForms.dll, WebView2Loader.dll (x64)
rem "build.cmd test" also builds windows\testform.exe, the test window of the CI.
setlocal
set "WV_VER=1.0.3719.77"
set "WV_SHA=2f6be3a10a1a8d6d1fde986af4131dab344f8181fffe75590824e0f4b037ed73"
set "WV_URL=https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/%WV_VER%"
set "WV_CACHE=%~dp0webview2"
set "WV_PKG=%WV_CACHE%\Microsoft.Web.WebView2.%WV_VER%.nupkg"
set "WV=%WV_CACHE%\%WV_VER%"
set "FW=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319"
if not exist "%FW%\csc.exe" set "FW=%WINDIR%\Microsoft.NET\Framework\v4.0.30319"
if not exist "%FW%\csc.exe" (
  echo The C# compiler of the .NET Framework 4 is not on this computer.
  exit /b 1
)

rem ---- the WebView2 files: from the cache folder, else from the pinned package
if exist "%WV%\Microsoft.Web.WebView2.Core.dll" if exist "%WV%\Microsoft.Web.WebView2.WinForms.dll" if exist "%WV%\WebView2Loader.dll" goto have
if not exist "%WV_CACHE%" mkdir "%WV_CACHE%"
if exist "%WV_PKG%" goto check
echo Downloading Microsoft.Web.WebView2 %WV_VER% from nuget.org
curl.exe -sSL --fail -o "%WV_PKG%" "%WV_URL%" 2>nul
if not errorlevel 1 goto check
del "%WV_PKG%" 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; $ProgressPreference = 'SilentlyContinue'; Invoke-WebRequest -UseBasicParsing -Uri '%WV_URL%' -OutFile '%WV_PKG%'"
if errorlevel 1 (
  echo The WebView2 package could not be downloaded.
  del "%WV_PKG%" 2>nul
  exit /b 1
)
:check
powershell -NoProfile -ExecutionPolicy Bypass -Command "$h = (Get-FileHash -Algorithm SHA256 -LiteralPath '%WV_PKG%').Hash; if ($h -ne '%WV_SHA%') { Write-Host ('The WebView2 package has the wrong SHA-256: ' + $h); exit 1 }"
if errorlevel 1 (
  del "%WV_PKG%" 2>nul
  exit /b 1
)
set "WV_TMP=%WV_CACHE%\unpack"
if exist "%WV_TMP%" rmdir /s /q "%WV_TMP%"
mkdir "%WV_TMP%"
"%SystemRoot%\System32\tar.exe" -xf "%WV_PKG%" -C "%WV_TMP%" "lib/net462/Microsoft.Web.WebView2.Core.dll" "lib/net462/Microsoft.Web.WebView2.WinForms.dll" "runtimes/win-x64/native/WebView2Loader.dll" 2>nul
if not errorlevel 1 goto unpacked
copy /y "%WV_PKG%" "%WV_TMP%\package.zip" >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%WV_TMP%\package.zip' -DestinationPath '%WV_TMP%' -Force"
if errorlevel 1 (
  echo The WebView2 package could not be unpacked.
  exit /b 1
)
:unpacked
if exist "%WV%" rmdir /s /q "%WV%"
mkdir "%WV%"
copy /y "%WV_TMP%\lib\net462\Microsoft.Web.WebView2.Core.dll" "%WV%\" >nul
copy /y "%WV_TMP%\lib\net462\Microsoft.Web.WebView2.WinForms.dll" "%WV%\" >nul
copy /y "%WV_TMP%\runtimes\win-x64\native\WebView2Loader.dll" "%WV%\" >nul
rmdir /s /q "%WV_TMP%"
if not exist "%WV%\Microsoft.Web.WebView2.Core.dll" goto missing
if not exist "%WV%\Microsoft.Web.WebView2.WinForms.dll" goto missing
if not exist "%WV%\WebView2Loader.dll" goto missing
goto have
:missing
echo The WebView2 package does not hold the files that claw.exe needs.
exit /b 1

:have
rem x64: WebView2Loader.dll is the x64 one (a 64-bit Windows, or Windows on ARM that runs x64 programs)
"%FW%\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ /lib:"%FW%\WPF" /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Core.dll /r:UIAutomationClient.dll /r:UIAutomationTypes.dll /r:WindowsBase.dll /r:System.Web.Extensions.dll /r:"%WV%\Microsoft.Web.WebView2.Core.dll" /r:"%WV%\Microsoft.Web.WebView2.WinForms.dll" /out:"%~dp0..\claw.exe" "%~dp0claw.cs"
if errorlevel 1 exit /b 1
copy /y "%WV%\Microsoft.Web.WebView2.Core.dll" "%~dp0..\" >nul
copy /y "%WV%\Microsoft.Web.WebView2.WinForms.dll" "%~dp0..\" >nul
copy /y "%WV%\WebView2Loader.dll" "%~dp0..\" >nul
if /i "%~1"=="test" (
  "%FW%\csc.exe" /nologo /target:winexe /optimize+ /r:System.Windows.Forms.dll /r:System.Drawing.dll /out:"%~dp0testform.exe" "%~dp0testform.cs"
  if errorlevel 1 exit /b 1
)
echo Built claw.exe
