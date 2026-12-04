@echo off
setlocal
cd /d "%~dp0"

REM One-click local build. ASCII only: Chinese Windows cmd is GBK.
REM Output: dist\multichat-ai-windows\multichat-ai-windows.exe

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtualenv .venv ...
    python -m venv .venv || goto :fail
)
call ".venv\Scripts\activate.bat" || goto :fail

echo Installing dependencies ...
python -m pip install -r requirements.txt pyinstaller || goto :fail

echo Building ...
pyinstaller --noconfirm --clean multichat.spec || goto :fail
copy /Y README.md dist\multichat-ai-windows\README.md >nul || goto :fail
copy /Y LICENSE dist\multichat-ai-windows\LICENSE >nul || goto :fail
copy /Y NOTICE dist\multichat-ai-windows\NOTICE >nul || goto :fail
powershell -NoProfile -Command "Compress-Archive -Path 'dist\multichat-ai-windows' -DestinationPath 'dist\multichat-ai-windows-preview.zip' -Force" || goto :fail

echo.
echo Build OK.
echo   %cd%\dist\multichat-ai-windows\multichat-ai-windows.exe
echo   %cd%\dist\multichat-ai-windows-preview.zip
echo Ship the whole dist\multichat-ai-windows folder: the exe needs the files next to it.
pause
exit /b 0

:fail
echo.
echo Build FAILED. Scroll up for the error.
pause
exit /b 1
