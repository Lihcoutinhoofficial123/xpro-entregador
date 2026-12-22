"""v31 — 400 real do painel (2026-12-14 20:25, v30 no aparelho):
POST /api/resellers com role="Revenda" -> 400 "Você não tem
permissão para criar um revenda com essa permissão". "Revenda"
é o rótulo da tela; a API guarda outro valor (linha da lista:
role + role_label). A criação nova pela API nunca tinha
passado — a prova das 09:58 reaproveitou revenda existente.
Agora o valor se aprende da lista do próprio painel e, se
recusar, troca pra próxima representação conhecida na mesma
tentativa. Valor novo não se chuta.
"""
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

MSG400 = ('Painel POST /api/resellers -> 400: {"message":'
          '"Você não tem permissão para criar um revenda '
          'com essa permissão"}')


class FakeSigma(SigmaClient):
    """Réplica: lista traz role real + rótulo; POST só aceita
    o valor real, rótulo toma o 400 exato do painel."""

    def __init__(self, rows=None, aceita="RESELLER"):
        super().__init__()
        self.posts = []
        self.row = None
        self.aceita = aceita
        self.rows = rows if rows is not None else [
            {"id": 1, "username": "revendaantiga", "credits": 5,
             "role": "RESELLER", "role_label": "Revenda"},
            {"id": 2, "username": "masterantigo", "credits": 90,
             "role": "MASTER", "role_label": "Revenda Master"},
        ]

    def list_resellers(self):
        return [dict(r) for r in self.rows] + \
            ([dict(self.row)] if self.row else [])

    def call(self, method, path, body=None):
        self.posts.append((method, path, dict(body or {})))
        if method == "POST" and path == "/resellers":
            if (body or {}).get("role") != self.aceita:
                raise DeliveryError("api", MSG400, status=400)
            self.row = {"id": 7, "username": body["username"],
                        "credits": body["credits"],
                        "role": body["role"],
                        "role_label": "Revenda"}
            return {"data": dict(self.row)}
        raise AssertionError(f"chamada inesperada {method} {path}")

    def find_reseller(self, username):
        for r in self.list_resellers():
            if r["username"] == username:
                return r
        return None

    def remove_credits(self, rid, credits, **kw):
        self.row["credits"] -= credits
        return {"ok": True}


class TestV31(unittest.TestCase):
    def test_aprende_valor_real_da_lista(self):
        sigma = FakeSigma()
        created = sigma.create_reseller(
            {"username": "eu3419", "password": "Star1234",
             "role": "Revenda", "credits": 10})
        self.assertEqual(created["data"]["username"], "eu3419")
        # v43: provado reseller primeiro; aprendido é reserva.
        self.assertEqual([p[2]["role"] for p in sigma.posts],
                         ["reseller", "Reseller", "Revenda",
                          "RESELLER"])

    def test_400_troca_representacao_conhecida(self):
        # Lista com dois valores pro mesmo rótulo: o primeiro
        # toma o 400 real, o segundo (conhecido) entra.
        rows = [
            {"id": 1, "username": "a", "credits": 5,
             "role": "OLD_RESELLER", "role_label": "Revenda"},
            {"id": 2, "username": "b", "credits": 5,
             "role": "RESELLER", "role_label": "Revenda"},
        ]
        sigma = FakeSigma(rows=rows)
        created = sigma.create_reseller(
            {"username": "eu3419", "password": "Star1234",
             "role": "Revenda", "credits": 10})
        self.assertEqual(created["data"]["role"], "RESELLER")
        roles = [p[2]["role"] for p in sigma.posts]
        self.assertEqual(roles, ["reseller", "Reseller",
                                 "Revenda", "OLD_RESELLER",
                                 "RESELLER"])

    def test_sem_valor_conhecido_para_sem_chutar(self):
        # Lista vazia: só o rótulo é conhecido; recusado, para.
        sigma = FakeSigma(rows=[])
        with self.assertRaises(DeliveryError) as ctx:
            sigma.create_reseller(
                {"username": "eu3419", "password": "Star1234",
                 "role": "Revenda", "credits": 10})
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual([p[2]["role"] for p in sigma.posts],
                         ["reseller", "Reseller", "Revenda"])

    def test_master_so_acima_de_50(self):
        # Alvo Master aprende o valor do rótulo Master, nunca
        # o de Revenda (regra do Willian intacta).
        sigma = FakeSigma(aceita="MASTER")
        created = sigma.create_reseller(
            {"username": "masterx1", "password": "Star1234",
             "role": "Revenda Master", "credits": 60})
        self.assertEqual(created["data"]["role"], "MASTER")
        self.assertEqual(sigma.posts[-1][2]["role"], "MASTER")

    def test_pre1_da_fila_entrega_sozinho(self):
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

        ORDER = {"id": "3f419654", "product": "revenda",
                 "plan": "pre1", "username": "eu",
                 "email": "compradora@exemplo.com",
                 "phone": "6699"}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = State(Path(tmp.name) / "s.db")
        http = FakeHttp()
        sigma = FakeSigma()
        eng = Engine(state, sigma, Lojinha("s", http))
        self.assertEqual(eng.run_once(), 1)
        self.assertEqual(sigma.row["credits"], 5)
        self.assertEqual(sigma.row["role"], "RESELLER")
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        self.assertTrue(fulfill["emailBuyer"])


if __name__ == "__main__":
    unittest.main()
