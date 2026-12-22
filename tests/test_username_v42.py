"""v42 — usuário de revenda com espaço (pedido real 2026-12-22).

Pedido username="teste 2xpro" caiu na conta anterior
xprosoftwaresuporte (mesmo WhatsApp, outro e-mail) e bloqueou
em revenda-identidade. O digitado normalizado manda:
teste2xpro, sem reaproveitar conta/cache anterior divergente.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.lojinha import Lojinha
from entregador.rules import derive_user
from entregador.state import State
from tests.test_delivery_v37 import FakeSigma

ORDER = {"id": "949018b7-abe8-4fe9-b9e2-31b2997118ee",
         "product": "revenda", "plan": "pre1",
         "username": "teste 2xpro",
         "email": "carlalizierana@gmail.com",
         "phone": "5566981552536"}
ANTERIOR = {"id": 5, "username": "xprosoftwaresuporte",
            "credits": 5, "role": "reseller",
            "email": "lihwilliannn@gmail.com",
            "whatsapp": "5566981552536"}


class TestUsernameV42(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "s.db")

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, sigma):
        return Engine(self.state, sigma, Lojinha("s"))

    def test_derive_remove_espaco_e_simbolos(self):
        self.assertEqual(derive_user(ORDER), "teste2xpro")
        self.assertEqual(
            derive_user({"username": " Téste 2 XPro! ",
                         "email": "outro@exemplo.com"}),
            "teste2xpro")

    def test_conta_anterior_mesmo_whatsapp_nao_bloqueia(self):
        sigma = FakeSigma(rows=[dict(ANTERIOR)])
        r = self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertEqual(r["u"], "teste2xpro")
        self.assertFalse(r["reused"])
        nova = next(x for x in sigma.rows
                    if x["username"] == "teste2xpro")
        self.assertEqual(nova["credits"], 5)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        self.assertIsNone(sigma.reset)

    def test_cache_divergente_nao_reaproveita(self):
        self.state.set(f"revenda-user:{ORDER['id']}",
                       "xprosoftwaresuporte")
        sigma = FakeSigma(rows=[dict(ANTERIOR)])
        r = self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertEqual(r["u"], "teste2xpro")
        self.assertFalse(r["reused"])
        self.assertEqual(len(sigma.rows), 2)
        self.assertIsNone(sigma.reset)


if __name__ == "__main__":
    unittest.main()
