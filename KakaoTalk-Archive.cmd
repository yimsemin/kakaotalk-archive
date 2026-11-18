@echo off
chcp 65001 > nul
title KakaoTalk Archive - 이 창을 닫으면 꺼집니다
cd /d "%~dp0"

rem uv를 PATH에서 찾고, 없으면 흔한 설치 위치를 차례로 찾는다.
set "UVEXE="
for %%P in (uv.exe) do set "UVEXE=%%~$PATH:P"
if not defined UVEXE if exist "%USERPROFILE%\.local\bin\uv.exe" set "UVEXE=%USERPROFILE%\.local\bin\uv.exe"
if not defined UVEXE if exist "%LOCALAPPDATA%\Programs\uv\uv.exe" set "UVEXE=%LOCALAPPDATA%\Programs\uv\uv.exe"
if not defined UVEXE for /d %%D in ("%APPDATA%\Python\Python3*") do if exist "%%D\Scripts\uv.exe" set "UVEXE=%%D\Scripts\uv.exe"

if not defined UVEXE (
  echo uv를 찾지 못했습니다.
  echo 1. uv가 설치되어 있지 않다면 README의 "대시보드로 쓰기" 1번 안내대로 설치하세요.
  echo 2. 방금 설치했다면 이 창을 닫고 컴퓨터를 다시 로그인한 뒤 다시 실행하세요.
  pause
  exit /b 1
)

"%UVEXE%" run python -m kakaotalk_archive dashboard
echo.
echo KakaoTalk Archive가 꺼졌습니다. 이 창을 닫아도 됩니다.
pause
