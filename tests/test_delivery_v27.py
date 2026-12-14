"""v27 — bloco resumido rejeitado pelo Willian (2026-12-14
18:48 + print): a caixa de sucesso do painel tem o texto do
botão Copiar com aplicativos parceiros (Cód downloader, Cód
Ntdow, link apk de cada um), M3U completo/curto/HLS/SSIPTV,
renovação e informações da conta. Esse texto vai verbatim.

Causa provável do resumido: GET de detalhes devolve objeto
único e a validação de formato só aceitava lista — a rota era
rejeitada mesmo com 200 e a entrega caía no bloco montado."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.lojinha import Lojinha
from entregador.rules import (format_customer_block,
                              partner_apps_from, verbatim_block)
from entregador.sigma import SigmaClient
from entregador.state import State
from entregador.transport import PanelResponse

BLOCK = (
    "🚀 BEM-VINDO À STARPLAY 🚀\n"
    "🌐 INFORMAÇÕES DE ACESSO\n"
    "👤 Usuário: teste123\n🔑 Senha: Star1234\n"
    "📱 APLICATIVOS PARCEIROS\n"
    "STAR TIVIMATE — Cód downloader: 111111 — Cód Ntdow: 222 "
    "— apk: https://exemplo.invalid/tivimate.apk\n"
    "STAR FLIX — Cód downloader: 333333 — Cód Ntdow: 444 "
    "— apk: https://exemplo.invalid/flix.apk\n"
    + "linha do painel\n" * 30
    + "🔗 LINKS DE REPRODUÇÃO\nM3U completo: x\nM3U curto: y\n"
      "HLS: z\nSSIPTV: w\n"
      "💳 GERENCIAR PLANO/PAGAMENTOS\nrenovação: link\n"
      "📅 INFORMAÇÕES DA CONTA\nConexões: 1\n"
      "⚡ STAR PLAY — SUA TV COMPLETA! ⚡")

ROW = {"id": 9, "username": "teste123", "password": "Star1234",
       "name": "Teste", "email": "a@b.com", "connections": 1,
       "server_name": "STAR PLAY - IPTV",
       "package_name": "2HR - TESTE COMPLETO",
       "expires_at": "2026-12-14T19:17:00",
       "m3u": "http://stappbr.top:8080/get.php?u=teste123"}


class TestV27(unittest.TestCase):
    def test_shape_aceita_objeto_unico(self):
        sigma = SigmaClient()
        self.assertTrue(sigma._shape_ok(
            "/customers/9", {"data": dict(ROW)}))
        self.assertTrue(sigma._shape_ok(
            "/customers/9/details",
            {"data": {**ROW, "details": BLOCK}}))
        self.assertFalse(sigma._shape_ok(
            "/customers/9", {"message": "not found"}))

    def test_verbatim_maior_vence_e_assinatura_antiga(self):
        curto = ("Detalhes do Cliente\nUsuário: teste123\n"
                 + "x\n" * 200)
        row = {**ROW, "a": curto, "b": {"message": BLOCK}}
        self.assertEqual(verbatim_block(row), BLOCK)
        self.assertEqual(format_customer_block(row), BLOCK)

    def test_apps_estruturados_com_codigo(self):
        row = {**ROW, "partner_apps": [
            {"name": "STAR TIVIMATE", "code": "111111",
             "url": "https://exemplo.invalid/t.apk"},
            {"name": "SemCodigo"},
            {"name": "STAR FLIX", "password": "segredo-app"}]}
        apps = partner_apps_from(row)
        self.assertEqual([a["name"] for a in apps],
                         ["STAR TIVIMATE", "STAR FLIX"])
        full = format_customer_block(row)
        self.assertIn("STAR TIVIMATE: 111111", full)
        self.assertIn("STAR FLIX: segredo-app", full)
        self.assertNotIn("• Quick Player", full)

    def test_detalhes_mapa_bundle_e_log_sem_senha(self):
        logs = []
        calls = []

        def transport(method, url, body=None, headers=None,
                      cookies=None, timeout=30):
            calls.append(url)
            if url.endswith("/assets/app.js"):
                return PanelResponse(
                    200, 'a="/api/customers/${id}/details";'
                         'b="/api/resellers"')
            if url.endswith("/"):
                return PanelResponse(
                    200, '<script src="/assets/app.js"></script>')
            if "/api/customers/9/details" in url:
                import json
                return PanelResponse(200, json.dumps(
                    {"data": {**ROW, "details": BLOCK}}))
            if "/api/resellers" in url:
                import json
                return PanelResponse(200, json.dumps(
                    {"data": [{"id": 1, "username": "rev"}]}))
            return PanelResponse(404, '{"message":"not found"}')

        sigma = SigmaClient(token="T" * 40,
                            transport=transport,
                            on_diag=logs.append)
        sigma.logged_in = True
        sigma._auth_proved = True
        sigma.base = "/api"
        row = sigma.customer_details(dict(ROW))
        self.assertEqual(verbatim_block(row), BLOCK)
        joined = "\n".join(logs)
        self.assertIn("bloco_verbatim=sim", joined)
        self.assertNotIn("Star1234", joined)

    def test_saved_resumido_recaça_sem_duplicar(self):
        class FakeSigma(SigmaClient):
            def __init__(self):
                super().__init__()
                self.created = []

            def list_customers(self):
                return [{**ROW, "details": BLOCK}]

            def customer_details(self, row):
                return row

            def create_customer(self, body):
                self.created.append(body)
                return {"data": dict(ROW)}

        class FakeHttp:
            def get(self, url, headers=None, timeout=None):
                return type("R", (), {
                    "raise_for_status": lambda s: None,
                    "json": lambda s: {"pending": []}})()

            def post(self, url, json=None, headers=None,
                     timeout=None):
                return type("R", (), {
                    "raise_for_status": lambda s: None})()

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = State(Path(tmp.name) / "s.db")
        sigma = FakeSigma()
        eng = Engine(state, sigma, Lojinha("s", FakeHttp()))
        order = {"id": "o-trial", "product": "trial",
                 "plan": "2h", "name": "Teste",
                 "email": "a@b.com", "phone": "6699"}
        state.set_json("cliente-result:o-trial", {
            "server": "http://stappbr.top:8080",
            "user": "teste123", "pass": "Star1234",
            "full": "🚀 BEM-VINDO À STARPLAY\n"
                    "📱 APLICATIVOS PARCEIROS\n• Quick Player\n"})
        r = eng.deliver_customer(order, trial=True)
        self.assertEqual(r["full"], BLOCK)
        self.assertEqual(sigma.created, [])


if __name__ == "__main__":
    unittest.main()
