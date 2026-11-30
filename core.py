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
      UNIQUE(unit,label)
    );
    CREATE TABLE IF NOT EXISTS cameras (
      nvr INTEGER, channel TEXT, name TEXT, ip TEXT, PRIMARY KEY(nvr,channel)
    );
    CREATE TABLE IF NOT EXISTS history (
      time TEXT, unit TEXT, result TEXT
    );
    """)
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
