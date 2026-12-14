"""v25 — conferência real pedido 3fd4bdd6: full JSON cru sem
aplicativos, connections=1, server=painel. Trial = 1 conexão
(ordem do Willian), lista paga = 3 conferidas."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.errors import DeliveryError
from entregador.lojinha import Lojinha
from entregador.rules import format_customer_block, verbatim_block
from entregador.sigma import SigmaClient
from entregador.state import State

ROW = {"id": 9, "username": "teste123", "password": "Star1234",
       "name": "Teste", "email": "a@b.com", "connections": 1,
       "server_name": "STAR PLAY - IPTV",
       "package_name": "🟠 2HR - TESTE COMPLETO ⏳",
       "expires_at": "2026-12-14T19:17:00",
       "m3u": "http://stappbr.top:8080/get.php?username=teste123",
       "m3u_short": "http://stappbr.top:8080/p/teste123",
       "renew_url": "https://starcontrole.top/#/checkout/x/y",
       "reseller": {"id": 1}, "is_mag": False, "playlist": None}


class FakeSigma(SigmaClient):
    def __init__(self, conn_after=3):
        super().__init__()
        self.conn_after, self.set_calls, self.bodies = conn_after, [], []

    def list_servers(self):
        return [{"id": 1, "name": "STAR PLAY - IPTV"}]

    def list_packages(self, server=None, require=None):
        return [{"id": 43, "name": "2HR - TESTE COMPLETO"},
                {"id": 44, "name": "1 MÊS - PACOTE COMPLETO 3 TELAS"}]

    def create_customer(self, body):
        self.bodies.append(dict(body))
        return {"data": dict(ROW)}

    def customer_details(self, row):
        return row

    def set_customer_connections(self, row, target):
        self.set_calls.append(target)
        return {**row, "connections": self.conn_after}

    def list_customers(self):
        return [{**ROW, "connections": self.conn_after}]


class FakeHttp:
    def get(self, url, headers=None, timeout=None):
        class R:
            def raise_for_status(s): pass
            def json(s): return {"pending": []}
        return R()

    def post(self, url, json=None, headers=None, timeout=None):
        class R:
            def raise_for_status(s): pass
        return R()


class TestV25(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "s.db")

    def tearDown(self):
        self.tmp.cleanup()

    def eng(self, sigma):
        return Engine(self.state, sigma, Lojinha("s", FakeHttp()))

    def order(self, product="trial", plan="2h"):
        return {"id": f"o-{product}", "product": product,
                "plan": plan, "name": "Teste",
                "email": "a@b.com", "phone": "6699"}

    def test_trial_1_conexao_bloco_bonitinho(self):
        sigma = FakeSigma()
        r = self.eng(sigma).deliver_customer(
            self.order(), trial=True)
        self.assertEqual(sigma.bodies[0]["connections"], 1)
        self.assertEqual(sigma.set_calls, [])
        self.assertEqual(r["server"], "http://stappbr.top:8080")
        full = r["full"]
        self.assertFalse(full.lstrip().startswith("{"))
        for bit in ("BEM-VINDO À STARPLAY", "STAR PLAY - IPTV",
                    "teste123", "Star1234", "14/12/2026 às 19:17",
                    "Conexões: 1", "APLICATIVOS PARCEIROS",
                    "Quick Player", "IBO Smarters", "M3U Completo",
                    "M3U Curto", "82221825", "Cód Ntdow",
                    "⚡ STAR PLAY — SUA TV COMPLETA! ⚡"):
            self.assertIn(bit, full)
        for junk in ("reseller", "is_mag", "playlist"):
            self.assertNotIn(junk, full)

    def test_lista_paga_ajusta_e_confere_3(self):
        sigma = FakeSigma(conn_after=3)
        r = self.eng(sigma).deliver_customer(
            self.order("app", "1"), trial=False)
        self.assertEqual(sigma.bodies[0]["connections"], 3)
        self.assertEqual(sigma.set_calls, [3])
        self.assertIn("Conexões: 3", r["full"])

    def test_lista_sem_3_nao_entrega(self):
        sigma = FakeSigma(conn_after=1)
        with self.assertRaises(DeliveryError):
            self.eng(sigma).deliver_customer(
                self.order("app", "1"), trial=False)

    def test_verbatim_do_painel_vence(self):
        block = ("🚀 BEM-VINDO À STARPLAY 🚀\n" + "linha\n" * 80
                 + "🌐 INFORMAÇÕES DE ACESSO\n"
                   "👤 Usuário: teste123\n📱 APLICATIVOS\n"
                   "SSIPTV: código real\n"
                   "⚡ STAR PLAY — SUA TV COMPLETA! ⚡")
        row = {**ROW, "details": {"message": block}}
        self.assertEqual(verbatim_block(row), block)
        # v28: verbatim incompleto (sem gabarito) não vence o
        # montado completo com códigos fixos de parceiro.
        from entregador.rules import block_is_complete
        self.assertTrue(block_is_complete(
            format_customer_block(row)))

    def test_saved_json_cru_nao_reentrega(self):
        sigma = FakeSigma()
        sigma.list_customers = lambda: [dict(ROW)]
        order = self.order()
        self.state.set_json(f"cliente-result:{order['id']}",
                            {"server": "https://starcontrole.top",
                             "user": "teste123", "pass": "Star1234",
                             "full": '{"username": "teste123"}'})
        r = self.eng(sigma).deliver_customer(order, trial=True)
        self.assertFalse(r["full"].lstrip().startswith("{"))
        self.assertEqual(sigma.bodies, [])


if __name__ == "__main__":
    unittest.main()
