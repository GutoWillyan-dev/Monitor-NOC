import csv
import ipaddress
from contextlib import contextmanager
import json
import os
import queue
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import tkinter as tk
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

APP_VERSION = "0.8.1"
APP_NAME = f"Monitor NOC {APP_VERSION} | Teste Ping + TCP"

# Tempos de espera maiores para links via VPN (4G/satélite podem passar de 1 s).
PING_TIMEOUT_MS = 2000
TCP_TIMEOUT_MS = 5000

# Portas mais comuns de NVR/DVR. Via VPN o NVR costuma responder na porta
# nativa (80, 37777, 8000...), e não na porta redirecionada do DDNS (9090).
COMMON_NVR_PORTS = (
    (80, "HTTP"),
    (443, "HTTPS"),
    (554, "RTSP"),
    (8000, "Hikvision SDK"),
    (8080, "HTTP alternativo"),
    (9090, "Porta DDNS atual"),
    (34567, "XMEye/Xiongmai"),
    (37777, "Intelbras/Dahua"),
)
DIAG_TCP_TIMEOUT_S = 3.0
MAX_TEST_WORKERS = 4

BASE = Path(__file__).resolve().parent
DATA_DIR = BASE / "data"
DATA_DIR.mkdir(exist_ok=True)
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
        tk.Label(header, text=f"v{APP_VERSION} — Teste seletivo de conectividade — Ping + TCP (porta por unidade)", fg="#b9d0e9", bg="#14263d").pack(anchor="w")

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
        columns = ("sigla", "name", "ip", "port", "ping", "replies", "tcp", "situation")
        self.tree = ttk.Treeview(top, columns=columns, show="headings", selectmode="extended")
        headings = (("sigla", "Sigla", 75), ("name", "Unidade", 240), ("ip", "IP do NVR", 145),
                    ("port", "Porta", 60), ("ping", "ICMP", 105), ("replies", "Respostas", 80), ("tcp", "TCP", 165), ("situation", "Situação", 245))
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
                (SELECT situation FROM connectivity_history h WHERE h.sigla=u.sigla ORDER BY id DESC LIMIT 1) AS last_situation
                FROM connectivity_units u ORDER BY u.name COLLATE NOCASE""").fetchall()
        shown = 0
        for row in rows:
            searchable = f"{row['sigla']} {row['name']} {row['ip']}".casefold()
            if q and q not in searchable:
                continue
            situation = row["last_situation"] or (classify_connectivity(row["last_ping"], row["last_tcp"]) if row["last_ping"] else "Não testada")
            self.tree.insert("", "end", iid=row["sigla"], values=(row["sigla"], row["name"], row["ip"] or "-", row["port"], row["last_ping"] or "Não testada", row["last_replies"] or "-", row["last_tcp"] or "-", situation))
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
            elif any(v in line.upper() for v in ("OFFLINE", "INACESSIVEL", "ERRO", "FALHA", "SEM ROTA", "SEM RESOLUCAO")):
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
                    "ABERTA = o equipamento aceita conexão nessa porta | RECUSADA = o IP respondeu, mas a porta está fechada | "
                    "SEM RESPOSTA = nada respondeu (rota/VPN/firewall)\n")
        self.status.set(f"Diagnosticando portas de {len(rows)} unidade(s)...")

        def worker():
            for index, row in enumerate(rows, 1):
                try:
                    results = diagnose_ports(row["ip"])
                except Exception as exc:
                    self.events.put(("line", f"===== {row['sigla']} — {row['name']} =====\nERRO NO DIAGNÓSTICO: {type(exc).__name__}: {exc}"))
                    self.events.put(("progress", index))
                    continue
                try:
                    route = route_source_ip(row["ip"])
                except Exception as exc:
                    route = f"ROTA NÃO IDENTIFICADA ({type(exc).__name__})"
                lines = [f"===== {row['sigla']} — {row['name']} | {row['ip']} (porta cadastrada: {row['port']}) =====",
                         f"  ROTA/ORIGEM: {route}"]
                for port, label, status in results:
                    lines.append(f"  {port:>5} {label:<18} {status}")
                open_ports = [port for port, _label, status in results if status == "ABERTA"]
                answered = any(status in ("ABERTA", "RECUSADA") for _p, _l, status in results)
                if open_ports and row["port"] not in open_ports:
                    lines.append(f"  SUGESTAO: a porta cadastrada ({row['port']}) não respondeu, mas {', '.join(map(str, open_ports))} sim. "
                                 "Use 'Definir porta' para trocar.")
                elif open_ports:
                    lines.append(f"  OK: a porta cadastrada ({row['port']}) está ACESSIVEL.")
                elif answered:
                    lines.append("  INDICIO: o IP responde, mas nenhuma porta comum de NVR está aberta. Confirme a porta do equipamento.")
                else:
                    lines.append("  INDICIO: nenhuma resposta. Verifique se a VPN está conectada, se há rota para essa rede "
                                 "(route print) e se a faixa de IP não conflita com a rede local.")
                self.events.put(("line", "\n".join(lines)))
                self.events.put(("progress", index))
            self.events.put(("done_diag", len(rows)))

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
        fields = ["Sigla", "Unidade", "IP_NVR", "Porta", "Rota_Origem", "Ping", "Respostas", "Status_TCP", "Situacao"]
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
            elif kind == "done_diag":
                self.set_busy(False)
                self.status.set(f"Diagnóstico concluído: {value} unidade(s).")
        self.after(100, self.poll)


if __name__ == "__main__":
    App().mainloop()