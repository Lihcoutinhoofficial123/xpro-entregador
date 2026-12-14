"""v18 — trial travado na v17: /servers 403 em todas as bases.

Causa: instalação nova apagou a base guardada e a primeira chamada
do trial era list_servers — provar a base por um recurso sem
permissão condenava a entrega com a sessão boa. Correção: base se
prova sempre por /resellers (rota provada no aparelho, v12), fica
guardada e reusada; recurso 403 na base provada tenta outros
nomes de rota; anti-duplicado do cliente com marcador.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.sigma import SigmaClient
from entregador.state import State


class Resp:
    def __init__(self, status, text="", data=None):
        self.status_code, self.text, self._data = status, text, data

    def json(self):
        if self._data is None:
            raise ValueError("sem json")
        return self._data


class Cookies(dict):
    pass


class PanelV17Fake:
    """Painel como no log real: /servers 403, /resellers OK."""

    def __init__(self):
        self.cookies = Cookies()
        self.calls = []
        self.customers = []

    def get(self, url, headers=None, timeout=None):
        if url.endswith("starcontrole.top/"):
            return Resp(200, "<html>sem bundle legível</html>")
        return self.request("GET", url, headers=headers)

    def request(self, method, url, json=None, headers=None,
                timeout=None):
        self.calls.append((method, url, json))
        if url.endswith("/api/resellers") and method == "GET":
            return Resp(200, data={"data": [
                {"id": 7, "username": "revendedor", "credits": 5}]})
        if "/servers" in url:
            return Resp(403, data={"message": "forbidden"})
        if url.endswith("/api/server") and method == "GET":
            return Resp(200, data={"data": [
                {"id": 3, "name": "STAR PLAY - IPTV"}]})
        if url.endswith("/api/packages") and method == "GET":
            return Resp(200, data={"data": [
                {"id": 11, "name": "TESTE 2 HORAS PACOTE COMPLETO"},
                {"id": 12, "name": "PACOTE COMPLETO 3 TELAS 1 MES"}]})
        if url.endswith("/api/customers") and method == "GET":
            return Resp(200, data={"data": self.customers})
        if url.endswith("/api/customers") and method == "POST":
            row = {"id": 99, "username": "teste1abc",
                   "password": "abc123", "name": json.get("name"),
                   "email": json.get("email")}
            self.customers.append(row)
            return Resp(201, data={"data": row})
        return Resp(403, data={"message": "forbidden"})


def client(session, **kw):
    c = SigmaClient(email="revendedor@exemplo.com", password="x",
                    token="sessao", session=session, **kw)
    c.logged_in = True
    return c


ORDER = {"id": "227cc5fe-958a-4bb3-ac96-d8c4a7833f90",
         "product": "trial", "plan": "trial", "username": "Teste 1",
         "name": "Teste 1", "email": "revendedor@exemplo.com",
         "phone": "5566999990000"}


class TestTrialRoute(unittest.TestCase):
    def test_base_prova_por_resellers_nao_por_servers(self):
        s = PanelV17Fake()
        bases = []
        c = client(s, on_base=bases.append)
        servers = c.list_servers()
        self.assertEqual(servers[0]["name"], "STAR PLAY - IPTV")
        self.assertEqual(c.base, "/api")
        self.assertEqual(bases, ["/api"])  # guardada pra reusar
        gets = [u for m, u, _ in s.calls if m == "GET"]
        self.assertLess(gets.index(
            "https://starcontrole.top/api/resellers"),
            min(i for i, u in enumerate(gets) if "server" in u))

    def test_trial_entrega_sem_duplicar_no_retry(self):
        s = PanelV17Fake()
        state = State(Path(tempfile.mkdtemp()) / "t.db")

        class LojinhaFake:
            def pending(self):
                return []

        engine = Engine(state, client(s), LojinhaFake())
        result = engine.deliver_customer(dict(ORDER), trial=True)
        self.assertEqual(result["user"], "teste1abc")
        again = engine.deliver_customer(dict(ORDER), trial=True)
        self.assertEqual(again["user"], "teste1abc")
        posts = [u for m, u, _ in s.calls if m == "POST"]
        self.assertEqual(len(posts), 1)  # um cliente só

    def test_marcador_sem_resultado_reaproveita_da_lista(self):
        s = PanelV17Fake()
        s.customers.append(
            {"id": 50, "username": "jaexiste", "password": "pw1",
             "name": "Teste 1", "email": "revendedor@exemplo.com"})
        state = State(Path(tempfile.mkdtemp()) / "t.db")
        state.set('cliente-criando:' + ORDER['id'], '9999999999')

        class LojinhaFake:
            def pending(self):
                return []

        engine = Engine(state, client(s), LojinhaFake())
        result = engine.deliver_customer(dict(ORDER), trial=True)
        self.assertEqual(result["user"], "jaexiste")
        posts = [u for m, u, _ in s.calls if m == "POST"]
        self.assertEqual(posts, [])

    def test_extract_routes_relativa_sem_barra(self):
        routes = SigmaClient.extract_routes(
            'axios.get("customers/${id}");fetch("/api/servers")')
        self.assertIn("/customers/{id}", routes)
        self.assertIn("/api/servers", routes)


if __name__ == "__main__":
    unittest.main()
