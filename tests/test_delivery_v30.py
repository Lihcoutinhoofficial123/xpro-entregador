"""v30 — notificação de erro no aparelho era da v28: a v29
instalada consultava a fila mas nunca tentava, porque herdou a
pausa de tentativas do erro anterior. E o 422 real do painel
vem SÓ com mensagem ("É obrigatória a indicação de um valor
para o campo status."), sem dicionário `errors` — a adaptação
da v29 não dispararia pro próximo campo. Agora: versão nova
zera a pausa, formulário completo vai de uma vez e qualquer
422 de campo conhecido (mensagem ou errors) completa/reenvia.
"""
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador import __version__
from entregador.engine import Engine
from entregador.errors import DeliveryError
from entregador.lojinha import Lojinha
from entregador.sigma import SigmaClient, fields_from_422
from entregador.state import State


def msg422(field):
    """422 igual ao real: só mensagem, sem errors."""
    return DeliveryError(
        "api",
        "Painel POST /api/resellers -> 422: "
        '{"message":"É obrigatória a indicação de um valor '
        f'para o campo {field}."}}',
        status=422, errors={})


class FakeSigma(SigmaClient):
    """Réplica: exige campos um a um, só com mensagem."""

    def __init__(self, exigidos=("telegram", "servers")):
        super().__init__()
        self.posts = []
        self.row = None
        self.exigidos = exigidos

    def call(self, method, path, body=None):
        self.posts.append((method, path, dict(body or {})))
        if method == "POST" and path == "/resellers":
            for campo in self.exigidos:
                if campo not in (body or {}):
                    raise msg422(campo)
            if not (body or {}).get("status"):
                raise msg422("status")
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


class TestV30(unittest.TestCase):
    def test_campo_sai_da_mensagem_422(self):
        self.assertEqual(fields_from_422(msg422("status")),
                         ["status"])
        en = DeliveryError("api", "username field is required",
                           status=422)
        self.assertIn("username", fields_from_422(en))

    def test_formulario_completo_e_adapta_mensagem(self):
        sigma = FakeSigma()
        created = sigma.create_reseller(
            {"username": "eu3419", "password": "Star1234"})
        self.assertEqual(created["data"]["username"], "eu3419")
        primeiro = sigma.posts[0][2]
        # Formulário completo já na primeira tentativa.
        for campo in ("status", "password_confirmation",
                      "force_password_change", "role", "credits",
                      "name", "email", "whatsapp", "telegram",
                      "servers", "membership_active",
                      "disable_after_days_without_recharge",
                      "note"):
            self.assertIn(campo, primeiro)
        self.assertEqual(primeiro["membership_active"], "NO")
        self.assertEqual(primeiro["servers"], [])

    def test_422_mensagem_campo_extra_completa(self):
        # Representação recusada (servers [] -> espera ""):
        # troca pela alternativa conhecida e reenvia.
        class ServersTexto(FakeSigma):
            def call(self, method, path, body=None):
                if (body or {}).get("servers") == []:
                    self.posts.append((method, path, dict(body)))
                    raise msg422("servers")
                return super().call(method, path, body)

        sigma = ServersTexto(exigidos=())
        created = sigma.create_reseller(
            {"username": "eu3419", "password": "Star1234"})
        self.assertEqual(created["data"]["username"], "eu3419")
        self.assertEqual(sigma.posts[-1][2]["servers"], "")
        # Sem valor conhecido: para e loga, nunca chuta.
        sigma = FakeSigma(exigidos=("can_create_subresellers",))
        with self.assertRaises(DeliveryError):
            sigma.create_reseller(
                {"username": "eu3419", "password": "Star1234"})

    def test_versao_nova_zera_pausa_e_entrega_fila(self):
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
        # Cenário real: pausa longa herdada da versão anterior
        # + notificação com o erro velho.
        state.set("engine_version", "29.0.0")
        state.set_json("tentativas:3f419654", {
            "n": 0, "next": time.time() + 1800,
            "last": "422 status"})
        state.set_json("notif_estado", {
            "erro": True, "texto": "Erro entregando eu: 422"})
        http = FakeHttp()
        sigma = FakeSigma()
        eng = Engine(state, sigma, Lojinha("s", http))
        # Entrega sozinha ao ligar a versão nova.
        self.assertEqual(eng.run_once(), 1)
        self.assertEqual(sigma.row["credits"], 5)
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        self.assertTrue(fulfill["emailBuyer"])
        self.assertEqual(state.get("engine_version"), __version__)


if __name__ == "__main__":
    unittest.main()
