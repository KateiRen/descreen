@echo off
uv sync --locked --project "%~dp0."
if errorlevel 1 (
    pause
    exit /b 1
)
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0descreen_gui.py" %*
