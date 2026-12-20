@echo off
setlocal
cd /d "%~dp0"

if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv || goto erro
)

if not exist src\connectivity_gui.py goto erro
if not exist build_release.py goto erro

echo Validando o codigo e gerando o pacote do Monitor NOC...
.venv\Scripts\python.exe build_release.py || goto erro
if not exist releases\MonitorNOC_0.9.3_app.zip goto erro

if not exist _runtime mkdir _runtime
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%CD%\releases\MonitorNOC_0.9.3_app.zip' -DestinationPath '%CD%\_runtime' -Force" || goto erro
if not exist _runtime\connectivity_gui.py goto erro

echo Validando o arquivo extraido...
.venv\Scripts\python.exe -m py_compile _runtime\connectivity_gui.py || goto erro

start "Monitor NOC" "%CD%\.venv\Scripts\pythonw.exe" "%CD%\_runtime\connectivity_gui.py"
exit /b 0

:erro
echo.
echo Falha ao preparar o Monitor NOC. A mensagem acima indica a etapa com erro.
echo Verifique Python 3.10+ e Windows PowerShell.
pause
exit /b 1