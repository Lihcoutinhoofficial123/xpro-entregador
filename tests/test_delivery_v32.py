"""v32 — 400 real repetido (2026-12-14 20:40, v31 no
aparelho): POST /api/resellers -> 400 "Você não tem permissão
para criar um revenda com essa permissão" e NENHUM valor
aprendido no log. A v31 só aprendia de linhas com role_label;
a lista real não traz esse campo. Agora o log registra os
campos de permissão vistos (sanitizado) e o valor se aprende
de qualquer campo da linha, do detalhe, das opções do
formulário no bundle ou das rotas de opções do mapa. Só valor
que o painel mostra — nunca chute.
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
    """Réplica anonimizada: lista SEM role_label (como a real
    se comportou), POST só aceita o valor interno."""

    def __init__(self, rows=None, aceita=7, detail=None,
                 bundle="", routes=None, options=None):
        super().__init__()
        self.posts = []
        self.gets = []
        self.diag = []
        self.on_diag = self.diag.append
        self.row = None
        self.aceita = aceita
        self.detail = detail
        self.options = options
        if bundle:
            self._bundle_texts = [bundle]
            self._discovered = True
        if routes is not None:
            self._routes = routes
            self._discovered = True
        self.rows = rows if rows is not None else [
            {"id": 11, "username": "revendaum", "credits": 5,
             "email": "um@exemplo.com",
             "permission": {"id": 7, "name": "Revenda"},
             "master_reseller_id": 99, "country": "BR"},
            {"id": 12, "username": "revendadois", "credits": 8,
             "email": "dois@exemplo.com",
             "permission": {"id": 7, "name": "Revenda"},
             "master_reseller_id": 99, "country": "BR"},
            {"id": 13, "username": "masterum", "credits": 90,
             "permission": {"id": 8, "name": "Revenda Master"},
             "master_reseller_id": 99, "country": "BR"},
        ]

    def list_resellers(self):
        rows = [dict(r) for r in self.rows] + \
            ([dict(self.row)] if self.row else [])
        self._last_resellers = rows
        return rows

    def call(self, method, path, body=None):
        if method == "GET":
            self.gets.append(path)
            if path.startswith("/resellers/") and self.detail:
                return self.detail
            if self.options is not None and \
                    path in ("/roles/options", "/permissions"):
                return self.options
            raise DeliveryError("api", "404", status=404)
        self.posts.append((method, path, dict(body or {})))
        if method == "POST" and path == "/resellers":
            if (body or {}).get("role") != self.aceita:
                raise DeliveryError("api", MSG400, status=400)
            self.row = {"id": 21, "username": body["username"],
                        "credits": body["credits"],
                        "permission": {"id": body["role"],
                                       "name": "Revenda"}}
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


BODY = {"username": "eu3419", "password": "Star1234",
        "role": "Revenda", "credits": 10}


class TestV32(unittest.TestCase):
    def test_aprende_de_permission_aninhado_sem_role_label(self):
        sigma = FakeSigma()
        created = sigma.create_reseller(dict(BODY))
        self.assertEqual(created["data"]["username"], "eu3419")
        self.assertEqual([p[2]["role"] for p in sigma.posts],
                         ["reseller", "Reseller", "Revenda", 7])
        post = sigma.posts[-1][2]
        self.assertEqual(post["role"], 7)
        # Formulário: Revenda Master já preenchido + país,
        # valores das revendas existentes.
        self.assertEqual(post["master_reseller_id"], 99)
        self.assertEqual(post["country"], "BR")
        log = "\n".join(sigma.diag)
        self.assertIn("Campos de permissão em lista", log)
        self.assertIn("permission.id=7", log)
        self.assertIn("aprendida", log)
        # Log sanitizado: sem e-mail/username/id do master.
        self.assertNotIn("exemplo.com", log)
        self.assertNotIn("revendaum", log)
        self.assertNotIn("master_reseller_id=99", log)

    def test_aprende_do_detalhe_quando_lista_so_tem_rotulo(self):
        rows = [{"id": 11, "username": "revendaum",
                 "credits": 5, "role": "Revenda"}]
        sigma = FakeSigma(
            rows=rows, aceita=3,
            detail={"data": {"id": 11, "username": "revendaum",
                             "role_id": 3,
                             "role_name": "Revenda"}})
        created = sigma.create_reseller(dict(BODY))
        self.assertEqual(created["data"]["username"], "eu3419")
        self.assertEqual(sigma.posts[-1][2]["role"], 3)
        self.assertIn("/resellers/11", sigma.gets)
        self.assertIn("detalhe", "\n".join(sigma.diag))

    def test_aprende_das_opcoes_do_bundle(self):
        rows = [{"id": 11, "username": "revendaum",
                 "credits": 5, "role": "Revenda"}]
        bundle = ('var x=[{value:"master",label:"Revenda Master"},'
                  '{value:"reseller",label:"Revenda"}];'
                  'fetch("/api/resellers")')
        sigma = FakeSigma(rows=rows, aceita="reseller",
                          bundle=bundle)
        created = sigma.create_reseller(dict(BODY))
        self.assertEqual(created["data"]["username"], "eu3419")
        self.assertEqual(sigma.posts[0][2]["role"], "reseller")

    def test_aprende_da_rota_de_opcoes_do_mapa(self):
        rows = [{"id": 11, "username": "revendaum",
                 "credits": 5, "role": "Revenda"}]
        sigma = FakeSigma(
            rows=rows, aceita=5,
            routes=["/api/roles/options", "/api/resellers"],
            options=[{"value": 5, "label": "Revenda"},
                     {"value": 6, "label": "Revenda Master"}])
        sigma.base = "/api"  # base provada no aparelho
        created = sigma.create_reseller(dict(BODY))
        self.assertEqual(created["data"]["username"], "eu3419")
        self.assertEqual(sigma.posts[-1][2]["role"], 5)

    def test_sem_valor_conhecido_loga_campos_e_nao_chuta(self):
        rows = [{"id": 11, "username": "revendaum",
                 "credits": 5, "role": "Revenda",
                 "type": "algumacoisa"}]
        sigma = FakeSigma(rows=rows, aceita="nunca")
        with self.assertRaises(DeliveryError) as ctx:
            sigma.create_reseller(dict(BODY))
        self.assertEqual(ctx.exception.status, 400)
        # v43: ordem provada/remota, nada além dela inventado.
        self.assertEqual([p[2]["role"] for p in sigma.posts],
                         ["reseller", "Reseller", "Revenda"])
        log = "\n".join(sigma.diag)
        self.assertIn("role=Revenda", log)
        self.assertIn("ordem v43", log)

    def test_master_aprende_valor_dele(self):
        sigma = FakeSigma(aceita=8)
        created = sigma.create_reseller(
            {"username": "masterx1", "password": "Star1234",
             "role": "Revenda Master", "credits": 60})
        self.assertEqual(sigma.posts[-1][2]["role"], 8)
        self.assertEqual(created["data"]["username"], "masterx1")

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
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        self.assertTrue(fulfill["emailBuyer"])


if __name__ == "__main__":
    unittest.main()
