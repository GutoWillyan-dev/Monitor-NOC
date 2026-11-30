"""Local inventory and connectivity checks; no credentials or network data in Git."""
import csv
import ipaddress
import re
import socket
import sqlite3
import subprocess
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime

BASE = Path(__file__).resolve().parent / "data"
BASE.mkdir(exist_ok=True)
DB = BASE / "monitor.sqlite3"

def db():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE IF NOT EXISTS units (
      id TEXT PRIMARY KEY, name TEXT, ddns TEXT, lan TEXT, model TEXT
    );
    CREATE TABLE IF NOT EXISTS nvrs (
      id INTEGER PRIMARY KEY, unit TEXT, label TEXT, private_url TEXT, public_url TEXT,
      protocol TEXT DEFAULT 'HTTP', username TEXT DEFAULT '', credential_ref TEXT DEFAULT '',
      UNIQUE(unit,label)
    );
    CREATE TABLE IF NOT EXISTS cameras (
      nvr INTEGER, channel TEXT, name TEXT, ip TEXT, stream_url TEXT DEFAULT '',
      protocol TEXT DEFAULT 'RTSP', username TEXT DEFAULT '', credential_ref TEXT DEFAULT '',
      PRIMARY KEY(nvr,channel)
    );
    CREATE TABLE IF NOT EXISTS history (
      time TEXT, unit TEXT, result TEXT
    );
    """)
    # Migração automática para bases criadas em versões anteriores.
    migrations = {
        "nvrs": {
            "protocol": "TEXT DEFAULT 'HTTP'",
            "username": "TEXT DEFAULT ''",
            "credential_ref": "TEXT DEFAULT ''",
        },
        "cameras": {
            "stream_url": "TEXT DEFAULT ''",
            "protocol": "TEXT DEFAULT 'RTSP'",
            "username": "TEXT DEFAULT ''",
            "credential_ref": "TEXT DEFAULT ''",
        },
    }
    for table, columns in migrations.items():
        existing = {row[1] for row in c.execute(f"PRAGMA table_info({table})")}
        for column, definition in columns.items():
            if column not in existing:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    return c

def parse_import(path):
    if Path(path).suffix.lower() == ".md":
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                if not line.strip().startswith("|"):
                    continue
                cells = [v.strip().replace(r"\|","|").replace(r"\.",".")
                         for v in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
                if len(cells) != 5 or cells[0].startswith("--") or "SIGLA" in cells[0].upper():
                    continue
                yield dict(zip(("sigla","unidade","ddns","lan","modelo"),cells))
    else:
        with open(path, encoding="utf-8-sig", newline="") as f:
            yield from csv.DictReader(f)

def import_units(path):
    seen = set()
    with db() as c:
        for row in parse_import(path):
            vals = [(row.get(k) or "").strip() for k in ("sigla","unidade","ddns","lan","modelo")]
            vals = ["" if v == "-" else v for v in vals]
            code,name,ddns,lan,model = vals
            if not name:
                continue
            code = code or name
            c.execute("INSERT INTO units VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,ddns=excluded.ddns,lan=excluded.lan,model=excluded.model",
                      (code,name,ddns,lan,model))
            seen.add(code)
    seed_default_nvrs()
    return len(seen)

def dns(host):
    if not host:
        return "NAO CADASTRADO"
    try:
        return ", ".join(sorted({x[4][0] for x in socket.getaddrinfo(host,None)}))
    except OSError:
        return "SEM RESOLUCAO"

def endpoint(value):
    p = urlsplit(value if '://' in value else 'http://' + value)
    if p.scheme not in ("http","https") or not p.hostname or p.username or p.password or p.path not in ("","/") or p.query or p.fragment:
        raise ValueError("Informe IP:porta ou DDNS:porta, sem credenciais ou caminhos")
    if not 0 < (p.port or 1) <= 65535: raise ValueError('Porta invalida')
    return p.hostname, p.port or (443 if p.scheme=="https" else 9090)

def tcp(host,port):
    try:
        with socket.create_connection((host,port),timeout=2):
            return True
    except OSError:
        return False

def ping(ip):
    import platform
    ipaddress.ip_address(ip)
    win = platform.system()=="Windows"
    n = 0
    for _ in range(3):
        cmd = ["ping","-n","1","-w","1000",ip] if win else ["ping","-c","1","-W","1",ip]
        try:
            p = subprocess.run(cmd,capture_output=True,timeout=3,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0) if win else 0)
            if p.returncode == 0 and (not win or b"ttl=" in p.stdout.lower()):
                n += 1
        except (OSError,subprocess.TimeoutExpired):
            pass
    return n

def seed_default_nvrs():
    """Use operator-confirmed DDNS port; do not guess shared endpoints."""
    with db() as c:
        c.execute("""INSERT OR IGNORE INTO nvrs(unit,label,private_url,public_url)
            SELECT u.id,'NVR 01','','http://' || u.ddns || ':9090'
            FROM units u
            WHERE u.ddns IS NOT NULL AND u.ddns <> ''
              AND (SELECT count(*) FROM units v WHERE lower(v.ddns)=lower(u.ddns))=1
              AND NOT EXISTS (SELECT 1 FROM nvrs n WHERE n.unit=u.id)
        """)
        return c.execute("SELECT changes()").fetchone()[0]

def check_unit(unit):
    lines=[f"===== {unit['id']} - {unit['name']} =====",
           f"DDNS | {dns(unit['ddns'])}",f"LAN | {unit['lan'] or 'NAO CADASTRADA'}"]
    with db() as c:
        nvrs=c.execute("SELECT * FROM nvrs WHERE unit=? ORDER BY id",(unit["id"],)).fetchall()
        if not nvrs:
            lines.append("PENDENTE: DDNS ausente ou compartilhado; confirmar endereco e porta do NVR")
        for n in nvrs:
            results={}
            for label,key in [("VPN","private_url"),("DDNS","public_url")]:
                if not n[key]:
                    lines.append(f"{n['label']} | {label} | NAO CADASTRADO")
                    continue
                host,port=endpoint(n[key])
                results[label]=tcp(host,port)
                lines.append(f"{n['label']} | {label} | {host}:{port} | "+("TCP ACESSIVEL" if results[label] else "TCP SEM CONEXAO"))
            if results.get("VPN") is False and results.get("DDNS") is True:
                lines.append("INDICIO: acesso privado indisponivel; verificar VPN, rota ou firewall.")
            elif results.get("VPN") is True and results.get("DDNS") is False:
                lines.append("INDICIO: verificar DNS, NAT ou acesso externo.")
            elif results and not any(results.values()):
                lines.append("INDICIO: sem acesso TCP; causa indeterminada.")
            cams=c.execute("SELECT * FROM cameras WHERE nvr=? ORDER BY channel",(n["id"],)).fetchall()
            counts=[0,0,0]
            for cam in cams:
                try:
                    ip=ipaddress.ip_address(cam["ip"])
                    if not unit["lan"] or ip not in ipaddress.ip_network(unit["lan"],strict=False):
                        lines.append(f"{cam['name']} | {ip} | FORA DA LAN / NAO TESTADO")
                        continue
                    count=ping(str(ip))
                except ValueError:
                    lines.append(f"{cam['name']} | IP INVALIDO / NAO TESTADO")
                    continue
                status="ONLINE" if count==3 else ("SEM RESPOSTA" if count==0 else "INSTAVEL")
                counts[0 if count==3 else (2 if count==0 else 1)]+=1
                lines.append(f"{cam['name']} | {ip} | {status} | {count}/3")
            lines.append(f"Inventario: {len(cams)} | Online: {counts[0]} | Instavel: {counts[1]} | Sem resposta: {counts[2]} | Nao testadas: {len(cams)-sum(counts)}")
        result="\n".join(lines)
        c.execute("INSERT INTO history VALUES (?,?,?)",(datetime.now().isoformat(timespec="seconds"),unit["id"],result))
    return result


def save_ping_inventory(unit, items):
    """Explicitly confirmed equipment only, independent of NVR API."""
    import ipaddress
    network=ipaddress.ip_network(unit["lan"],strict=False)
    checked=[]
    for name,ip in items:
        address=ipaddress.ip_address(ip)
        if address not in network or address in (network.network_address,network.broadcast_address):
            raise ValueError("IP fora da faixa LAN utilizavel: "+ip)
        checked.append((unit["id"],name,str(address)))
    if len({v[1] for v in checked})!=len(checked) or len({v[2] for v in checked})!=len(checked):
        raise ValueError("Nome ou IP duplicado")
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS ping_inventory(unit TEXT,name TEXT,ip TEXT,PRIMARY KEY(unit,name))")
        c.execute("DELETE FROM ping_inventory WHERE unit=?",(unit["id"],))
        c.executemany("INSERT INTO ping_inventory VALUES(?,?,?)",checked)

def get_ping_inventory(unit):
    with db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS ping_inventory(unit TEXT,name TEXT,ip TEXT,PRIMARY KEY(unit,name))")
        return c.execute("SELECT name,ip FROM ping_inventory WHERE unit=? ORDER BY rowid",(unit["id"],)).fetchall()

def ping_report(unit):
    from concurrent.futures import ThreadPoolExecutor
    rows=get_ping_inventory(unit)
    if not rows:
        return ["PENDENTE: cadastrar IPs confirmados para teste LAN"],None
    lines=["===== CONECTIVIDADE LAN / ICMP ====="]
    counts=[0,0,0]
    with ThreadPoolExecutor(max_workers=8) as pool:
        values=list(pool.map(ping,[r["ip"] for r in rows]))
    for row,n in zip(rows,values):
        status="ONLINE" if n==3 else "SEM RESPOSTA" if n==0 else "INSTAVEL"
        counts[0 if n==3 else 2 if n==0 else 1]+=1
        lines.append(f"{row['name']} | {row['ip']} | {status} | {n}/3")
    lines += [f"Total: {len(rows)} | Online: {counts[0]} | Instaveis: {counts[1]} | Sem resposta: {counts[2]}",
              "ICMP sem resposta nao confirma equipamento desligado."]
    return lines,any(values)


# ---------------------------------------------------------------------------
# Importação de planilhas de inventário (NVR + câmeras)
# ---------------------------------------------------------------------------
import unicodedata
from urllib.parse import urlsplit

def _norm_header(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", value.strip().lower())

_EQUIPMENT_ALIASES = {
    "name": {"nome", "name", "equipamento", "descricao", "dispositivo"},
    "communication": {"url de comunicacao", "url comunicacao", "comunicacao", "ip", "endereco ip", "endereco"},
    "stream": {"url de transmissao", "url transmissao", "transmissao", "rtsp", "url rtsp", "stream"},
    "username": {"usuario", "user", "username", "login"},
    "password": {"senha", "password", "pass"},
    "protocol": {"protocolo", "protocol"},
    "model": {"modelo", "model"},
    "unit": {"unidade", "nome da unidade", "site"},
    "sigla": {"sigla", "codigo", "codigo da unidade"},
    "ddns": {"ddns", "url ddns", "endereco ddns", "acesso ddns"},
}

def _clean_cell(value):
    if value is None:
        return ""
    return str(value).strip()

def _canonical_row(row):
    source = {_norm_header(k): _clean_cell(v) for k, v in row.items() if k is not None}
    result = {}
    for field, aliases in _EQUIPMENT_ALIASES.items():
        result[field] = next((source[a] for a in aliases if source.get(a)), "")
    return result

def _read_equipment_rows(path):
    suffix = Path(path).suffix.lower()
    raw_rows = []
    if suffix == ".xlsx":
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise RuntimeError("Instale as dependências com Iniciar.bat para importar arquivos Excel.") from exc
        workbook = load_workbook(path, read_only=True, data_only=True)
        for sheet in workbook.worksheets:
            values = list(sheet.iter_rows(values_only=True))
            header_index = None
            headers = []
            for index, row in enumerate(values[:30]):
                normalized = {_norm_header(v) for v in row if v is not None}
                if normalized.intersection(_EQUIPMENT_ALIASES["name"]) and (
                    normalized.intersection(_EQUIPMENT_ALIASES["communication"]) or
                    normalized.intersection(_EQUIPMENT_ALIASES["stream"])
                ):
                    header_index = index
                    headers = [_clean_cell(v) for v in row]
                    break
            if header_index is None:
                continue
            for row in values[header_index + 1:]:
                if not any(v is not None and str(v).strip() for v in row):
                    continue
                raw_rows.append(dict(zip(headers, row)))
        workbook.close()
    elif suffix == ".csv":
        with open(path, encoding="utf-8-sig", newline="") as handle:
            raw_rows.extend(list(csv.DictReader(handle)))
    elif suffix == ".md":
        with open(path, encoding="utf-8-sig") as handle:
            header = None
            for line in handle:
                if not line.strip().startswith("|"):
                    continue
                cells = [v.strip().replace(r"\|", "|") for v in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
                if header is None:
                    header = cells
                    continue
                if all(re.fullmatch(r":?-{2,}:?", cell.replace(" ", "")) for cell in cells):
                    continue
                if len(cells) == len(header):
                    raw_rows.append(dict(zip(header, cells)))
    else:
        raise ValueError("Formato não suportado. Utilize Excel (.xlsx), CSV ou Markdown (.md).")
    return [_canonical_row(row) for row in raw_rows]

def _endpoint_parts(value, default_port=9090, default_scheme="http"):
    value = (value or "").strip()
    if not value:
        return "", "", 0
    candidate = value if "://" in value else default_scheme + "://" + value
    parsed = urlsplit(candidate)
    host = parsed.hostname or ""
    try:
        port = parsed.port or default_port
    except ValueError as exc:
        raise ValueError("Porta inválida no endereço: " + value) from exc
    if not host or not (1 <= port <= 65535):
        raise ValueError("Endereço inválido: " + value)
    scheme = parsed.scheme.lower() if parsed.scheme else default_scheme
    return scheme, host, port

def _format_endpoint(value, protocol="HTTP", default_port=9090):
    scheme, host, port = _endpoint_parts(value, default_port, "https" if protocol.upper() == "HTTPS" else "http")
    if not host:
        return ""
    if ":" in host and not host.startswith("["):
        host = "[" + host + "]"
    return f"{scheme}://{host}:{port}"

def _is_private_host(host):
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False

def _unit_slug(value):
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").upper()
    return (value or "UNIDADE")[:80]

def save_secret(reference, password):
    if not reference or not password:
        return
    try:
        import keyring
        keyring.set_password("MonitorNOC", reference, password)
    except Exception as exc:
        raise RuntimeError(
            "Não foi possível salvar a senha no Gerenciador de Credenciais do Windows. "
            "Verifique a instalação do keyring e tente novamente."
        ) from exc

def get_secret(reference):
    if not reference:
        return None
    try:
        import keyring
        return keyring.get_password("MonitorNOC", reference)
    except Exception:
        return None

def get_nvr_credentials(nvr):
    return (nvr["username"] or "", get_secret(nvr["credential_ref"]))

def import_equipment_file(path):
    """Importa uma planilha por unidade e persiste NVRs/câmeras no SQLite local."""
    rows = _read_equipment_rows(path)
    equipment_rows = [r for r in rows if r.get("name")]
    if not equipment_rows:
        # Compatibilidade com o importador antigo de inventário de unidades.
        count = import_units(path)
        return {"units": count, "nvrs": 0, "cameras": 0, "legacy": True}

    groups = {}
    for row in equipment_rows:
        name = row["name"]
        camera_match = re.search(r"\bCAM\s*0*(\d+)\b", name, re.I)
        nvr_match = re.search(r"\bNVR\s*0*(\d*)\b", name, re.I)
        if not camera_match and not nvr_match:
            continue
        kind = "camera" if camera_match else "nvr"
        number = (camera_match or nvr_match).group(1)
        suffix = r"\s*[-–]\s*(?:CAM\s*0*\d+|NVR\s*0*\d*)\s*$"
        inferred_unit = re.sub(suffix, "", name, flags=re.I).strip(" -–")
        unit_name = row.get("unit") or inferred_unit or Path(path).stem
        unit_code = row.get("sigla") or _unit_slug(unit_name)
        group = groups.setdefault(unit_code, {"name": unit_name, "rows": []})
        group["rows"].append((kind, number, row))

    if not groups:
        raise ValueError(
            "Não encontrei linhas identificadas como CAM01, CAM02... ou NVR. "
            "Confira se a planilha possui as colunas Nome e URL de comunicação."
        )

    total_nvrs = 0
    total_cameras = 0
    with db() as conn:
        for unit_code, group in groups.items():
            unit_name = group["name"]
            nvr_rows = [item for item in group["rows"] if item[0] == "nvr"]
            camera_rows = [item for item in group["rows"] if item[0] == "camera"]
            first_nvr = nvr_rows[0][2] if nvr_rows else {}
            unit_model = next((item[2].get("model") for item in nvr_rows if item[2].get("model")), "")
            if not unit_model:
                unit_model = next((item[2].get("model") for item in group["rows"] if item[2].get("model")), "")
            ddns_host = ""
            for _, _, row in nvr_rows:
                if row.get("ddns"):
                    _, ddns_host, _ = _endpoint_parts(row["ddns"], 9090, "http")
                    break
                if row.get("communication"):
                    _, host, _ = _endpoint_parts(row["communication"], 9090, "http")
                    if not _is_private_host(host):
                        ddns_host = host
                        break
            conn.execute(
                """INSERT INTO units(id,name,ddns,lan,model) VALUES(?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                   ddns=CASE WHEN excluded.ddns<>'' THEN excluded.ddns ELSE units.ddns END,
                   model=CASE WHEN excluded.model<>'' THEN excluded.model ELSE units.model END""",
                (unit_code, unit_name, ddns_host, "", unit_model)
            )

            nvr_ids = []
            for kind, number, row in nvr_rows:
                label = ("NVR " + (number.zfill(2) if number else "01")).strip()
                protocol = (row.get("protocol") or "HTTP").upper()
                if protocol not in ("HTTP", "HTTPS"):
                    protocol = "HTTP"
                communication = row.get("communication")
                ddns = row.get("ddns")
                private_url = ""
                public_url = ""
                if communication:
                    endpoint = _format_endpoint(communication, protocol, 9090)
                    _, host, _ = _endpoint_parts(communication, 9090, protocol.lower())
                    if _is_private_host(host):
                        private_url = endpoint
                    else:
                        public_url = endpoint
                if ddns:
                    public_url = _format_endpoint(ddns, protocol, 9090)
                username = row.get("username") or ""
                credential_ref = f"nvr:{unit_code}:{label}"
                old = conn.execute(
                    "SELECT credential_ref,username FROM nvrs WHERE unit=? AND label=?",
                    (unit_code, label)
                ).fetchone()
                if old and not row.get("password"):
                    credential_ref = old["credential_ref"] or credential_ref
                    username = username or old["username"]
                conn.execute(
                    """INSERT INTO nvrs(unit,label,private_url,public_url,protocol,username,credential_ref)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(unit,label) DO UPDATE SET
                       private_url=CASE WHEN excluded.private_url<>'' THEN excluded.private_url ELSE nvrs.private_url END,
                       public_url=CASE WHEN excluded.public_url<>'' THEN excluded.public_url ELSE nvrs.public_url END,
                       protocol=excluded.protocol,
                       username=CASE WHEN excluded.username<>'' THEN excluded.username ELSE nvrs.username END,
                       credential_ref=excluded.credential_ref""",
                    (unit_code, label, private_url, public_url, protocol, username, credential_ref)
                )
                nvr_id = conn.execute(
                    "SELECT id FROM nvrs WHERE unit=? AND label=?", (unit_code, label)
                ).fetchone()["id"]
                nvr_ids.append(nvr_id)
                total_nvrs += 1
                if row.get("password"):
                    save_secret(credential_ref, row["password"])

            if not nvr_ids:
                label = "NVR 01"
                credential_ref = f"nvr:{unit_code}:{label}"
                conn.execute(
                    "INSERT OR IGNORE INTO nvrs(unit,label,private_url,public_url,protocol,username,credential_ref) VALUES(?,?, '', '', 'HTTP', '', ?)",
                    (unit_code, label, credential_ref)
                )
                nvr_ids.append(conn.execute(
                    "SELECT id FROM nvrs WHERE unit=? AND label=?", (unit_code, label)
                ).fetchone()["id"])
            target_nvr = nvr_ids[0]

            for kind, number, row in camera_rows:
                channel = "CAM" + number.zfill(2)
                communication = row.get("communication")
                stream = row.get("stream")
                ip = ""
                if communication:
                    _, ip, _ = _endpoint_parts(communication, 554, "http")
                elif stream:
                    _, ip, _ = _endpoint_parts(stream, 554, "rtsp")
                if stream and "://" not in stream:
                    stream = "rtsp://" + stream
                protocol = (row.get("protocol") or "RTSP").upper()
                username = row.get("username") or ""
                credential_ref = f"camera:{unit_code}:{channel}"
                old = conn.execute(
                    "SELECT credential_ref,username FROM cameras WHERE nvr=? AND channel=?",
                    (target_nvr, channel)
                ).fetchone()
                if old and not row.get("password"):
                    credential_ref = old["credential_ref"] or credential_ref
                    username = username or old["username"]
                conn.execute(
                    """INSERT INTO cameras(nvr,channel,name,ip,stream_url,protocol,username,credential_ref)
                       VALUES(?,?,?,?,?,?,?,?)
                       ON CONFLICT(nvr,channel) DO UPDATE SET
                       name=excluded.name,ip=excluded.ip,stream_url=excluded.stream_url,
                       protocol=excluded.protocol,
                       username=CASE WHEN excluded.username<>'' THEN excluded.username ELSE cameras.username END,
                       credential_ref=excluded.credential_ref""",
                    (target_nvr, channel, row["name"], ip, stream, protocol, username, credential_ref)
                )
                if row.get("password"):
                    save_secret(credential_ref, row["password"])
                total_cameras += 1

    return {
        "units": len(groups),
        "nvrs": total_nvrs,
        "cameras": total_cameras,
        "legacy": False,
    }
