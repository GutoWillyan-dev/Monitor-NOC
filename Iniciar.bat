@echo off
setlocal
cd /d "%~dp0"

if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv || goto erro
)

if not exist src\connectivity_gui.py goto erro
if not exist build_release.py goto erro

rem Sempre recria o pacote a partir do código-fonte atual para evitar ZIP antigo.
.venv\Scripts\python.exe build_release.py || goto erro
if not exist releases\MonitorNOC_0.9.1_app.zip goto erro

if not exist _runtime mkdir _runtime
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%CD%\releases\MonitorNOC_0.9.1_app.zip' -DestinationPath '%CD%\_runtime' -Force" || goto erro
if not exist _runtime\connectivity_gui.py goto erro

start "Monitor NOC" .venv\Scripts\pythonw.exe "%CD%\_runtime\connectivity_gui.py"
exit /b 0

:erro
echo Falha ao preparar o Monitor NOC. Verifique Python 3.10+ e PowerShell.
pause
exit /b 1