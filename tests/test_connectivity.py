"""Testes do Monitor NOC que não dependem de Windows nem de rede externa.

Execute a partir da raiz do repositório:
    python -m unittest discover -s tests
"""
import hashlib
import re
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import connectivity_gui as g  # noqa: E402

SAMPLE = (
    "# lista de teste\r\n"
    "$unidades = @(\r\n"
    "    @('AAA', 'Unidade Alfa', '10.0.0.1'),\r\n"
    "    @(\"BBB\", \"Unidade Beta\", \"10.0.0.2\"),\r\n"
    "    @('CCC', 'Unidade D''Ávila', '-'),\r\n"
    "    @(\"DDD\", \"Unidade `\"Aspas`\"\", 'nvr.exemplo.local'),\r\n"
    "    @('EEE', 'Só dois campos'),\r\n"
    "    @('-', 'Base Operacional Campos Altos', '-'),\r\n"
    "    @('-', 'Base Operacional Cuiabá', '-'),\r\n"
    "  )\r\n"
    "foreach ($u in $unidades) { Write-Host $u }\r\n"
)


class ParsePs1Tests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".ps1")
        with open(fd, "w", encoding="utf-8-sig", newline="") as f:
            f.write(SAMPLE)

    def tearDown(self):
        Path(self.path).unlink(missing_ok=True)

    def test_aspas_simples_e_duplas(self):
        rows, skipped = g.parse_ps1_units(self.path, return_skipped=True)
        self.assertEqual(rows, [
            ("AAA", "Unidade Alfa", "10.0.0.1"),
            ("BBB", "Unidade Beta", "10.0.0.2"),
            ("CCC", "Unidade D'Ávila", ""),
            ("DDD", 'Unidade "Aspas"', "nvr.exemplo.local"),
            ("SEM-SIGLA-BASE-OPERACIONAL-CAMPOS-ALTOS", "Base Operacional Campos Altos", ""),
            ("SEM-SIGLA-BASE-OPERACIONAL-CUIABA", "Base Operacional Cuiabá", ""),
        ])
        self.assertEqual(len(skipped), 1)
        self.assertIn("EEE", skipped[0])
        missing_sigla = [row for row in rows if row[1].startswith("Base Operacional")]
        self.assertEqual(len(missing_sigla), 2)
        self.assertNotEqual(missing_sigla[0][0], missing_sigla[1][0])
        self.assertTrue(all(row[0].startswith("SEM-SIGLA-") for row in missing_sigla))

    def test_sem_bloco(self):
        Path(self.path).write_text("Write-Host 'nada'", encoding="utf-8")
        with self.assertRaises(ValueError):
            g.parse_ps1_units(self.path)


class ImportMigrationTests(unittest.TestCase):
    def test_remove_chave_provisoria_sem_sigla(self):
        original_db = g.DB_PATH
        with tempfile.TemporaryDirectory() as tmp:
            g.DB_PATH = Path(tmp) / "test.sqlite3"
            try:
                now = "2026-12-20T10:00:00"
                with g.db() as conn:
                    conn.execute("""INSERT INTO connectivity_units
                        (sigla,name,ip,port,script,custom_script,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?)""",
                        ("-", "Base Operacional antiga", "", 9090,
                         g.default_script("-", "Base Operacional antiga", "", 9090), 0, now, now))
                units = [
                    ("SEM-SIGLA-BASE-CAMPOS-ALTOS", "Base Operacional Campos Altos", ""),
                    ("SEM-SIGLA-BASE-CUIABA", "Base Operacional Cuiabá", ""),
                ]
                inserted, updated, removed = g.import_units_to_db(units)
                with g.db() as conn:
                    rows = conn.execute("SELECT sigla FROM connectivity_units ORDER BY sigla").fetchall()
                self.assertEqual((inserted, updated, removed), (2, 0, 1))
                self.assertEqual([row[0] for row in rows], [u[0] for u in units])

                # Um cadastro antigo com script personalizado nunca é apagado automaticamente.
                with g.db() as conn:
                    conn.execute("""INSERT INTO connectivity_units
                        (sigla,name,ip,port,script,custom_script,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?)""",
                        ("-", "Cadastro personalizado", "", 9090, "Write-Output 'custom'", 1, now, now))
                inserted, updated, removed = g.import_units_to_db(units)
                with g.db() as conn:
                    preserved = conn.execute("SELECT custom_script FROM connectivity_units WHERE sigla='-'").fetchone()
                self.assertEqual(removed, 0)
                self.assertIsNotNone(preserved)
                self.assertEqual(preserved[0], 1)
            finally:
                g.DB_PATH = original_db


class DefaultScriptTests(unittest.TestCase):
    def test_tempos_de_espera(self):
        script = g.default_script("AAA", "Alfa", "10.0.0.1", 37777)
        self.assertIn(f"$timeoutPingMs = {g.PING_TIMEOUT_MS}", script)
        self.assertIn(f"$timeoutPortaMs = {g.TCP_TIMEOUT_MS}", script)
        self.assertIn("ping.exe -n 3 -w $timeoutPingMs $ip", script)
        self.assertIn("$porta = 37777", script)

    def test_aspas_escapadas(self):
        self.assertIn("$nome = 'D''Ávila'", g.default_script("A", "D'Ávila", "1.1.1.1"))

    def test_ping_sem_resposta_nao_chama_nvr_de_offline(self):
        self.assertIn("$statusPing = 'SEM RESPOSTA'", g.default_script("A", "Alfa", "10.0.0.1"))
        self.assertNotIn("$statusPing = 'OFFLINE'", g.default_script("A", "Alfa", "10.0.0.1"))


class ClassificationTests(unittest.TestCase):
    def test_tcp_acessivel_confirma_online_mesmo_sem_ping(self):
        self.assertEqual(g.classify_connectivity("SEM RESPOSTA", "ACESSIVEL"), "ONLINE — TCP ACESSÍVEL")

    def test_ping_responde_mas_porta_nao(self):
        self.assertEqual(g.classify_connectivity("ONLINE", "INACESSIVEL (TIMEOUT)"), "HOST RESPONDE — TCP NÃO ACESSÍVEL")

    def test_sem_ping_e_sem_tcp_nao_confirma_offline(self):
        result = g.classify_connectivity("SEM RESPOSTA", "INACESSIVEL (TIMEOUT)")
        self.assertIn("VERIFICAR ROTA/VPN/FIREWALL", result)
        self.assertNotIn("OFFLINE", result)

    def test_sem_rota_tem_classificacao_propria(self):
        self.assertIn("SEM ROTA", g.classify_connectivity("SEM RESPOSTA", "INACESSIVEL", "SEM ROTA (10051)"))

    def test_rota_local_retorna_ip_de_origem(self):
        self.assertEqual(g.route_source_ip("127.0.0.1"), "127.0.0.1")


class PortDiagnosticTests(unittest.TestCase):
    def test_aberta_e_recusada(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        threading.Thread(target=lambda: srv.accept()[0].close(), daemon=True).start()
        try:
            self.assertEqual(g.tcp_port_open("127.0.0.1", port), "ABERTA")
        finally:
            srv.close()
        # Porta reservada mas sem listen(): o sistema recusa a conexão.
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        try:
            self.assertEqual(g.tcp_port_open("127.0.0.1", closed.getsockname()[1]), "RECUSADA")
        finally:
            closed.close()

    def test_diagnose_ports_formato(self):
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        try:
            results = g.diagnose_ports("127.0.0.1", ports=((port, "teste"),))
        finally:
            closed.close()
        self.assertEqual(results, [(port, "teste", "RECUSADA")])


class FakeDahuaHandler(BaseHTTPRequestHandler):
    USER, PASSWORD, REALM, NONCE = "operador", "senha-teste", "Login to 7J0ABC123", "n0nce"

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/cgi-bin/"):
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Digest"):
                p = dict(re.findall(r'(\w+)="?([^",]*)"?', auth))
                ha1 = hashlib.md5(f"{self.USER}:{self.REALM}:{self.PASSWORD}".encode()).hexdigest()
                ha2 = hashlib.md5(f"GET:{p['uri']}".encode()).hexdigest()
                expected = hashlib.md5(f"{ha1}:{self.NONCE}:{p['nc']}:{p['cnonce']}:auth:{ha2}".encode()).hexdigest()
                if p.get("username") == self.USER and p.get("response") == expected:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"type=DHI-NVR4432-4KS2\r\n")
                    return
            self.send_response(401)
            self.send_header("WWW-Authenticate", f'Digest realm="{self.REALM}", qop="auth", nonce="{self.NONCE}"')
            self.end_headers()
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"<html><title>WEB SERVICE</title></html>")


def _probe(status=None, server="", realm="", title="", body="", headers="", error=""):
    return {"port": 80, "path": "/", "status": status, "server": server, "realm": realm, "auth": "",
            "location": "", "title": title, "body": body, "headers": headers, "error": error}


class NvrIdentificationTests(unittest.TestCase):
    def test_dahua_pelo_realm(self):
        kind, _ = g.identify_http([_probe(401, realm="Login to 7J0ABC123")])
        self.assertEqual(kind, "NVR_DAHUA")

    def test_hikvision_pelo_servidor(self):
        kind, _ = g.identify_http([_probe(401, server="App-webs/", realm="DS-7608NI")])
        self.assertEqual(kind, "NVR_HIKVISION")

    def test_proxy_squid(self):
        kind, _ = g.identify_http([_probe(403, server="squid/5.7", headers="X-Squid-Error: ERR_ACCESS_DENIED")])
        self.assertEqual(kind, "PROXY")

    def test_sem_http(self):
        kind, _ = g.identify_http([_probe(error="CONECTOU, MAS NÃO RESPONDEU HTTP")])
        self.assertEqual(kind, "SEM_HTTP")

    def test_timeout_antes_dos_cabecalhos_e_diagnosticado_separadamente(self):
        class FakeConnection:
            def __init__(self, *args, **kwargs):
                pass
            def request(self, *args, **kwargs):
                pass
            def getresponse(self):
                raise socket.timeout("sem cabeçalhos")
            def close(self):
                pass

        with patch.object(g.http.client, "HTTPConnection", FakeConnection):
            info = g.http_probe("10.0.0.20", 9090, tls=False)

        self.assertIsNone(info["status"])
        self.assertEqual(info["error"], "TCP/ENVIO INICIADO, MAS SEM CABEÇALHOS HTTP")

    def test_cabecalho_digest_e_preservado_se_corpo_expira(self):
        class FakeResponse:
            status = 401
            def getheader(self, name, default=""):
                return {
                    "WWW-Authenticate": 'Digest realm="Login to SERIAL-DHUA-01", qop="auth", nonce="abc"',
                    "Server": "Dahua",
                    "Location": "",
                }.get(name, default)
            def getheaders(self):
                return [("WWW-Authenticate", 'Digest realm="Login to SERIAL-DHUA-01", qop="auth", nonce="abc"'),
                        ("Server", "Dahua")]
            def read1(self, amount):
                raise socket.timeout("firmware manteve o corpo aberto")
            def read(self, amount):
                raise AssertionError("read() bloqueante não deve ser usado")

        class FakeConnection:
            def __init__(self, *args, **kwargs):
                self.response = FakeResponse()
            def request(self, *args, **kwargs):
                pass
            def getresponse(self):
                return self.response
            def close(self):
                pass

        with patch.object(g.http.client, "HTTPConnection", FakeConnection):
            info = g.http_probe("10.0.0.20", 9090, tls=False)

        kind, detail = g.identify_http([info])
        self.assertEqual(info["status"], 401)
        self.assertEqual(kind, "NVR_DAHUA")
        self.assertIn("SERIAL-DHUA-01", detail)


class NvrNetworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeDahuaHandler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_identifica_dahua_sem_login(self):
        kind, detail, _ = g.probe_http_port("127.0.0.1", self.port)
        self.assertEqual(kind, "NVR_DAHUA")
        self.assertIn("Login to", detail)

    def test_login_digest_ok_e_recusado(self):
        status, model = g.nvr_login_check("127.0.0.1", self.port, "operador", "senha-teste")
        self.assertEqual((status, model), ("LOGIN OK", "DHI-NVR4432-4KS2"))
        status, _ = g.nvr_login_check("127.0.0.1", self.port, "operador", "errada")
        self.assertEqual(status, "USUÁRIO/SENHA RECUSADOS")

    def test_rtsp_responde(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen()

        def serve():
            conn, _ = srv.accept()
            conn.recv(1024)
            conn.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nServer: Rtsp Server/3.0\r\n\r\n")
            conn.close()

        threading.Thread(target=serve, daemon=True).start()
        try:
            status, detail = g.rtsp_probe("127.0.0.1", srv.getsockname()[1])
        finally:
            srv.close()
        self.assertEqual(status, "RESPONDE")
        self.assertIn("Rtsp Server", detail)


class BasicOnlyHandler(BaseHTTPRequestHandler):
    authorization_headers = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.authorization_headers.append(self.headers.get("Authorization"))
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="NVR"')
        self.end_headers()


class NvrSecurityAndVerdictTests(unittest.TestCase):
    def test_nao_envia_basic_em_http(self):
        BasicOnlyHandler.authorization_headers = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), BasicOnlyHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            status, _ = g.nvr_login_check("127.0.0.1", server.server_address[1], "operador", "senha")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(status, "MÉTODO BASIC NÃO ENVIADO POR SEGURANÇA")
        self.assertEqual(BasicOnlyHandler.authorization_headers, [None])

    def test_rtsp_options_nao_e_rotulado_como_video_confirmado(self):
        with patch.object(g, "tcp_port_open", side_effect=lambda _host, port, timeout=g.DIAG_TCP_TIMEOUT_S: "ABERTA" if port == 80 else "RECUSADA"), \
             patch.object(g, "probe_http_port", return_value=("NVR_DAHUA", "realm: Login to 123")), \
             patch.object(g, "rtsp_probe", return_value=("RESPONDE", "RTSP/1.0 200 OK")), \
             patch.object(g, "interception_check", return_value=set()), \
             patch.object(g, "route_source_ip", return_value="10.0.0.10"):
            result = g.verify_nvr("10.0.0.20", 80)
        self.assertEqual(result["video"], "RTSP RESPONDE — STREAM NÃO VALIDADO")
        self.assertTrue(any("NÃO VALIDA STREAM" in line.upper() or "STREAM NÃO VALIDADO" in line.upper() for line in result["lines"]))

    def test_http_9090_e_testado_mesmo_quando_tcp_nao_responde(self):
        def fake_tcp(_host, port, timeout=g.DIAG_TCP_TIMEOUT_S):
            return "SEM RESPOSTA" if port == 9090 else "RECUSADA"

        def fake_http(_host, port, tls=None):
            if port == 9090:
                return ("NVR_DAHUA", "realm: Login to SERIAL-TESTE")
            return ("SEM_HTTP", "sem resposta")

        with patch.object(g, "tcp_port_open", side_effect=fake_tcp), \
             patch.object(g, "probe_http_port", side_effect=fake_http) as http_mock, \
             patch.object(g, "rtsp_probe", return_value=("SEM RESPOSTA", "")), \
             patch.object(g, "interception_check", return_value=set()), \
             patch.object(g, "route_source_ip", return_value="10.0.0.10"):
            result = g.verify_nvr("10.0.0.20", 80)

        http_mock.assert_any_call("10.0.0.20", 9090)
        self.assertIn(9090, result["nvr_ports"])
        self.assertEqual(result["verdict"], "NVR CONFIRMADO NA PORTA DO MONITORAMENTO (9090)")
        self.assertTrue(any("9090" in line and "HTTP RESPONDE" in line for line in result["lines"]))



if __name__ == "__main__":
    unittest.main()