"""v11 — rota de sessão do painel (sem API paga).

Prova: descobre rotas no bundle, prova a base com leitura validada,
escreve só na base provada, lista vazia chutada não prova, 401 em
tudo acusa com diagnóstico sem criar nada, revenda existente sem
senha redefine e reaproveita (pre1 saldo 5, sem duplicar).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.errors import DeliveryError
from entregador.sigma import SigmaClient
from entregador.state import State
import tempfile


class Resp:
    def __init__(self, status, text="", data=None):
        self.status_code, self.text, self._data = status, text, data

    def json(self):
        if self._data is None:
            raise ValueError("sem json")
        return self._data


class Cookies(dict):
    pass


BUNDLE = ('fetch("/api/panel/resellers");fetch("/api/panel/customers");'
          'fetch("/api/reseller-api/v1/resellers");'
          'fetch(`/api/panel/resellers/${id}/credits/remove`)')


class PanelSessionFake:
    """SPA do painel: rotas internas em /api/panel, API paga 401."""

    def __init__(self, resellers=None, bundle=BUNDLE, empty_ok=True):
        self.cookies = Cookies()
        self.resellers = resellers if resellers is not None else [
            {"id": 7, "username": "revendedor", "credits": 5,
             "role": "Revenda", "name": "teste willian",
             "email": "revendedor@exemplo.com"}]
        self.bundle, self.empty_ok = bundle, empty_ok
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        if url.endswith("starcontrole.top/"):
            return Resp(200, '<script src="/assets/app.js"></script>')
        if url.endswith("app.js"):
            return Resp(200, self.bundle)
        return self.request("GET", url, headers=headers)

    def request(self, method, url, json=None, headers=None, timeout=None):
        self.calls.append((method, url, json))
        if "/api/reseller-api/" in url:
            return Resp(401, data={"message": "unauthenticated"})
        if url.endswith("/api/resellers"):
            return Resp(200, data=[])  # rota chutada vazia: não prova
        if url.endswith("/api/panel/resellers") and method == "GET":
            return Resp(200, data={"data": self.resellers})
        if url.endswith("/api/panel/resellers") and method == "POST":
            row = {"id": 9, "username": json["username"],
                   "credits": json["credits"]}
            self.resellers.append(row)
            return Resp(201, data={"data": row})
        if "/api/panel/resellers/" in url and method in ("PUT", "PATCH"):
            # Igual ao painel real (v11 no aparelho): valida o
            # formulário inteiro, campo a campo, 422 por campo.
            json = json or {}
            for field in ("username", "role", "credits"):
                if json.get(field) in (None, ""):
                    return Resp(422, data={
                        "message": f"The {field} field is required.",
                        "errors": {field: [
                            f"The {field} field is required."]}})
            if json["credits"] < 10:
                return Resp(422, data={
                    "message": "The credits must be at least 10.",
                    "errors": {"credits": [
                        "The credits must be at least 10."]}})
            return Resp(200, data={"data": {"id": 7}})
        if url.endswith("/credits/remove"):
            self.resellers[0]["credits"] -= json["credits"]
            return Resp(200, data={"ok": True})
        return Resp(404, data={"message": "not found"})


def client(session, **kw):
    c = SigmaClient(email="revendedor@exemplo.com", password="x",
                    token="sessao-do-painel", session=session, **kw)
    c.logged_in = True
    return c


class TestSessionRoute(unittest.TestCase):
    def test_extract_routes_ignora_api_paga(self):
        routes = SigmaClient.extract_routes(BUNDLE)
        self.assertIn("/api/panel/resellers", routes)
        self.assertFalse(any("reseller-api" in r for r in routes))

    def test_base_provada_pelo_mapa_nao_pelo_chute_vazio(self):
        s = PanelSessionFake()
        diag, bases = [], []
        c = client(s, on_diag=diag.append, on_base=bases.append)
        rows = c.list_resellers()
        self.assertEqual(rows[0]["username"], "revendedor")
        self.assertEqual(c.base, "/api/panel")
        self.assertEqual(bases, ["/api/panel"])
        # v22: bases conhecidas provam antes de baixar o bundle;
        # a lista vazia chutada (/api) continua não provando.
        self.assertFalse(any(u.endswith("app.js")
                             for _m, u, _j in s.calls))

    def test_escrita_so_na_base_provada(self):
        s = PanelSessionFake(resellers=[])
        c = client(s)
        c.create_reseller({"username": "novouser", "credits": 10})
        posts = [u for m, u, _ in s.calls if m == "POST"]
        self.assertEqual(
            posts, ["https://starcontrole.top/api/panel/resellers"])

    def test_401_em_tudo_acusa_sem_criar(self):
        s = PanelSessionFake(bundle="")
        s.request = lambda *a, **k: Resp(401, data={})
        c = client(s)
        with self.assertRaises(DeliveryError) as ctx:
            c.list_resellers()
        self.assertEqual(ctx.exception.step, "api-auth")
        self.assertIn("nada foi criado", str(ctx.exception))

    def test_patch_username_required_completa_formulario(self):
        # Regressão v11: PATCH só com senha -> 422 username required.
        s = PanelSessionFake()
        c = client(s)
        c.list_resellers()  # prova a base
        c.reset_reseller_password(s.resellers[0], "Star1234")
        patches = [j for m, _u, j in s.calls if m == "PATCH"]
        self.assertTrue(patches)
        self.assertEqual(patches[0]["username"], "revendedor")
        self.assertEqual(patches[0]["password_confirmation"], "Star1234")
        final = patches[-1]
        self.assertEqual(final["role"], "Revenda")
        self.assertEqual(final["credits"], 10)  # mínimo do formulário
        self.assertEqual(s.resellers[0]["credits"], 5)  # saldo intacto

    def test_pre1_existente_sem_senha_redefine_e_entrega(self):
        s = PanelSessionFake()
        state = State(Path(tempfile.mkdtemp()) / "t.db")

        class LojinhaFake:
            def pending(self):
                return []

        engine = Engine(state, client(s), LojinhaFake())
        order = {"id": "21cacadf", "product": "revenda", "plan": "pre1",
                 "username": "teste willian",
                 "email": "revendedor@exemplo.com"}
        result = engine.deliver_reseller(order)
        self.assertEqual(result["u"], "revendedor")
        self.assertTrue(result["p"].startswith("Star"))
        self.assertTrue(result["reused"])
        posts = [u for m, u, _ in s.calls if m == "POST"]
        self.assertEqual(posts, [])  # nada criado, nada duplicado
        self.assertEqual(s.resellers[0]["credits"], 5)


if __name__ == "__main__":
    unittest.main()
