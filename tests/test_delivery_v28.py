"""v28 — gabarito real do botão Copiar (Willian 2026-12-14
19:25): bloco montado fiel, códigos fixos de parceiro, datas
locais, log automático pós-entrega (o da v27 nunca chegou ao
coletor: envio era só manual)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.lojinha import Lojinha
from entregador.rules import block_is_complete, format_customer_block
from entregador.sigma import SigmaClient
from entregador.state import State

ROW = {"id": 9, "username": "teste123", "password": "Star1234",
       "connections": 1, "server_name": "STAR PLAY - IPTV",
       "package_name": "2HR - TESTE COMPLETO",
       "created_at": "2026-12-14T23:19:00Z",
       "expires_at": "2026-12-15T01:19:00Z",
       "m3u": "http://vokis.online/get.php?username=teste123"
              "&password=Star1234&type=m3u_plus&output=ts",
       "renew_url": "https://starcontrole.top/#/checkout/x/y"}


class TestV28(unittest.TestCase):
    def test_montado_fiel_ao_gabarito(self):
        full = format_customer_block(dict(ROW), trial=True)
        self.assertTrue(block_is_complete(full))
        self.assertGreater(len(full), 4000)
        for bit in ("CÓDIGO: 765", "CÓDIGO: starplay",
                    "CÓDIGO: 82221825", "CÓDIGO: star10",
                    "Cód downloader: 5682045", "Cód Ntdow: 28471",
                    "DNS V3", "PLAY STORE", "APPLE STORE",
                    "M3U Completo", "M3U Curto", "SSIPTV",
                    "GERENCIAR PLANO/PAGAMENTOS",
                    "INFORMAÇÕES DA CONTA"):
            self.assertIn(bit, full)
        # Datas UTC da linha viram hora local (-04).
        self.assertIn("Criado em: 14/12/2026 às 19:19", full)
        self.assertIn("Vencimento: 14/12/2026 às 21:19", full)

    def test_resumido_nao_passa_no_gabarito(self):
        resumido = ("🚀 BEM-VINDO À STARPLAY\n"
                    "👤 Usuário: teste123\n🔑 Senha: Star1234\n"
                    "📱 APLICATIVOS PARCEIROS\n• Quick Player\n")
        self.assertFalse(block_is_complete(resumido))

    def test_log_automatico_apos_entrega(self):
        class FakeSigma(SigmaClient):
            def list_servers(self):
                return [{"id": 1, "name": "STAR PLAY - IPTV"}]

            def list_packages(self, server, require=None):
                return [{"id": 43,
                         "name": "2HR - TESTE COMPLETO"}]

            def create_customer(self, body):
                return {"data": dict(ROW)}

            def customer_details(self, row):
                return row

        class FakeHttp:
            def __init__(self):
                self.posts = []

            def get(self, url, headers=None, timeout=None):
                data = ({"pending": [ORDER]} if url.endswith(
                    "/api/pending") else {"status": "FULFILLED"})
                return type("R", (), {
                    "raise_for_status": lambda s: None,
                    "json": lambda s: data})()

            def post(self, url, json=None, headers=None,
                     timeout=None):
                self.posts.append((url, json))
                return type("R", (), {
                    "raise_for_status": lambda s: None})()

        ORDER = {"id": "o1", "product": "trial", "plan": "2h",
                 "name": "Teste", "email": "a@b.com",
                 "phone": "6699"}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        http = FakeHttp()
        eng = Engine(State(Path(tmp.name) / "s.db"),
                     FakeSigma(), Lojinha("s", http))
        self.assertEqual(eng.run_once(), 1)
        urls = [u for u, _b in http.posts]
        self.assertTrue(any("/fulfill/" in u for u in urls))
        self.assertTrue(any(u.endswith("/api/entregador/log")
                            for u in urls))
        full = next(b["full"] for u, b in http.posts
                    if "/fulfill/" in u)
        self.assertTrue(block_is_complete(full))


if __name__ == "__main__":
    unittest.main()
