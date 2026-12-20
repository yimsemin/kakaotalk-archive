@echo off
rem Keep this file ASCII only. cmd mis-parses non-ASCII bytes and breaks lines.
rem Korean text lives in scripts\*.txt and is shown with type.
title KakaoTalk Archive - close this window to stop
cd /d "%~dp0"

set "UVEXE="
for %%P in (uv.exe) do set "UVEXE=%%~$PATH:P"
if not defined UVEXE if exist "%USERPROFILE%\.local\bin\uv.exe" set "UVEXE=%USERPROFILE%\.local\bin\uv.exe"
if not defined UVEXE if exist "%LOCALAPPDATA%\Programs\uv\uv.exe" set "UVEXE=%LOCALAPPDATA%\Programs\uv\uv.exe"
if not defined UVEXE for /d %%D in ("%APPDATA%\Python\Python3*") do if exist "%%D\Scripts\uv.exe" set "UVEXE=%%D\Scripts\uv.exe"
if not defined UVEXE for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if exist "%%D\Scripts\uv.exe" set "UVEXE=%%D\Scripts\uv.exe"
if defined UVEXE if "%~1"=="desktop" goto desktop
if defined UVEXE if "%~1"=="job" goto job
if defined UVEXE goto run

chcp 65001 > nul
type "scripts\uv-missing.txt"
echo.
pause
exit /b 1

:desktop
rem Started by KakaoTalk-Archive-Desktop.cmd.
"%UVEXE%" run python -m kakaotalk_archive desktop
echo.
pause
exit /b

:job
rem Started inside the separate desktop by "desktop --run". Runs the backup with the given run options, then exits.
title KakaoTalk backup in progress - do not close this window
set "JOBARGS="
for /f "tokens=1,* delims= " %%A in ("%*") do set "JOBARGS=%%B"
"%UVEXE%" run python -m kakaotalk_archive run --yes --inside-desktop %JOBARGS%
exit /b %errorlevel%

:run
set "DASHFLAGS="
if "%~1"=="inside" set "DASHFLAGS=--inside-desktop"
if "%~2"=="edge" set "DASHFLAGS=%DASHFLAGS% --edge"
"%UVEXE%" run python -m kakaotalk_archive dashboard %DASHFLAGS%
set "CODE=%errorlevel%"
title KakaoTalk Archive
chcp 65001 > nul
echo.
rem Exit code 4: another window of this folder is already running the dashboard.
if "%CODE%"=="4" (type "scripts\dashboard-already-running.txt") else (type "scripts\dashboard-stopped.txt")
pause
