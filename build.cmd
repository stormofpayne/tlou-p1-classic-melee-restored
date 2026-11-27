@echo off
rem Builds dist\ClassicMeleeRestored.exe (needs 64-bit Python 3 for Windows).
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv || exit /b 1
)
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements-build.txt || exit /b 1
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name ClassicMeleeRestored gui.py || exit /b 1
echo.
echo Built dist\ClassicMeleeRestored.exe
