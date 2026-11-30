@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv || goto erro
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto erro
start "Monitor NOC" .venv\Scripts\pythonw.exe main.py
exit /b 0
:erro
echo Falha na instalacao. Verifique se Python 3.10+ esta instalado e tente novamente.
pause
exit /b 1
