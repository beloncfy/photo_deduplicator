@echo off
setlocal EnableExtensions
REM ---------------------------------------------------------------
REM  Build PhotoDeduplicator.exe  -  by beloncfy  (Windows, Python 3.9+)
REM  Double-click this file, or run it from a Command Prompt.
REM ---------------------------------------------------------------
cd /d "%~dp0"

echo Looking for Python...
set "PYEXE="

REM 1) the "py" launcher installed by the python.org installer (works even without PATH)
for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PYEXE=%%P"

REM 2) "python" on PATH (the Microsoft Store placeholder fails this test and is skipped)
if not defined PYEXE (
  for /f "delims=" %%P in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
)

REM 3) usual install folders
if not defined PYEXE (
  for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*" "%ProgramFiles(x86)%\Python3*" "C:\Python3*") do (
    if exist "%%~D\python.exe" set "PYEXE=%%~D\python.exe"
  )
)

if not defined PYEXE goto :nopython
"%PYEXE%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" || goto :oldpython
echo Using: %PYEXE%
"%PYEXE%" --version

echo.
echo Creating build environment...
if not exist ".venv\Scripts\python.exe" (
  "%PYEXE%" -m venv .venv || goto :err
)
set "VPY=%~dp0.venv\Scripts\python.exe"
"%VPY%" -m pip install --upgrade pip
"%VPY%" -m pip install -r requirements.txt || goto :err

echo.
echo Building PhotoDeduplicator.exe (this takes a few minutes)...
"%VPY%" -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name PhotoDeduplicator ^
  --collect-all customtkinter ^
  --add-data "models;models" ^
  --collect-all pillow_heif ^
  --hidden-import send2trash ^
  photo_dedup_gui.py || goto :err

echo.
echo ===========================================================
echo  Done!  Your program is:  %~dp0dist\PhotoDeduplicator.exe
echo ===========================================================
pause
exit /b 0

:nopython
echo.
echo  Python could not be found.
echo  1. Download Python from https://www.python.org/downloads/windows/
echo  2. In the installer, TICK "Add python.exe to PATH" and keep "py launcher" ticked.
echo  3. Also turn off the Microsoft Store shortcuts:
echo     Settings ^> Apps ^> Advanced app settings ^> App execution aliases
echo     -^> switch OFF "python.exe" and "python3.exe" (App Installer).
echo  4. Close this window and run build_exe.bat again.
pause
exit /b 1

:oldpython
echo.
echo  Found %PYEXE% but it is older than Python 3.9. Please install a newer Python.
pause
exit /b 1

:err
echo.
echo  BUILD FAILED - see the messages above.
pause
exit /b 1
