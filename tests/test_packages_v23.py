"""v23 — log real v22: WebView passou da Cloudflare, /api provada
por /resellers, /server entregou, mas packages/package/plans
recusaram e a última base ("") devolveu HTML da SPA:
"Painel GET /plans sem JSON". Correções: base provada é a única,
leitura sem JSON registra status/corpo e segue pro próximo nome,
sinônimos do mapa (bouquets etc.), pacotes aninhados/server_id,
criação adaptando ao 422.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.sigma import SigmaClient
from entregador.state import State
from test_trial_route import ORDER, Resp, client


class PanelV22Fake:
    """Como no aparelho: /api/packages 403, /api/package 404,
    /api/plans 200 HTML da SPA, rota real é /api/bouquets."""

    def __init__(self):
        self.cookies = {}
        self.calls = []
        self.customers = []
        self.create_bodies = []

    def get(self, url, headers=None, timeout=None):
        if url.endswith("starcontrole.top/"):
            return Resp(200, '<script src="/assets/app.js"></script>')
        if url.endswith("/assets/app.js"):
            # Mapa real v22: sem rota de pacotes legível.
            return Resp(200, 'y="/MutationObserver";'
                             'z.get("/api/customers")')
        return self.request("GET", url, headers=headers)

    def request(self, method, url, json=None, headers=None,
                timeout=None):
        self.calls.append((method, url, json))
        path = url.split("starcontrole.top", 1)[-1]
        if method == "GET" and path == "/api/resellers":
            return Resp(200, data={"data": [
                {"id": 7, "username": "revendedor", "credits": 5}]})
        if method == "GET" and path == "/api/servers":
            return Resp(403, data={"message": "Forbidden"})
        if method == "GET" and path == "/api/server":
            return Resp(200, data={"data": [
                {"id": 3, "name": "STAR PLAY - IPTV"}]})
        if method == "GET" and path == "/api/packages":
            return Resp(403, data={"message": "Forbidden"})
        if method == "GET" and path == "/api/package":
            return Resp(404, data={"message": "not found"})
        if method == "GET" and path == "/api/plans":
            resp = Resp(200, "<html><title>Sigma</title></html>")
            resp.headers = {"Content-Type": "text/html"}
            return resp
        if method == "GET" and path == "/api/bouquets":
            return Resp(200, data={"data": [
                {"id": 11, "name": "TESTE 2 HORAS PACOTE COMPLETO"},
                {"id": 12, "name": "1 MÊS PACOTE COMPLETO 3 TELAS"}]})
        if method == "GET" and path == "/api/customers":
            return Resp(200, data={"data": self.customers})
        if method == "POST" and path == "/api/customers":
            self.create_bodies.append(dict(json))
            if "plan_id" not in json:
                return Resp(422, data={"errors": {
                    "plan_id": ["The plan id field is required."],
                    "max_connections": ["required"]}})
            row = {"id": 99, "username": "teste1abc",
                   "password": "abc123", "name": json.get("name"),
                   "email": json.get("email")}
            self.customers.append(row)
            return Resp(201, data={"data": row})
        return Resp(404, data={"message": "not found"})


class TestPackagesV23(unittest.TestCase):
    def test_trial_entrega_pela_rota_real_sem_vagar_bases(self):
        s = PanelV22Fake()
        diags = []
        state = State(Path(tempfile.mkdtemp()) / "t.db")

        class LojinhaFake:
            def pending(self):
                return []

        engine = Engine(state, client(s, on_diag=diags.append),
                        LojinhaFake())
        result = engine.deliver_customer(dict(ORDER), trial=True)
        self.assertEqual(result["user"], "teste1abc")
        # Base provada é a única: nenhuma chamada fora de /api
        # depois da prova (nada de /api/v1, /plans na raiz...).
        api_calls = [u for _m, u, _j in s.calls
                     if "starcontrole.top" in u]
        self.assertTrue(all("/api/" in u for u in api_calls),
                        api_calls)
        # Tentativas com status/corpo reais no log.
        joined = "\n".join(diags)
        self.assertIn("/api/packages=403", joined)
        self.assertIn("sem-json", joined)
        self.assertIn("bouquets", joined)
        # Criação adaptou ao 422 sem duplicar: 2 POSTs, 1 cliente.
        self.assertEqual(len(s.customers), 1)
        self.assertEqual(s.create_bodies[-1]["plan_id"], "11")
        self.assertEqual(s.create_bodies[-1]["connections"], 1)  # v25: trial = 1 conexão (ordem do Willian)

    def test_extract_routes_sem_lixo_observer(self):
        routes = SigmaClient.extract_routes(
            'a="/MutationObserver";b.get("/api/bouquets");'
            'c.get("plans/${id}");d="/Server"')
        self.assertNotIn("/MutationObserver", routes)
        self.assertIn("/api/bouquets", routes)
        self.assertIn("/plans/{id}", routes)

    def test_pacotes_aninhados_no_servidor(self):
        s = PanelV22Fake()
        # Sem bouquets: todas as rotas de pacote recusam.
        orig = s.request

        def request(method, url, json=None, headers=None,
                    timeout=None):
            if url.endswith("/api/bouquets"):
                s.calls.append((method, url, json))
                return Resp(403, data={"message": "Forbidden"})
            return orig(method, url, json=json, headers=headers,
                        timeout=timeout)
        s.request = request
        c = client(s)
        server = {"id": 3, "name": "STAR PLAY - IPTV",
                  "plans": [{"id": 11,
                             "name": "TESTE 2 HORAS PACOTE COMPLETO"}]}
        rows = c.list_packages(server)
        self.assertEqual(rows[0]["id"], 11)


if __name__ == "__main__":
    unittest.main()
