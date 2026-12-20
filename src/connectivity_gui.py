import csv
import hashlib
import http.client
import ssl
import urllib.error
import urllib.request
import ipaddress
from contextlib import contextmanager
import json
import os
import queue
import re
import shutil
import socket
import sys
import sqlite3
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

APP_VERSION = "0.9.4"
APP_NAME = f"Monitor NOC {APP_VERSION} | Ping + TCP + Verificação de NVR"

# Tempos de espera maiores para links via VPN (4G/satélite podem passar de 1 s).
PING_TIMEOUT_MS = 2000
TCP_TIMEOUT_MS = 5000

# A porta 9090 é prioritária: neste ambiente ela também publica a interface web
# do NVR. As portas nativas 80/443 e os serviços RTSP/SDK são complementares.
COMMON_NVR_PORTS = (
    (9090, "HTTP/monitoramento (prioritária)"),
    (80, "HTTP nativa"),
    (443, "HTTPS nativa"),
    (554, "RTSP"),
    (8000, "Hikvision SDK"),
    (8080, "HTTP alternativo"),
    (34567, "XMEye/Xiongmai"),
    (37777, "Intelbras/Dahua"),
)
DIAG_TCP_TIMEOUT_S = 5.0

# Porta do NVR cadastrada no cliente de monitoramento (não é a porta do servidor central).
VMS_PORT = 9090
HTTP_PROBE_TIMEOUT_S = 5.0
RTSP_PORT = 554
# Endereço reservado para documentação (RFC 5737, TEST-NET-3): nunca existe na rede.
# Se uma conexão TCP com ele "abrir", algo no caminho (proxy/firewall) está
# atendendo no lugar do destino e o teste de porta aberta não é confiável.
INTERCEPTION_TEST_HOST = "203.0.113.1"
MAX_TEST_WORKERS = 4

# No executável PyInstaller, o banco precisa ficar fora da pasta temporária
# de extração (_MEIPASS), para preservar unidades e histórico entre execuções.
if getattr(sys, "frozen", False):
    APP_DATA_ROOT = Path(
        os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    )
    DATA_DIR = APP_DATA_ROOT / "MonitorNOC" / "data"
else:
    DATA_DIR = Path(__file__).resolve().parent / "data"

DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "monitor_noc.sqlite3"


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS connectivity_units (
        sigla TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        ip TEXT NOT NULL DEFAULT '',
        port INTEGER NOT NULL DEFAULT 9090,
        script TEXT NOT NULL,
        custom_script INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS connectivity_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tested_at TEXT NOT NULL,
        sigla TEXT NOT NULL,
        name TEXT NOT NULL,
        ip TEXT NOT NULL,
        ping TEXT NOT NULL,
        replies TEXT NOT NULL,
        port_status TEXT NOT NULL,
        raw_output TEXT NOT NULL DEFAULT '',
        route_source TEXT NOT NULL DEFAULT '',
        situation TEXT NOT NULL DEFAULT ''
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS nvr_checks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tested_at TEXT NOT NULL,
        sigla TEXT NOT NULL,
        ip TEXT NOT NULL,
        verdict TEXT NOT NULL,
        video TEXT NOT NULL DEFAULT '',
        login TEXT NOT NULL DEFAULT '',
        details TEXT NOT NULL DEFAULT ''
    )""")
    # Migração automática das bases criadas nas versões anteriores.
    history_columns = {row[1] for row in conn.execute("PRAGMA table_info(connectivity_history)")}
    if "route_source" not in history_columns:
        conn.execute("ALTER TABLE connectivity_history ADD COLUMN route_source TEXT NOT NULL DEFAULT ''")
    if "situation" not in history_columns:
        conn.execute("ALTER TABLE connectivity_history ADD COLUMN situation TEXT NOT NULL DEFAULT ''")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def default_script(sigla, name, ip, port=9090):
    sigla_q, name_q, ip_q = map(ps_quote, (sigla, name, ip or "-"))
    return f'''# TESTE INDIVIDUAL DE CONECTIVIDADE - MONITOR NOC
# Edite os dados desta unidade se necessário.
# Mantenha a saída JSON final com as chaves Sigla, Unidade, IP_NVR, Ping,
# Respostas e Porta_9090 para que o Monitor NOC consiga interpretar o resultado.

$ErrorActionPreference = 'Stop'
$sigla = {sigla_q}
$nome = {name_q}
$ip = {ip_q}
$porta = {int(port)}
$timeoutPingMs = {PING_TIMEOUT_MS}
$timeoutPortaMs = {TCP_TIMEOUT_MS}

function Testar-PortaTCP {{
    param([string]$IP, [int]$Porta, [int]$TimeoutMs = {TCP_TIMEOUT_MS})
    $tcp = New-Object System.Net.Sockets.TcpClient
    try {{
        $async = $tcp.BeginConnect($IP, $Porta, $null, $null)
        if ($async.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) {{
            $tcp.EndConnect($async)
            return 'ACESSIVEL'
        }}
        return 'INACESSIVEL (TIMEOUT)'
    }} catch {{
        $erro = $_.Exception
        while ($erro.InnerException) {{ $erro = $erro.InnerException }}
        if ($erro -is [System.Net.Sockets.SocketException] -and
            $erro.SocketErrorCode -eq [System.Net.Sockets.SocketError]::ConnectionRefused) {{
            return 'RECUSADA'
        }}
        return 'INACESSIVEL'
    }} finally {{
        $tcp.Close()
    }}
}}

if ([string]::IsNullOrWhiteSpace($ip) -or $ip -eq '-') {{
    $statusPing = 'SEM IP'
    $respostas = 0
    $statusPorta = 'NAO TESTADA - SEM IP'
}} else {{
    $respostas = 0
    $linhasPing = ping.exe -n 3 -w $timeoutPingMs $ip 2>&1
    foreach ($linha in $linhasPing) {{
        if ($linha -match 'TTL=') {{ $respostas++ }}
    }}
    if ($respostas -eq 3) {{
        $statusPing = 'ONLINE'
    }} elseif ($respostas -gt 0) {{
        $statusPing = 'INSTAVEL'
    }} else {{
        $statusPing = 'SEM RESPOSTA'
    }}
    # A porta TCP é testada mesmo quando o ping não responde.
    $statusPorta = Testar-PortaTCP -IP $ip -Porta $porta -TimeoutMs $timeoutPortaMs
}}

[PSCustomObject]@{{
    Sigla = $sigla
    Unidade = $nome
    IP_NVR = $ip
    Ping = $statusPing
    Respostas = if ($statusPing -eq 'SEM IP') {{ '-' }} else {{ "$respostas/3" }}
    Porta_9090 = $statusPorta
}} | ConvertTo-Json -Compress
'''


# Valor PowerShell entre aspas simples ('a''b') ou duplas ("a`"b" / "a""b").
_PS_STRING = r"""'((?:''|[^'])*)'|"((?:`.|""|[^"`])*)\""""
_UNIT_ENTRY = re.compile(r"@\(\s*(?:%s)\s*,\s*(?:%s)\s*,\s*(?:%s)\s*\)" % ((_PS_STRING,) * 3))


def _ps_unquote(single, double):
    if single is not None:
        return single.replace("''", "'")
    if double is not None:
        return re.sub(r"`(.)", r"\1", double).replace('""', '"')
    return ""


def _generated_sigla(name, used):
    """Cria uma chave estável para unidades que vieram sem sigla no PS1."""
    normalized = unicodedata.normalize("NFKD", name)
    ascii_name = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    slug = re.sub(r"[^A-Za-z0-9]+", "-", ascii_name).strip("-").upper() or "UNIDADE"
    base = "SEM-SIGLA-" + slug[:48].rstrip("-")
    candidate = base
    suffix = 2
    while candidate in used:
        tail = f"-{suffix:02d}"
        candidate = base[:64-len(tail)].rstrip("-") + tail
        suffix += 1
    return candidate


def parse_ps1_units(path, return_skipped=False):
    """Lê somente o bloco $unidades = @(...); o restante do PS1 nunca é executado.

    Aceita aspas simples ou duplas. Siglas vazias ou '-' recebem identificadores
    estáveis derivados do nome, evitando que uma unidade substitua outra no SQLite.
    """
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    match = re.search(r"\$unidades\s*=\s*@\((.*?)\n\s*\)\s*(?:\r?\n|$)", text, flags=re.S | re.I)
    if not match:
        raise ValueError("Não encontrei o bloco $unidades = @(...) no arquivo selecionado.")
    block = match.group(1)
    rows, skipped, used = [], [], set()
    for m in _UNIT_ENTRY.finditer(block):
        g = m.groups()
        sigla, name, ip = (_ps_unquote(g[i], g[i + 1]).strip() for i in (0, 2, 4))
        if not name:
            skipped.append(m.group(0).strip())
            continue
        if not sigla or sigla == "-":
            sigla = _generated_sigla(name, used)
        sigla = sigla.upper()
        if sigla in used:
            skipped.append(f"SIGLA DUPLICADA ({sigla}): {m.group(0).strip()}")
            continue
        used.add(sigla)
        ip = "" if ip in ("", "-") else ip
        rows.append((sigla, name, ip))
    # Linhas com @( que não casaram com o formato esperado (ex.: só 2 campos).
    matched_spans = [m.span() for m in _UNIT_ENTRY.finditer(block)]
    for line_match in re.finditer(r"^[ \t]*@\(.*$", block, flags=re.M):
        pos = line_match.start() + len(line_match.group(0)) - len(line_match.group(0).lstrip())
        if not any(a <= pos < b for a, b in matched_spans):
            skipped.append(line_match.group(0).strip())
    if not rows:
        raise ValueError("Nenhuma unidade válida foi encontrada no bloco $unidades.")
    return (rows, skipped) if return_skipped else rows


def powershell_executable():
    return shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh.exe") or shutil.which("pwsh")


def run_powershell_script(script):
    exe = powershell_executable()
    if not exe:
        raise RuntimeError("PowerShell não encontrado. No Windows, verifique se o Windows PowerShell está disponível.")
    fd, path = tempfile.mkstemp(prefix="monitor_noc_", suffix=".ps1", text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write("[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false\n")
            f.write(script)
        proc = subprocess.run(
            [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", path],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        # Parse the last JSON-looking line so incidental Write-Host output can precede it.
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if isinstance(data, dict):
                        return data, stdout, proc.returncode, stderr
                except json.JSONDecodeError:
                    pass
        detail = stderr or stdout or f"Código de saída: {proc.returncode}"
        hint = ""
        low = detail.lower()
        if any(k in low for k in ("executionpolicy", "execution policy", "política de execução", "is not digitally signed",
                                  "não está assinado", "blocked", "bloquead", "applocker", "constrainedlanguage")):
            hint = ("\nDICA: o Windows/antivírus está bloqueando a execução de scripts PowerShell temporários. "
                    "Peça liberação da pasta %TEMP% para scripts ou execute o Monitor NOC com um usuário autorizado.")
        raise RuntimeError("O script não retornou o JSON esperado. Preserve a saída final ConvertTo-Json.\n" + detail + hint)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def classify_connectivity(ping, tcp_status, route_source=""):
    """Classifica o NVR sem confundir ausência de ping com equipamento offline."""
    ping_value = str(ping or "").strip().upper()
    tcp_value = str(tcp_status or "").strip().upper()
    route_value = str(route_source or "").strip().upper()
    if ping_value == "SEM IP":
        return "SEM IP"
    if ping_value == "ERRO":
        return "ERRO NO TESTE"
    if tcp_value in {"ACESSIVEL", "ACESSÍVEL", "ABERTA"}:
        return "ONLINE — TCP ACESSÍVEL"
    if tcp_value == "RECUSADA" or "RECUSADA" in tcp_value:
        return "HOST ALCANÇÁVEL — PORTA RECUSADA"
    if route_value.startswith("SEM ROTA"):
        return "SEM ROTA — VERIFICAR VPN/ROTEAMENTO"
    if ping_value in {"ONLINE", "INSTAVEL", "INSTÁVEL"}:
        return "HOST RESPONDE — TCP NÃO ACESSÍVEL"
    return "SEM RESPOSTA — VERIFICAR ROTA/VPN/FIREWALL"


def route_source_ip(host):
    """Retorna o IP de origem escolhido pelo Windows para alcançar o destino.

    O connect UDP apenas consulta a rota local; não envia dados ao NVR.
    """
    if not host or str(host).strip() in {"", "-"}:
        return "SEM IP"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((str(host).strip(), 9))
        return sock.getsockname()[0]
    except socket.gaierror:
        return "FALHA DNS"
    except (OSError, ValueError, TypeError) as exc:
        return f"SEM ROTA ({getattr(exc, 'winerror', None) or getattr(exc, 'errno', None) or 'ERRO'})"
    finally:
        sock.close()


def tcp_port_open(host, port, timeout=DIAG_TCP_TIMEOUT_S):
    """Retorna 'ABERTA', 'RECUSADA' (equipamento respondeu, porta fechada) ou 'SEM RESPOSTA'."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return "ABERTA"
    except ConnectionRefusedError:
        return "RECUSADA"
    except (socket.timeout, TimeoutError):
        return "SEM RESPOSTA"
    except socket.gaierror:
        return "SEM RESOLUCAO DNS"
    except OSError:
        return "SEM ROTA/ERRO"


def diagnose_ports(host, ports=COMMON_NVR_PORTS):
    """Testa em paralelo as portas comuns de NVR. Não depende de PowerShell."""
    with ThreadPoolExecutor(max_workers=len(ports)) as pool:
        results = list(pool.map(lambda item: (item[0], item[1], tcp_port_open(host, item[0])), ports))
    return results


# ---------------------------------------------------------------------------
# Verificação de NVR: confirma QUEM responde, e não apenas se a porta abre.
# Nenhuma credencial é usada, a menos que o operador informe na hora (opcional).
# ---------------------------------------------------------------------------

_TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.I | re.S)
_REALM_RE = re.compile(r'realm="([^"]*)"', re.I)

PROXY_MARKERS = ("squid", "fortigate", "fortiguard", "fortinet", "sophos", "pfsense", "zscaler", "bluecoat",
                 "proxy", "web filter", "webfilter", "blocked", "bloquead", "access denied", "acesso negado",
                 "captive", "untangle", "checkpoint", "palo alto", "watchguard", "barracuda")
ROUTER_MARKERS = ("mikrotik", "routeros", "tp-link", "tplink", "ubiquiti", "edgeos", "openwrt", "huawei", "zte",
                  "intelbras wi", "draytek", "cisco")
DAHUA_MARKERS = ("dahua", "dhi-", "intelbras", "dh_web", "webs dh", "/rpc2", "rpc2_login")
HIKVISION_MARKERS = ("hikvision", "app-webs", "dnvrs-webs", "hikvision-webs", "/doc/page/login.asp")


def http_probe(host, port, path="/", tls=None, timeout=HTTP_PROBE_TIMEOUT_S):
    """Faz um GET sem credenciais e devolve o que o servidor contou sobre si."""
    tls = (port == 443) if tls is None else tls
    info = {"port": port, "path": path, "status": None, "server": "", "realm": "", "auth": "",
            "location": "", "title": "", "body": "", "headers": "", "error": ""}
    stage = "conectar/enviar"
    try:
        if tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE  # NVRs usam certificado próprio; só identificamos o equipamento.
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", path, headers={"User-Agent": "MonitorNOC", "Accept": "*/*", "Connection": "close"})
        stage = "aguardar cabeçalhos"
        resp = conn.getresponse()

        # Capture os cabeçalhos ANTES de ler o corpo. Alguns firmwares Dahua
        # enviam o challenge Digest e mantêm a conexão aberta ou entregam o HTML
        # lentamente. HTTPResponse.read(n) pode aguardar n bytes/EOF e expirar.
        info["status"] = resp.status
        info["server"] = resp.getheader("Server", "") or ""
        auth = resp.getheader("WWW-Authenticate", "") or ""
        info["auth"] = auth.split(" ", 1)[0] if auth else ""
        m = _REALM_RE.search(auth)
        info["realm"] = m.group(1) if m else ""
        info["location"] = resp.getheader("Location", "") or ""
        info["headers"] = "\n".join(f"{k}: {v}" for k, v in resp.getheaders())

        # Em 401, o challenge Digest nos cabeçalhos já basta para identificar
        # o NVR. Para as demais respostas, read1() não espera preencher 8192 B.
        body = b""
        if resp.status != 401:
            stage = "ler corpo"
            try:
                reader = getattr(resp, "read1", None)
                body = reader(8192) if reader else resp.read(8192)
            except (socket.timeout, TimeoutError):
                info["error"] = "CABEÇALHOS HTTP RECEBIDOS; CORPO PARCIAL/TIMEOUT"
        t = _TITLE_RE.search(body)
        info["title"] = re.sub(r"\s+", " ", t.group(1).decode("utf-8", "replace")).strip()[:80] if t else ""
        info["body"] = body.decode("utf-8", "replace")
        conn.close()
    except (socket.timeout, TimeoutError):
        info["error"] = {
            "conectar/enviar": "TIMEOUT AO CONECTAR/ENVIAR REQUISIÇÃO HTTP",
            "aguardar cabeçalhos": "TCP/ENVIO INICIADO, MAS SEM CABEÇALHOS HTTP",
            "ler corpo": "CABEÇALHOS HTTP RECEBIDOS; CORPO PARCIAL/TIMEOUT",
        }.get(stage, "TIMEOUT HTTP")
    except ConnectionRefusedError:
        info["error"] = "RECUSADA"
    except ConnectionResetError:
        info["error"] = "CONEXÃO RESETADA"
    except ssl.SSLError as exc:
        info["error"] = f"FALHA TLS ({exc.reason or exc})"
    except http.client.HTTPException as exc:
        info["error"] = f"RESPOSTA NÃO-HTTP ({type(exc).__name__})"
    except OSError as exc:
        info["error"] = f"ERRO DE REDE ({getattr(exc, 'winerror', None) or exc.errno or type(exc).__name__})"
    return info


def identify_http(probes):
    """Classifica um conjunto de respostas HTTP da mesma porta.

    Retorna (tipo, detalhe). Tipos: NVR_DAHUA, NVR_HIKVISION, PROXY, ROTEADOR,
    HTTP_DESCONHECIDO, SEM_HTTP.
    """
    answered = [p for p in probes if p["status"] is not None]
    if not answered:
        errors = sorted({p["error"] for p in probes if p["error"]})
        return "SEM_HTTP", ", ".join(errors) or "sem resposta"
    text = " ".join(f"{p['server']} {p['realm']} {p['location']} {p['title']} {p['headers']} {p['body'][:4000]}"
                    for p in answered).lower()
    realms = [p["realm"] for p in answered if p["realm"]]
    servers = sorted({p["server"] for p in answered if p["server"]})
    detail_bits = []
    if servers:
        detail_bits.append("servidor: " + ", ".join(servers))
    if realms:
        detail_bits.append("realm: " + realms[0])
    titles = [p["title"] for p in answered if p["title"]]
    if titles:
        detail_bits.append("título: " + titles[0])
    detail = " | ".join(detail_bits) or f"HTTP {answered[0]['status']}"
    if any(p["status"] == 407 for p in answered) or "x-squid" in text or ("via:" in text and "proxy" in text):
        return "PROXY", detail
    # Dahua/Intelbras respondem a /cgi-bin/ sem login com Digest realm="Login to <serial>".
    if any(r.lower().startswith("login to") for r in realms) or any(m in text for m in DAHUA_MARKERS):
        return "NVR_DAHUA", detail
    if any(m in text for m in HIKVISION_MARKERS) or any(r.upper().startswith(("DS-", "IP CAMERA")) for r in realms):
        return "NVR_HIKVISION", detail
    if any(m in text for m in PROXY_MARKERS):
        return "PROXY", detail
    if any(m in text for m in ROUTER_MARKERS):
        return "ROTEADOR", detail
    return "HTTP_DESCONHECIDO", detail


NVR_PROBE_PATHS = ("/", "/cgi-bin/magicBox.cgi?action=getDeviceType", "/ISAPI/System/deviceInfo")


def probe_http_port(host, port, tls=None):
    probes = []
    for path in NVR_PROBE_PATHS:
        probes.append(http_probe(host, port, path, tls=tls))
        # Se a porta não fala HTTP, não adianta esperar o timeout de novo em cada caminho.
        if probes[-1]["status"] is None and probes[-1]["error"] != "RECUSADA":
            break
    kind, detail = identify_http(probes)
    return kind, detail, probes


def rtsp_probe(host, port=RTSP_PORT, timeout=HTTP_PROBE_TIMEOUT_S):
    """Envia RTSP OPTIONS (sem login). Qualquer resposta 'RTSP/1.0' prova que o serviço de vídeo responde."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(f"OPTIONS rtsp://{host}:{port}/ RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: MonitorNOC\r\n\r\n".encode())
            data = sock.recv(2048).decode("latin-1", "replace")
    except ConnectionRefusedError:
        return "RECUSADA", ""
    except (socket.timeout, TimeoutError):
        return "SEM RESPOSTA", ""
    except OSError as exc:
        return f"ERRO ({getattr(exc, 'winerror', None) or exc.errno or type(exc).__name__})", ""
    first = data.splitlines()[0] if data else ""
    if first.startswith("RTSP/"):
        server = next((l.split(":", 1)[1].strip() for l in data.splitlines() if l.lower().startswith("server:")), "")
        return "RESPONDE", f"{first.strip()}" + (f" | {server}" if server else "")
    return "SEM PROTOCOLO RTSP", first[:60]


_interception_cache = {}
_interception_lock = threading.Lock()
INTERCEPTION_CACHE_S = 300


def interception_check(ports=None):
    """Procura indícios de interceptação usando um IP reservado para documentação.

    Uma porta que também abre nesse destino é apenas uma suspeita de proxy/NAT/
    interceptação no caminho; não é prova isolada. O resultado é armazenado por 5 min.
    """
    ports = tuple(sorted({p for p, _l in COMMON_NVR_PORTS} | {VMS_PORT, RTSP_PORT})) if ports is None else tuple(ports)
    with _interception_lock:
        cached = _interception_cache.get(ports)
        if cached and time.monotonic() - cached[0] < INTERCEPTION_CACHE_S:
            return set(cached[1])
    with ThreadPoolExecutor(max_workers=max(1, len(ports))) as pool:
        res = dict(zip(ports, pool.map(lambda p: tcp_port_open(INTERCEPTION_TEST_HOST, p, timeout=2.0), ports)))
    result = {p for p, st in res.items() if st == "ABERTA"}
    with _interception_lock:
        _interception_cache[ports] = (time.monotonic(), set(result))
    return result


def _digest_header(user, password, method, uri, challenge):
    params = dict(re.findall(r'(\w+)="?([^",]*)"?', challenge))
    realm, nonce, qop = params.get("realm", ""), params.get("nonce", ""), params.get("qop", "")
    algo = params.get("algorithm", "MD5").upper()
    h = hashlib.sha256 if algo.startswith("SHA-256") else hashlib.md5
    ha1 = h(f"{user}:{realm}:{password}".encode()).hexdigest()
    ha2 = h(f"{method}:{uri}".encode()).hexdigest()
    cnonce = os.urandom(8).hex()
    if "auth" in qop.split(","):
        response = h(f"{ha1}:{nonce}:00000001:{cnonce}:auth:{ha2}".encode()).hexdigest()
        extra = f', qop=auth, nc=00000001, cnonce="{cnonce}"'
    else:
        response = h(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
        extra = ""
    opaque = f', opaque="{params["opaque"]}"' if "opaque" in params else ""
    return (f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
            f'algorithm={params.get("algorithm", "MD5")}, response="{response}"{opaque}{extra}')


def nvr_login_check(host, port, user, password, brand="NVR_DAHUA", tls=None, timeout=HTTP_PROBE_TIMEOUT_S):
    """Faz login Digest e lê o tipo do equipamento. Nunca envia Basic nem grava a senha."""
    tls = (port == 443) if tls is None else tls
    uri = "/ISAPI/System/deviceInfo" if brand == "NVR_HIKVISION" else "/cgi-bin/magicBox.cgi?action=getDeviceType"

    def request(auth_header=None):
        if tls:
            # Ao enviar credenciais, valida o certificado TLS; não aceita certificado próprio inválido.
            ctx = ssl.create_default_context()
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        headers = {"User-Agent": "MonitorNOC", "Connection": "close"}
        if auth_header:
            headers["Authorization"] = auth_header
        conn.request("GET", uri, headers=headers)
        resp = conn.getresponse()
        status = resp.status
        challenge = resp.getheader("WWW-Authenticate", "") or ""
        # O challenge Digest vem no cabeçalho 401. Não leia seu corpo, que em
        # alguns firmwares permanece aberto e pode atrasar a autenticação.
        body = ""
        if status == 200:
            try:
                reader = getattr(resp, "read1", None)
                raw = reader(4096) if reader else resp.read(4096)
                body = raw.decode("utf-8", "replace")
            except (socket.timeout, TimeoutError):
                body = ""  # HTTP 200 confirma o login; o corpo só identifica o modelo.
        conn.close()
        return status, body, challenge

    try:
        status, body, challenge = request()
        if status == 401 and challenge.lower().startswith("digest"):
            status, body, _ = request(_digest_header(user, password, "GET", uri, challenge))
        elif status == 401:
            # Basic sobre HTTP expõe a senha em Base64 (não é criptografia). Não enviamos.
            return "MÉTODO BASIC NÃO ENVIADO POR SEGURANÇA", "O NVR não ofereceu Digest; não enviamos usuário/senha em Basic."
    except (socket.timeout, TimeoutError):
        return "SEM RESPOSTA", ""
    except OSError as exc:
        return f"ERRO ({getattr(exc, 'winerror', None) or exc.errno or type(exc).__name__})", ""
    except http.client.HTTPException as exc:
        return f"RESPOSTA INVÁLIDA ({type(exc).__name__})", ""
    if status == 200:
        model = re.search(r"(?:type|deviceType|model)\s*[=>]\s*([^\r\n<]+)", body, re.I)
        return "LOGIN OK", (model.group(1).strip() if model else body.strip()[:60])
    if status == 401:
        return "USUÁRIO/SENHA RECUSADOS", ""
    if status == 403:
        return "ACESSO NEGADO (403)", ""
    return f"HTTP {status}", body.strip()[:60]


BRAND_LABEL = {"NVR_DAHUA": "NVR Dahua/Intelbras", "NVR_HIKVISION": "NVR Hikvision"}


def verify_nvr(host, unit_port, vms_port=VMS_PORT, credentials=None):
    """Verificação completa de um NVR. Retorna dict com 'verdict', 'video', 'login' e 'lines'."""
    http_ports = []
    for p in (vms_port, unit_port, 80, 443):
        if p and p not in http_ports and p != RTSP_PORT:
            http_ports.append(p)
    tcp_ports = http_ports + [p for p in (37777, 8000) if p not in http_ports]
    intercepted = interception_check()
    # Testa TCP e HTTP separadamente. O navegador pode conseguir abrir a
    # interface em 9090 mesmo quando uma sondagem TCP isolada falha/expira;
    # por isso, NÃO condicionamos a tentativa HTTP ao resultado do TCP.
    with ThreadPoolExecutor(max_workers=len(tcp_ports) + len(http_ports) + 1) as pool:
        tcp_future = {p: pool.submit(tcp_port_open, host, p) for p in tcp_ports}
        http_future = {p: pool.submit(probe_http_port, host, p) for p in http_ports}
        rtsp_future = pool.submit(rtsp_probe, host)
        tcp = {p: f.result() for p, f in tcp_future.items()}
        http = {p: f.result()[:2] for p, f in http_future.items()}
        rtsp_status, rtsp_detail = rtsp_future.result()

    kinds = {p: http[p][0] for p in http}
    lines = [f"  ROTA/ORIGEM: {route_source_ip(host)}"]
    if intercepted:
        lines.append(f"  ATENÇÃO: a rede deste computador ATENDE as portas {', '.join(map(str, sorted(intercepted)))} "
                     f"até para um IP inexistente ({INTERCEPTION_TEST_HOST}). 'Porta aberta' nelas NÃO prova que o NVR respondeu.")
    nvr_ports = {}
    for p in tcp_ports:
        status = tcp[p]
        tag = "monitoramento" if p == vms_port else ("cadastrada" if p == unit_port else "")
        label = f"{p:>5}{' (' + tag + ')' if tag else ''}"
        if p in http:
            kind, detail = http[p]
            if kind in BRAND_LABEL:
                nvr_ports[p] = kind
                if status == "ABERTA":
                    lines.append(f"  {label:<22} ABERTA — {BRAND_LABEL[kind]} CONFIRMADO ({detail})")
                else:
                    lines.append(f"  {label:<22} HTTP RESPONDE — {BRAND_LABEL[kind]} CONFIRMADO "
                                 f"(TCP separado informou {status}; {detail})")
            elif kind == "PROXY":
                lines.append(f"  {label:<22} HTTP RESPONDE — QUEM RESPONDE É UM PROXY/FIREWALL, NÃO O NVR "
                             f"(TCP: {status}; {detail})")
            elif kind == "ROTEADOR":
                lines.append(f"  {label:<22} HTTP RESPONDE — QUEM RESPONDE É UM ROTEADOR, NÃO O NVR "
                             f"(TCP: {status}; {detail})")
            elif kind == "SEM_HTTP":
                lines.append(f"  {label:<22} {status} — SEM RESPOSTA HTTP DE NVR ({detail})")
            else:
                lines.append(f"  {label:<22} HTTP {status} — RESPOSTA NÃO IDENTIFICADA ({detail})")
        else:
            lines.append(f"  {label:<22} {status}")
    rtsp_label = f"{RTSP_PORT:>5} (serviço RTSP)"
    lines.append(f"  {rtsp_label:<22} {rtsp_status}{' — ' + rtsp_detail if rtsp_detail else ''}")
    if rtsp_status == "RESPONDE":
        lines.append("  NOTA: RTSP OPTIONS confirma apenas que o serviço respondeu; não valida stream, autenticação RTSP nem quadros de vídeo.")

    vms_ok = vms_port in nvr_ports
    if vms_ok:
        verdict = f"NVR CONFIRMADO NA PORTA DO MONITORAMENTO ({vms_port})"
    elif nvr_ports:
        others = ", ".join(map(str, nvr_ports))
        verdict = f"NVR RESPONDE NA {others}, MAS NÃO NA {vms_port} (PORTA DO MONITORAMENTO)"
    elif (open_ports := {p for p, st in tcp.items() if st == "ABERTA"}) and open_ports <= intercepted:
        verdict = "PORTAS POSSIVELMENTE INTERCEPTADAS — NVR NÃO CONFIRMADO"
    elif any(k in ("PROXY", "ROTEADOR") for k in kinds.values()):
        verdict = "QUEM RESPONDE É UM PROXY/FIREWALL/ROTEADOR, NÃO O NVR"
    elif open_ports and all(kinds.get(p) == "SEM_HTTP" for p in open_ports if p in kinds):
        verdict = "PORTA ABRE, MAS NADA RESPONDE (PROVÁVEL INTERCEPTAÇÃO)"
    elif open_ports:
        verdict = "PORTA ABERTA, MAS O NVR NÃO FOI IDENTIFICADO"
    elif any(st == "RECUSADA" for st in tcp.values()) or rtsp_status == "RESPONDE":
        verdict = "IP ALCANÇÁVEL, NVR NÃO IDENTIFICADO"
    else:
        verdict = "SEM COMUNICAÇÃO COM O NVR"
    video = "RTSP RESPONDE — STREAM NÃO VALIDADO" if rtsp_status == "RESPONDE" else f"RTSP {rtsp_status}"

    login = ""
    if credentials and credentials[0]:
        target = vms_port if vms_ok else (next(iter(nvr_ports)) if nvr_ports else None)
        if target:
            login, login_detail = nvr_login_check(host, target, credentials[0], credentials[1], nvr_ports[target])
            lines.append(f"  LOGIN NA PORTA {target}: {login}{' — ' + login_detail if login_detail else ''}")
        else:
            login = "LOGIN NÃO TESTADO (NVR NÃO IDENTIFICADO)"
            lines.append("  LOGIN: não testado, nenhum NVR foi identificado.")

    if vms_ok and rtsp_status == "RESPONDE":
        hint = ("OK: o NVR respondeu na porta cadastrada e o serviço RTSP aceitou OPTIONS. "
                "Isso NÃO confirma que um stream de vídeo foi aberto nem que chegaram quadros. "
                "Para validar imagem, ainda é necessário testar DESCRIBE/SETUP/PLAY no caminho RTSP e no canal correto.")
    elif vms_ok:
        hint = (f"O NVR responde na {vms_port}, mas o vídeo (RTSP {RTSP_PORT}) não. Libere a porta {RTSP_PORT} (e a 37777 para Dahua/Intelbras) "
                "no firewall/VPN, ou confirme no sistema de monitoramento qual porta de vídeo ele usa.")
    elif nvr_ports:
        hint = (f"O equipamento está lá, mas a porta {vms_port} usada pelo monitoramento não chega até ele. Peça para a equipe de rede liberar "
                f"a {vms_port} (e a {RTSP_PORT}) no túnel VPN/firewall, ou altere a porta no sistema de monitoramento para "
                f"{', '.join(map(str, nvr_ports))}.")
    elif verdict.startswith(("PORTAS POSSIVELMENTE INTERCEPTADAS", "QUEM RESPONDE", "PORTA ABRE, MAS NADA")):
        hint = ("O teste de referência sugere possível proxy/NAT/interceptação no caminho; isso não é prova definitiva. "
                "Confirme a rota até a unidade e compare o resultado a partir de outra máquina/rede antes de alterar a porta.")
    elif verdict.startswith("SEM COMUNICAÇÃO"):
        hint = "Nada respondeu. Verifique VPN conectada, rota para a faixa da unidade (route print) e energia/link da unidade."
    else:
        hint = "Algo responde nesse IP, mas não foi possível confirmar que é o NVR. Confira o IP cadastrado e a marca do equipamento."
    lines.append(f"  CONCLUSÃO: {verdict} | {video}")
    lines.append(f"  O QUE FAZER: {hint}")
    return {"verdict": verdict, "video": video, "login": login, "lines": lines, "nvr_ports": nvr_ports, "intercepted": intercepted}


def import_units_to_db(units):
    """Importa a lista sem sobrescrever unidades que não possuem sigla."""
    now = datetime.now().isoformat(timespec="seconds")
    inserted = updated = removed_placeholder = 0
    has_generated = any(sigla.startswith("SEM-SIGLA-") for sigla, _name, _ip in units)
    with db() as conn:
        # Em bases antigas, as entradas sem sigla eram gravadas com a chave '-'.
        # Agora elas têm identificadores derivados do nome; remove-se apenas a
        # linha provisória antiga para não deixar um cadastro órfão duplicado.
        if has_generated:
            cursor = conn.execute("DELETE FROM connectivity_units WHERE sigla='-' AND custom_script=0")
            removed_placeholder = max(cursor.rowcount, 0)
        for sigla, name, ip in units:
            sigla = sigla.upper()
            old = conn.execute("SELECT sigla FROM connectivity_units WHERE sigla=?", (sigla,)).fetchone()
            script = default_script(sigla, name, ip, 9090)
            conn.execute("""INSERT INTO connectivity_units(sigla,name,ip,port,script,custom_script,created_at,updated_at)
                VALUES(?,?,?,?,?,0,?,?) ON CONFLICT(sigla) DO UPDATE SET
                name=CASE WHEN connectivity_units.custom_script=1 THEN connectivity_units.name ELSE excluded.name END,
                ip=CASE WHEN connectivity_units.custom_script=1 THEN connectivity_units.ip ELSE excluded.ip END,
                port=CASE WHEN connectivity_units.custom_script=1 THEN connectivity_units.port ELSE excluded.port END,
                script=CASE WHEN connectivity_units.custom_script=1 THEN connectivity_units.script ELSE excluded.script END,
                updated_at=excluded.updated_at""", (sigla, name, ip, 9090, script, now, now))
            if old:
                updated += 1
            else:
                inserted += 1
    return inserted, updated, removed_placeholder


def regenerate_default_scripts():
    """Atualiza o código padrão das unidades sem código personalizado.

    Garante que unidades importadas em versões anteriores passem a usar os
    tempos de espera atuais. Unidades com código personalizado não são tocadas.
    """
    now = datetime.now().isoformat(timespec="seconds")
    changed = 0
    with db() as conn:
        for row in conn.execute("SELECT * FROM connectivity_units WHERE custom_script=0").fetchall():
            script = default_script(row["sigla"], row["name"], row["ip"], row["port"])
            if script != row["script"]:
                conn.execute("UPDATE connectivity_units SET script=?, updated_at=? WHERE sigla=?", (script, now, row["sigla"]))
                changed += 1
    return changed


class UnitEditor(tk.Toplevel):
    def __init__(self, master, existing=None, on_save=None):
        super().__init__(master)
        self.master_app = master
        self.existing = existing
        self.on_save = on_save
        self.title("Adicionar unidade" if existing is None else f"Editar unidade — {existing['sigla']}")
        self.geometry("920x720")
        self.minsize(760, 600)
        self.transient(master)
        self.grab_set()

        form = ttk.Frame(self, padding=12)
        form.pack(fill="x")
        self.sigla = tk.StringVar(value=existing["sigla"] if existing else "")
        self.name = tk.StringVar(value=existing["name"] if existing else "")
        self.ip = tk.StringVar(value=existing["ip"] if existing else "")
        self.port = tk.StringVar(value=str(existing["port"] if existing else 9090))
        for row, (label, var, width) in enumerate((("Sigla", self.sigla, 18), ("Nome da unidade", self.name, 48), ("IP do NVR", self.ip, 28), ("Porta", self.port, 10))):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(form, textvariable=var, width=width).grid(row=row, column=1, sticky="w", padx=8, pady=4)

        ttk.Label(self, text="Código PowerShell individual (editável)", padding=(12, 4)).pack(anchor="w")
        self.code = tk.Text(self, wrap="none", font=("Consolas", 9), undo=True)
        self.code.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        yscroll = ttk.Scrollbar(self.code, orient="vertical", command=self.code.yview)
        self.code.configure(yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y")
        xscroll = ttk.Scrollbar(self, orient="horizontal", command=self.code.xview)
        self.code.configure(xscrollcommand=xscroll.set)
        xscroll.pack(fill="x", padx=12)

        if existing:
            self.code.insert("1.0", existing["script"])
            self.loaded_script = existing["script"]
            self.was_custom = bool(existing["custom_script"])
        else:
            self.code.insert("1.0", default_script(self.sigla.get(), self.name.get(), self.ip.get(), 9090))
            self.loaded_script = self.code.get("1.0", "end-1c").strip()
            self.was_custom = False

        note = ("O código será executado localmente no seu Windows quando esta unidade for testada. "
                "Use apenas scripts que você revisou e confia. Para o resultado aparecer na tabela, "
                "mantenha a última saída como um objeto JSON com as chaves Sigla, Unidade, IP_NVR, Ping, Respostas e Porta_9090.")
        ttk.Label(self, text=note, wraplength=880, foreground="#805500", padding=12).pack(anchor="w")
        buttons = ttk.Frame(self, padding=12)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Gerar código padrão", command=self.generate).pack(side="left")
        ttk.Button(buttons, text="Salvar unidade e código", command=self.save).pack(side="right")
        ttk.Button(buttons, text="Cancelar", command=self.destroy).pack(side="right", padx=8)

    def generate(self):
        try:
            port = int(self.port.get().strip())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("Porta inválida", "Informe uma porta entre 1 e 65535.", parent=self)
            return
        script = default_script(self.sigla.get().strip(), self.name.get().strip(), self.ip.get().strip(), port)
        self.code.delete("1.0", "end")
        self.code.insert("1.0", script)
        self.loaded_script = script
        self.was_custom = False

    def save(self):
        sigla = self.sigla.get().strip().upper()
        name = self.name.get().strip()
        ip = self.ip.get().strip()
        try:
            port = int(self.port.get().strip())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("Porta inválida", "Informe uma porta entre 1 e 65535.", parent=self)
            return
        if not sigla or not name:
            messagebox.showerror("Campos obrigatórios", "Preencha a sigla e o nome da unidade.", parent=self)
            return
        if ip and ip != "-":
            try:
                ipaddress.ip_address(ip)
            except ValueError:
                # Hostnames are also accepted for environments that use DNS.
                if not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", ip):
                    messagebox.showerror("IP/host inválido", "Informe um endereço IP ou hostname válido.", parent=self)
                    return
        script = self.code.get("1.0", "end-1c").strip()
        # If the untouched template is still present, fill it with the saved unit data.
        if not self.was_custom and script == self.loaded_script:
            script = default_script(sigla, name, ip, port)
        if not script:
            messagebox.showerror("Código vazio", "Gere o código padrão ou informe um script.", parent=self)
            return
        now = datetime.now().isoformat(timespec="seconds")
        custom = int(script != default_script(sigla, name, ip, port))
        try:
            with db() as conn:
                duplicate = conn.execute("SELECT sigla FROM connectivity_units WHERE sigla=?", (sigla,)).fetchone()
                if duplicate and (not self.existing or sigla != self.existing["sigla"]):
                    messagebox.showerror("Sigla já cadastrada", "Já existe uma unidade com essa sigla. Edite o cadastro existente.", parent=self)
                    return
                if self.existing and sigla != self.existing["sigla"]:
                    conn.execute("DELETE FROM connectivity_units WHERE sigla=?", (self.existing["sigla"],))
                conn.execute("""INSERT INTO connectivity_units(sigla,name,ip,port,script,custom_script,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(sigla) DO UPDATE SET name=excluded.name,ip=excluded.ip,port=excluded.port,
                    script=excluded.script,custom_script=excluded.custom_script,updated_at=excluded.updated_at""",
                    (sigla, name, ip or "", port, script, custom, now, now))
        except sqlite3.IntegrityError:
            messagebox.showerror("Sigla já cadastrada", "Já existe uma unidade com essa sigla.", parent=self)
            return
        if self.on_save:
            self.on_save(sigla)
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1180x790")
        self.minsize(920, 640)
        self.configure(bg="#eef2f7")
        self.events = queue.Queue()
        self.busy = False
        self.last_results = []

        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", rowheight=27)
        style.configure("TButton", padding=7)

        header = tk.Frame(self, bg="#14263d", padx=18, pady=14)
        header.pack(fill="x")
        tk.Label(header, text="MONITOR NOC", font=("Segoe UI", 20, "bold"), fg="white", bg="#14263d").pack(anchor="w")
        tk.Label(header, text=f"v{APP_VERSION} — Conectividade (Ping + TCP), identificação do NVR e teste do serviço RTSP", fg="#b9d0e9", bg="#14263d").pack(anchor="w")

        self.buttons = []
        toolbar_rows = [
            ("Cadastro", [
                ("Importar arquivo PS1", self.import_ps1),
                ("Adicionar unidade", self.add_unit),
                ("Editar código", self.edit_code),
                ("Definir porta", self.set_port_selected),
                ("Selecionar todas", self.select_all),
                ("Limpar seleção", self.clear_selection),
            ]),
            ("Testes", [
                ("Testar selecionadas", self.test_selected),
                ("Verificar NVR", self.verify_selected),
                ("Diagnosticar portas", self.diagnose_selected),
                ("Exportar CSV", self.export_csv),
            ]),
        ]
        for index, (title, actions) in enumerate(toolbar_rows):
            toolbar = ttk.Frame(self, padding=(8, 8 if index == 0 else 0, 8, 6))
            toolbar.pack(fill="x")
            ttk.Label(toolbar, text=title, width=9).pack(side="left")
            for label, command in actions:
                btn = ttk.Button(toolbar, text=label, command=command)
                btn.pack(side="left", padx=3)
                self.buttons.append(btn)

        searchbar = ttk.Frame(self, padding=(10, 0, 10, 8))
        searchbar.pack(fill="x")
        ttk.Label(searchbar, text="Buscar:").pack(side="left")
        self.search = tk.StringVar()
        entry = ttk.Entry(searchbar, textvariable=self.search, width=34)
        entry.pack(side="left", padx=8)
        self.search.trace_add("write", lambda *_: self.refresh())
        self.summary = tk.StringVar(value="Importe o arquivo PS1 para carregar as unidades.")
        ttk.Label(searchbar, textvariable=self.summary).pack(side="right")

        pane = ttk.Panedwindow(self, orient="vertical")
        pane.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        top = ttk.Frame(pane)
        pane.add(top, weight=3)
        columns = ("sigla", "name", "ip", "port", "ping", "replies", "tcp", "situation", "nvr")
        self.tree = ttk.Treeview(top, columns=columns, show="headings", selectmode="extended")
        headings = (("sigla", "Sigla", 75), ("name", "Unidade", 240), ("ip", "IP do NVR", 145),
                    ("port", "Porta", 60), ("ping", "ICMP", 105), ("replies", "Respostas", 80), ("tcp", "TCP", 150), ("situation", "Situação", 230), ("nvr", "Verificação do NVR", 330))
        for key, title, width in headings:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=55, anchor="w")
        scroll = ttk.Scrollbar(top, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _e: self.edit_code())
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.update_selection_summary())

        bottom = ttk.Frame(pane)
        pane.add(bottom, weight=2)
        ttk.Label(bottom, text="Resultado da execução", padding=(2, 4)).pack(anchor="w")
        self.output = tk.Text(bottom, bg="#101e30", fg="#edf4ff", font=("Consolas", 10), wrap="word", height=12, state="disabled")
        out_scroll = ttk.Scrollbar(bottom, command=self.output.yview)
        self.output.configure(yscrollcommand=out_scroll.set)
        out_scroll.pack(side="right", fill="y")
        self.output.pack(fill="both", expand=True)
        self.output.tag_config("ok", foreground="#78e3a1")
        self.output.tag_config("bad", foreground="#ff8b8b")
        self.output.tag_config("warn", foreground="#ffd37b")
        self.output.tag_config("head", foreground="#79d8ff")

        footer = ttk.Frame(self, padding=8)
        footer.pack(fill="x", side="bottom", before=pane)  # rodapé sempre visível
        self.status = tk.StringVar(value="Pronto. Importe o PS1 ou cadastre uma unidade.")
        ttk.Label(footer, textvariable=self.status).pack(side="left")
        self.progress = ttk.Progressbar(footer, length=250, mode="determinate")
        self.progress.pack(side="right")
        migrated = regenerate_default_scripts()
        self.refresh()
        if migrated:
            self.status.set(f"{migrated} unidade(s) atualizada(s) para o teste padrão v{APP_VERSION}.")
        self.after(100, self.poll)

    def refresh(self, select_sigla=None):
        selected = self.tree.selection() if hasattr(self, "tree") else ()
        q = self.search.get().casefold() if hasattr(self, "search") else ""
        self.tree.delete(*self.tree.get_children())
        with db() as conn:
            rows = conn.execute("""SELECT u.*,
                (SELECT ping FROM connectivity_history h WHERE h.sigla=u.sigla ORDER BY id DESC LIMIT 1) AS last_ping,
                (SELECT replies FROM connectivity_history h WHERE h.sigla=u.sigla ORDER BY id DESC LIMIT 1) AS last_replies,
                (SELECT port_status FROM connectivity_history h WHERE h.sigla=u.sigla ORDER BY id DESC LIMIT 1) AS last_tcp,
                (SELECT situation FROM connectivity_history h WHERE h.sigla=u.sigla ORDER BY id DESC LIMIT 1) AS last_situation,
                (SELECT verdict || CASE WHEN video <> '' THEN ' | ' || video ELSE '' END
                    || CASE WHEN login <> '' THEN ' | ' || login ELSE '' END
                    FROM nvr_checks n WHERE n.sigla=u.sigla ORDER BY id DESC LIMIT 1) AS last_nvr
                FROM connectivity_units u ORDER BY u.name COLLATE NOCASE""").fetchall()
        shown = 0
        for row in rows:
            searchable = f"{row['sigla']} {row['name']} {row['ip']}".casefold()
            if q and q not in searchable:
                continue
            situation = row["last_situation"] or (classify_connectivity(row["last_ping"], row["last_tcp"]) if row["last_ping"] else "Não testada")
            self.tree.insert("", "end", iid=row["sigla"], values=(row["sigla"], row["name"], row["ip"] or "-", row["port"], row["last_ping"] or "Não testada", row["last_replies"] or "-", row["last_tcp"] or "-", situation, row["last_nvr"] or "Não verificado"))
            shown += 1
        for item in selected:
            if self.tree.exists(item):
                self.tree.selection_add(item)
        if select_sigla and self.tree.exists(select_sigla):
            self.tree.selection_set(select_sigla)
            self.tree.see(select_sigla)
        self.summary.set(f"{shown} exibidas | {len(rows)} cadastradas | {len(self.tree.selection())} selecionadas")

    def update_selection_summary(self):
        with db() as conn:
            total = conn.execute("SELECT count(*) FROM connectivity_units").fetchone()[0]
        visible = len(self.tree.get_children())
        self.summary.set(f"{visible} exibidas | {total} cadastradas | {len(self.tree.selection())} selecionadas")

    def append(self, text, clear=False):
        self.output.configure(state="normal")
        if clear:
            self.output.delete("1.0", "end")
        for line in text.splitlines():
            if line.startswith("====="):
                tag = "head"
            elif any(v in line.upper() for v in ("OFFLINE", "INACESSIVEL", "ERRO", "FALHA", "SEM COMUNICAÇÃO", "NÃO NA", "NÃO O NVR", "RECUSADOS", "NÃO PROVA", "SEM ROTA", "SEM RESOLUCAO")):
                tag = "bad"
            elif any(v in line.upper() for v in ("INSTAVEL", "SEM IP", "SEM RESPOSTA", "NAO TESTADA", "TIMEOUT", "RECUSADA", "SUGESTAO", "INDICIO", "ATENÇÃO")):
                tag = "warn"
            elif any(v in line.upper() for v in ("ONLINE", "ACESSIVEL", "ABERTA", "OK:")):
                tag = "ok"
            else:
                tag = ""
            self.output.insert("end", line + "\n", tag)
        self.output.see("end")
        self.output.configure(state="disabled")

    def set_busy(self, busy, total=1):
        self.busy = busy
        for button in self.buttons:
            button.configure(state="disabled" if busy else "normal")
        self.progress.configure(maximum=max(1, total), value=0)

    def import_ps1(self):
        path = filedialog.askopenfilename(title="Selecione o script PowerShell com a lista de unidades", filetypes=[("PowerShell", "*.ps1"), ("Todos os arquivos", "*.*")])
        if not path:
            return
        try:
            units, skipped = parse_ps1_units(path, return_skipped=True)
            inserted, updated, removed_placeholder = import_units_to_db(units)
            self.refresh()
            self.status.set(f"Importação concluída: {inserted} novas e {updated} atualizadas.")
            details = (f"Arquivo importado: {Path(path).name}\nUnidades lidas: {len(units)}\n"
                       f"Novas: {inserted}\nAtualizadas: {updated}\n"
                       f"Cadastros provisórios sem sigla removidos: {removed_placeholder}\n")
            generated = [sigla for sigla, _name, _ip in units if sigla.startswith("SEM-SIGLA-")]
            if generated:
                details += "\nSiglas internas geradas para registros sem sigla:\n" + "\n".join(generated) + "\n"
            details += "\nSelecione as unidades desejadas e clique em Testar selecionadas."
            self.append(details, True)
            if skipped:
                self.append(f"\nATENÇÃO: {len(skipped)} linha(s) do bloco $unidades não foram importadas (formato esperado: @('SIGLA','Nome','IP')):")
                for line in skipped:
                    self.append("  FALHA AO LER: " + line)
        except Exception as exc:
            messagebox.showerror("Falha na importação", str(exc), parent=self)

    def add_unit(self):
        UnitEditor(self, on_save=lambda sigla: (self.refresh(sigla), self.status.set(f"Unidade {sigla} salva.")))

    def edit_code(self):
        selected = self.tree.selection()
        if len(selected) != 1:
            messagebox.showinfo("Editar código", "Selecione exatamente uma unidade para editar o código.", parent=self)
            return
        with db() as conn:
            row = conn.execute("SELECT * FROM connectivity_units WHERE sigla=?", (selected[0],)).fetchone()
        if row:
            UnitEditor(self, existing=row, on_save=lambda sigla: (self.refresh(sigla), self.status.set(f"Código da unidade {sigla} salvo.")))

    def select_all(self):
        self.tree.selection_set(self.tree.get_children())
        self.summary.set(self.summary.get().split("|")[0] + f"| {len(self.tree.selection())} selecionadas")

    def clear_selection(self):
        self.tree.selection_remove(self.tree.selection())
        self.refresh()

    def test_selected(self):
        selected = list(self.tree.selection())
        if not selected:
            messagebox.showinfo("Teste de conectividade", "Selecione uma ou mais unidades. Use 'Selecionar todas' se quiser testar a lista inteira.", parent=self)
            return
        with db() as conn:
            rows = [conn.execute("SELECT * FROM connectivity_units WHERE sigla=?", (sigla,)).fetchone() for sigla in selected]
        rows = [row for row in rows if row]
        custom = [row["sigla"] for row in rows if row["custom_script"]]
        if custom:
            message = ("As unidades abaixo possuem código personalizado, que será executado localmente no seu Windows:\n\n" +
                       ", ".join(custom) + "\n\nExecute somente se você revisou e confia nesses códigos. Continuar?")
            if not messagebox.askyesno("Confirmar execução de código personalizado", message, parent=self):
                return
        self.last_results = []
        self.set_busy(True, len(rows))
        self.append("", True)
        self.status.set(f"Testando {len(rows)} unidade(s) com até {min(MAX_TEST_WORKERS, len(rows))} execuções simultâneas...")

        def test_one(row):
            try:
                route = route_source_ip(row["ip"])
                data, raw, code, stderr = run_powershell_script(row["script"])
                result = {
                    "Sigla": str(data.get("Sigla", row["sigla"])),
                    "Unidade": str(data.get("Unidade", row["name"])),
                    "IP_NVR": str(data.get("IP_NVR", row["ip"] or "-")),
                    "Porta": row["port"],
                    "Rota_Origem": route,
                    "Ping": str(data.get("Ping", "INDETERMINADO")),
                    "Respostas": str(data.get("Respostas", "-")),
                    "Porta_9090": str(data.get("Porta_9090", "INDETERMINADA")),
                    "_raw": raw,
                }
                result["Status_TCP"] = result["Porta_9090"]
                result["Situacao"] = classify_connectivity(result["Ping"], result["Status_TCP"], route)
                if result["Situacao"].startswith("ONLINE") and row["port"] in interception_check():
                    # A rede deste computador atende essa porta até para IP inexistente.
                    result["Situacao"] = "NÃO CONFIRMADO — SUSPEITA DE INTERCEPTAÇÃO (USE VERIFICAR NVR)"
                return row, result, None
            except Exception as exc:
                error = str(exc)
                route = locals().get("route", "ROTA NÃO IDENTIFICADA")
                result = {
                    "Sigla": row["sigla"], "Unidade": row["name"], "IP_NVR": row["ip"] or "-",
                    "Porta": row["port"], "Rota_Origem": route, "Ping": "ERRO", "Respostas": "-",
                    "Porta_9090": "NAO EXECUTADA", "Status_TCP": "NAO EXECUTADA",
                    "Situacao": "ERRO NO TESTE", "_raw": error,
                }
                return row, result, error

        def worker():
            try:
                with ThreadPoolExecutor(max_workers=min(MAX_TEST_WORKERS, len(rows))) as pool:
                    futures = [pool.submit(test_one, row) for row in rows]
                    for index, future in enumerate(as_completed(futures), 1):
                        row, result, error = future.result()
                        with db() as conn:
                            conn.execute("""INSERT INTO connectivity_history
                                (tested_at,sigla,name,ip,ping,replies,port_status,raw_output,route_source,situation)
                                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                (datetime.now().isoformat(timespec="seconds"), result["Sigla"], result["Unidade"],
                                 result["IP_NVR"], result["Ping"], result["Respostas"], result["Status_TCP"],
                                 result["_raw"], result["Rota_Origem"], result["Situacao"]))
                        self.last_results.append(result)
                        self.events.put(("line", f"===== {row['sigla']} — {row['name']} =====\n"
                                         f"IP: {row['ip'] or 'SEM IP'} | Porta: {row['port']} | Rota/origem: {result['Rota_Origem']}\n"
                                         f"ICMP: {result['Ping']} ({result['Respostas']})\n"
                                         f"TCP {row['port']}: {result['Status_TCP']}\n"
                                         f"SITUAÇÃO: {result['Situacao']}"))
                        if error:
                            self.events.put(("line", "DETALHE DO ERRO: " + error))
                        self.events.put(("progress", index))
            except Exception as exc:
                self.events.put(("line", f"ERRO GERAL NA EXECUÇÃO: {type(exc).__name__}: {exc}"))
            finally:
                self.events.put(("done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _selected_rows(self):
        selected = list(self.tree.selection())
        with db() as conn:
            rows = [conn.execute("SELECT * FROM connectivity_units WHERE sigla=?", (sigla,)).fetchone() for sigla in selected]
        return [row for row in rows if row]

    def diagnose_selected(self):
        rows = [row for row in self._selected_rows() if row["ip"]]
        if not rows:
            messagebox.showinfo("Diagnosticar portas", "Selecione uma ou mais unidades com IP cadastrado.", parent=self)
            return
        self.set_busy(True, len(rows))
        self.append("", True)
        ports_txt = ", ".join(f"{p} ({label})" for p, label in COMMON_NVR_PORTS)
        self.append(f"Diagnóstico de portas comuns de NVR: {ports_txt}\n"
                    "ABERTA = o destino aceitou TCP (ainda não confirma que seja o NVR) | RECUSADA = o destino respondeu, mas a porta está fechada | "
                    "SEM RESPOSTA = não houve confirmação (rota/VPN/firewall)\n")
        self.status.set(f"Diagnosticando {len(rows)} unidade(s), com até {min(MAX_TEST_WORKERS, len(rows))} em paralelo...")

        def diagnose_one(row):
            try:
                results = diagnose_ports(row["ip"])
                route = route_source_ip(row["ip"])
                intercepted = interception_check()
                lines = [f"===== {row['sigla']} — {row['name']} | {row['ip']} (porta cadastrada: {row['port']}) =====",
                         f"  ROTA/ORIGEM: {route}"]
                for port, label, status in results:
                    flag = " (SUSPEITA DE INTERCEPTAÇÃO — NÃO CONFIRMA O NVR)" if status == "ABERTA" and port in intercepted else ""
                    lines.append(f"  {port:>5} {label:<18} {status}{flag}")
                suspected_ports = [port for port, _label, status in results if status == "ABERTA" and port in intercepted]
                open_ports = [port for port, _label, status in results if status == "ABERTA" and port not in intercepted]
                answered = any(status in ("ABERTA", "RECUSADA") for _p, _l, status in results)
                if open_ports and row["port"] not in open_ports:
                    lines.append(f"  SUGESTÃO: a porta cadastrada ({row['port']}) não respondeu, mas {', '.join(map(str, open_ports))} sim. "
                                 "Use 'Definir porta' somente depois de confirmar qual serviço respondeu.")
                elif open_ports:
                    lines.append(f"  INDÍCIO: a porta cadastrada ({row['port']}) aceita TCP; use 'Verificar NVR' para confirmar a identidade do serviço.")
                elif suspected_ports:
                    lines.append(f"  ATENÇÃO: as portas {', '.join(map(str, suspected_ports))} também aceitaram conexão no IP de referência reservado. Há suspeita de interceptação; confirme por outro caminho antes de concluir.")
                elif answered:
                    lines.append("  INDÍCIO: o IP respondeu, mas nenhuma porta comum de NVR foi confirmada como serviço do NVR. Confirme a porta do equipamento.")
                else:
                    lines.append("  INDÍCIO: nenhuma resposta. Verifique VPN, rota para a rede (route print) e conflito de faixa IP.")
                return row, lines, None
            except Exception as exc:
                return row, [f"===== {row['sigla']} — {row['name']} =====", f"ERRO NO DIAGNÓSTICO: {type(exc).__name__}: {exc}"], exc

        def worker():
            try:
                with ThreadPoolExecutor(max_workers=min(MAX_TEST_WORKERS, len(rows))) as pool:
                    futures = [pool.submit(diagnose_one, row) for row in rows]
                    for index, future in enumerate(as_completed(futures), 1):
                        _row, lines, error = future.result()
                        self.events.put(("line", "\n".join(lines)))
                        self.events.put(("progress", index))
            except Exception as exc:
                self.events.put(("line", f"ERRO GERAL NO DIAGNÓSTICO: {type(exc).__name__}: {exc}"))
            finally:
                self.events.put(("done_diag", len(rows)))

        threading.Thread(target=worker, daemon=True).start()

    def _ask_credentials(self):
        """Pergunta (opcionalmente) usuário e senha do NVR. Nada é gravado em disco."""
        if not messagebox.askyesno(
                "Verificar NVR",
                "Testar também o LOGIN no NVR?\n\n"
                "Sim: informe o usuário e a senha usados pelo sistema de monitoramento. Eles ficam só na memória "
                "durante esta verificação e não são gravados.\n\n"
                "Não: verifica apenas se o NVR e o vídeo respondem (sem login).", parent=self):
            return None
        user = simpledialog.askstring("Login do NVR", "Usuário:", parent=self)
        if not user:
            return None
        password = simpledialog.askstring("Login do NVR", "Senha:", parent=self, show="*")
        if password is None:
            return None
        return (user, password)

    def verify_selected(self):
        rows = [row for row in self._selected_rows() if row["ip"]]
        if not rows:
            messagebox.showinfo("Verificar NVR", "Selecione uma ou mais unidades com IP cadastrado.", parent=self)
            return
        credentials = self._ask_credentials()
        self.set_busy(True, len(rows))
        self.append("", True)
        self.append(f"Verificação de NVR — testa HTTP primeiro na porta prioritária {VMS_PORT} (interface web/monitoramento), "
                    f"depois na porta cadastrada e nas portas 80/443. O teste HTTP é executado mesmo se a sondagem TCP falhar. "
                    f"Também verifica RTSP ({RTSP_PORT}) com OPTIONS; isso não confirma a recepção de vídeo."
                    + (" Login Digest: SIM (na porta do NVR identificada)." if credentials else " Login: não testado.") + "\n")
        self.status.set(f"Verificando {len(rows)} NVR(s)...")

        def check(row):
            try:
                return row, verify_nvr(row["ip"], row["port"], VMS_PORT, credentials), None
            except Exception as exc:
                return row, None, f"{type(exc).__name__}: {exc}"

        def worker():
            warned = False
            try:
                with ThreadPoolExecutor(max_workers=min(MAX_TEST_WORKERS, len(rows))) as pool:
                    for index, future in enumerate(as_completed([pool.submit(check, r) for r in rows]), 1):
                        row, result, error = future.result()
                        head = f"===== {row['sigla']} — {row['name']} | {row['ip']} ====="
                        if error:
                            verdict, video, login, details = "ERRO NA VERIFICAÇÃO", "", "", error
                            self.events.put(("line", f"{head}\nERRO NA VERIFICAÇÃO: {error}"))
                        else:
                            verdict, video, login = result["verdict"], result["video"], result["login"]
                            lines = result["lines"]
                            if warned:
                                lines = [l for l in lines if not l.startswith("  ATENÇÃO: a rede deste computador")]
                            warned = warned or bool(result["intercepted"])
                            details = "\n".join(result["lines"])
                            self.events.put(("line", head + "\n" + "\n".join(lines)))
                        if not any(r.get("Sigla") == row["sigla"] for r in self.last_results):
                            # Permite exportar o CSV mesmo quando só a verificação de NVR foi executada.
                            self.last_results.append({"Sigla": row["sigla"], "Unidade": row["name"], "IP_NVR": row["ip"], "Porta": row["port"]})
                        with db() as conn:
                            conn.execute("INSERT INTO nvr_checks(tested_at,sigla,ip,verdict,video,login,details) VALUES(?,?,?,?,?,?,?)",
                                         (datetime.now().isoformat(timespec="seconds"), row["sigla"], row["ip"], verdict, video, login, details))
                        self.events.put(("progress", index))
            except Exception as exc:
                self.events.put(("line", f"ERRO GERAL NA VERIFICAÇÃO: {type(exc).__name__}: {exc}"))
            finally:
                self.events.put(("done_verify", len(rows)))

        threading.Thread(target=worker, daemon=True).start()

    def set_port_selected(self):
        rows = self._selected_rows()
        if not rows:
            messagebox.showinfo("Definir porta", "Selecione uma ou mais unidades.", parent=self)
            return
        port = simpledialog.askinteger("Definir porta", f"Nova porta TCP para {len(rows)} unidade(s) selecionada(s):",
                                       parent=self, minvalue=1, maxvalue=65535, initialvalue=rows[0]["port"])
        if not port:
            return
        now = datetime.now().isoformat(timespec="seconds")
        changed, skipped = 0, []
        with db() as conn:
            for row in rows:
                if row["custom_script"]:
                    skipped.append(row["sigla"])
                    continue
                conn.execute("UPDATE connectivity_units SET port=?, script=?, updated_at=? WHERE sigla=?",
                             (port, default_script(row["sigla"], row["name"], row["ip"], port), now, row["sigla"]))
                changed += 1
        self.refresh()
        msg = f"Porta {port} definida em {changed} unidade(s)."
        if skipped:
            msg += f" Ignoradas por terem código personalizado (edite manualmente): {', '.join(skipped)}."
        self.status.set(msg)
        self.append(msg)

    def export_csv(self):
        if not self.last_results:
            messagebox.showinfo("Exportar CSV", "Execute pelo menos um teste antes de exportar.", parent=self)
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile=f"Resultado_Teste_NVR_9090_{datetime.now():%Y%m%d_%H%M%S}.csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        fields = ["Sigla", "Unidade", "IP_NVR", "Porta", "Rota_Origem", "Ping", "Respostas", "Status_TCP", "Situacao",
                  "Verificacao_NVR", "Video_RTSP", "Login_NVR", "Verificado_em"]
        with db() as conn:
            for result in self.last_results:
                last = conn.execute("SELECT * FROM nvr_checks WHERE sigla=? ORDER BY id DESC LIMIT 1", (result["Sigla"],)).fetchone()
                if last:
                    result.update(Verificacao_NVR=last["verdict"], Video_RTSP=last["video"], Login_NVR=last["login"], Verificado_em=last["tested_at"])
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields, delimiter=";", extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.last_results)
        self.status.set(f"Relatório exportado: {path}")
        messagebox.showinfo("Exportação concluída", f"CSV salvo em:\n{path}", parent=self)

    def poll(self):
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                self.append(value)
            elif kind == "progress":
                self.progress["value"] = value
            elif kind == "done":
                self.set_busy(False)
                self.refresh()
                self.status.set(f"Execução concluída: {len(self.last_results)} unidade(s).")
            elif kind == "done_verify":
                self.set_busy(False)
                self.refresh()
                self.status.set(f"Verificação de NVR concluída: {value} unidade(s).")
            elif kind == "done_diag":
                self.set_busy(False)
                self.status.set(f"Diagnóstico concluído: {value} unidade(s).")
        self.after(100, self.poll)


if __name__ == "__main__":
    App().mainloop()