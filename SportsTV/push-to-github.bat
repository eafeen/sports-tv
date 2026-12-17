@echo off
chcp 65001 >nul
echo ============================================
echo   SportsTV - push to your GitHub repo
echo ============================================
echo.

rem ---- locate git.exe: PATH first, then WorkBuddy portable git ----
set "GITEXE="
for /f "delims=" %%i in ('where git 2^>nul') do (
  if not defined GITEXE set "GITEXE=%%i"
)
if not defined GITEXE (
  for %%D in (C D E F) do (
    if exist "%%D:\Users\%USERNAME%\AppData\Local\Programs\WorkBuddy\versions" (
      for /d %%V in ("%%D:\Users\%USERNAME%\AppData\Local\Programs\WorkBuddy\versions\*") do (
        if exist "%%~V\resources\vendor\PortableGit\mingw64\bin\git.exe" set "GITEXE=%%~V\resources\vendor\PortableGit\mingw64\bin\git.exe"
      )
    )
  )
)
if not defined GITEXE (
  echo [ERROR] git.exe not found. Install Git for Windows first:
  echo   https://git-scm.com/download/win
  pause
  exit /b 1
)
echo Using git: %GITEXE%
echo.

echo Before running: create an EMPTY repo on GitHub in your browser
echo (no README, no license), then come back and run this script.
echo.
set /p GHUSER=GitHub username (e.g. eafeen): 
set /p GHREPO=Repo name (e.g. sports-tv): 
echo.
cd /d "%~dp0"

echo [1/6] git init
"%GITEXE%" init
"%GITEXE%" config user.email "sportstv@local"
"%GITEXE%" config user.name "SportsTV"
echo [2/6] git add .
"%GITEXE%" add .
echo [3/6] git commit
"%GITEXE%" commit -m "sports tvbox source"
echo [4/6] git branch -M main
"%GITEXE%" branch -M main
echo [5/6] git remote + push
"%GITEXE%" remote remove origin 2>nul
"%GITEXE%" remote add origin https://github.com/%GHUSER%/%GHREPO%.git
"%GITEXE%" push -u origin main
echo.
echo DONE. Paste this URL into TVBox:
echo https://raw.githubusercontent.com/%GHUSER%/%GHREPO%/main/sport.json
echo.
pause
