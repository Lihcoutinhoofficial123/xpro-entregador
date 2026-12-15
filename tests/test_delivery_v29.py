"""v29 — pré-pago novo barrado no 422 `status` (aparelho do
Willian 2026-12-14 19:44, e-mail da Ana): criação de revenda
não mandava status nem adaptava ao 422, então nada era criado,
nada entregue e nenhum e-mail saía (nem pro comprador, nem
aviso pro Willian). Agora status vai desde o início e campo
exigido conhecido completa na mesma tentativa."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.errors import DeliveryError
from entregador.lojinha import Lojinha
from entregador.sigma import SigmaClient
from entregador.state import State


class FakeSigma(SigmaClient):
    """Réplica do painel real: exige status (422 igual ao log)
    e depois um campo extra conhecido (telegram)."""

    def __init__(self):
        super().__init__()
        self.posts = []
        self.row = None

    def call(self, method, path, body=None):
        self.posts.append((method, path, dict(body or {})))
        if method == "POST" and path == "/resellers":
            if not (body or {}).get("status"):
                raise DeliveryError(
                    "api", "Painel POST /api/resellers -> 422: "
                    "É obrigatória a indicação de um valor para "
                    "o campo status.", status=422,
                    errors={"status": ["obrigatório"]})
            if "telegram" not in (body or {}):
                raise DeliveryError(
                    "api", "422 telegram", status=422,
                    errors={"telegram": ["obrigatório"]})
            self.row = {"id": 7, "username": body["username"],
                        "credits": body["credits"]}
            return {"data": dict(self.row)}
        raise AssertionError(f"chamada inesperada {method} {path}")

    def list_resellers(self):
        return []  # v31: sem lista, só o rótulo é conhecido

    def find_reseller(self, username):
        if self.row and self.row["username"] == username:
            return dict(self.row)
        return None

    def remove_credits(self, rid, credits, **kw):
        self.row["credits"] -= credits
        return {"ok": True}


class TestV29(unittest.TestCase):
    def test_create_reseller_manda_status_e_adapta_422(self):
        sigma = FakeSigma()
        created = sigma.create_reseller(
            {"username": "revendedor-novo", "password": "Star1234",
             "role": "Revenda", "credits": 10})
        self.assertEqual(created["data"]["username"],
                         "revendedor-novo")
        bodies = [b for _m, _p, b in sigma.posts]
        # Status + confirmação desde a primeira tentativa.
        self.assertEqual(bodies[0]["status"], "ACTIVE")
        self.assertEqual(bodies[0]["password_confirmation"],
                         "Star1234")
        # 422 do campo extra completou e reenviou.
        self.assertIn("telegram", bodies[-1])

    def test_prepago_email_qualquer_entrega_e_email_buyer(self):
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

        ORDER = {"id": "o-pre1", "product": "revenda",
                 "plan": "pre1", "username": "eu",
                 "email": "compradora@exemplo.com",
                 "phone": "6699"}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        http = FakeHttp()
        sigma = FakeSigma()
        eng = Engine(State(Path(tmp.name) / "s.db"),
                     sigma, Lojinha("s", http))
        self.assertEqual(eng.run_once(), 1)
        # Saldo final exatamente 5 (criou 10, removeu 5).
        self.assertEqual(sigma.row["credits"], 5)
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        # emailBuyer: lojinha manda o acesso pro e-mail do
        # pedido, qualquer que seja.
        self.assertTrue(fulfill["emailBuyer"])
        # "eu" (2 letras) completou com números até 6.
        self.assertEqual(fulfill["u"], "eu1123")


if __name__ == "__main__":
    unittest.main()
