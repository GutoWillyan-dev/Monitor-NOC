"""Gera releases/MonitorNOC_<versão>_app.zip a partir de src/.

Uso (na raiz do repositório):
    python build_release.py

O Iniciar.bat extrai esse zip para _runtime/ e abre a interface.
Depois de alterar src/, rode este script e atualize a versão no Iniciar.bat.
"""
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src" / "connectivity_gui.py"

version = re.search(r'^APP_VERSION = "([^"]+)"', SRC.read_text(encoding="utf-8"), re.M).group(1)
target = ROOT / "releases" / f"MonitorNOC_{version}_app.zip"
target.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    info = zipfile.ZipInfo("connectivity_gui.py", date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(info, SRC.read_bytes())
print(f"Gerado: {target.relative_to(ROOT)}")