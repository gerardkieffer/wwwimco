@echo off
rem Builds dist\wwwimco.exe (single file, no console window).
rem Requires Python 3.10+ on PATH. Only needed to build, not to run the EXE.
cd /d "%~dp0"
python -m pip install --upgrade pillow pyinstaller || goto :err
python -m PyInstaller --noconfirm --onefile --windowed --name wwwimco wwwimco.py || goto :err
echo.
echo Done: %~dp0dist\wwwimco.exe
exit /b 0
:err
echo Build failed.
exit /b 1
