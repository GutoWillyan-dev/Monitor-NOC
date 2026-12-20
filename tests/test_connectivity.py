"""Testes do Monitor NOC que não dependem de Windows nem de rede externa.

Execute a partir da raiz do repositório:
    python -m unittest discover -s tests
"""
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()