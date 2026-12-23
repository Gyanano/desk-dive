@echo off
chcp 65001 >nul
set "ROOT=%~dp0"
if not exist "%ROOT%.venv\Scripts\pythonw.exe" (
    echo DeskDive environment not initialized yet. Running setup.bat ...
    call "%ROOT%setup.bat"
    if not exist "%ROOT%.venv\Scripts\pythonw.exe" exit /b 1
)
start "" /D "%ROOT%" "%ROOT%.venv\Scripts\pythonw.exe" "%ROOT%main.py" %*
