"""Gera releases/MonitorNOC_<versão>_app.zip a partir de src/.

Uso (na raiz do repositório):
    python build_release.py

Antes de criar o ZIP, valida a sintaxe do código para impedir que uma versão
quebrada seja empacotada e distribuída pelo Iniciar.bat.
"""
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src" / "connectivity_gui.py"
source = SRC.read_text(encoding="utf-8")

try:
    compile(source, str(SRC), "exec")
except SyntaxError as exc:
    print(f"ERRO: sintaxe inválida em {SRC.name}, linha {exc.lineno}: {exc.msg}")
    if exc.text:
        print(exc.text.rstrip())
    raise SystemExit(1)

match = re.search(r'^APP_VERSION = "([^"]+)"', source, re.M)
if not match:
    raise SystemExit("ERRO: APP_VERSION não foi encontrado em src/connectivity_gui.py")

version = match.group(1)
target = ROOT / "releases" / f"MonitorNOC_{version}_app.zip"
target.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    info = zipfile.ZipInfo("connectivity_gui.py", date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, source.encode("utf-8"))
print(f"Gerado e validado: {target.relative_to(ROOT)}")