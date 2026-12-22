"""v39 — cache persistente Sigma/catálogo (meta 10-15s)."""
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.errors import DeliveryError
from entregador.lojinha import Lojinha
from entregador.sigma import SigmaClient
from entregador.state import State


class Resp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        if self._data is None:
            raise ValueError("sem json")
        return self._data


class Cookies(dict):
    def set(self, name, value, domain=None, path=None):
        self[name] = value

    def clear(self):
        super().clear()


class FakeSession:
    def __init__(self):
        self.cookies = Cookies()
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        return self.request("GET", url, headers=headers)

    def post(self, url, json=None, headers=None, timeout=None):
        return self.request("POST", url, json=json, headers=headers)

    def request(self, method, url, json=None, headers=None,
                timeout=None):
        self.calls.append((method, url))
        if url.endswith("/api/servers"):
            return Resp(200, {"data": [
                {"id": 1, "name": "STAR PLAY - IPTV"}]})
        if url.endswith("/api/customers/5/details") or \
                url.endswith("/api/customers/5"):
            return Resp(200, {"data": {
                "id": 5, "username": "cli1", "password": "p1",
                "connections": 1, "status": "ACTIVE",
                "created_at": "2026-12-22",
                "expires_at": "2026-12-22", "server_id": 1,
                "package_id": 2,
                "message": "🚀 BEM-VINDO À STARPLAY\n"
                           "⚡ STAR PLAY — SUA TV COMPLETA! ⚡"}})
        return Resp(404, {"message": "not found"})


def cached_client(state, fake):
    state.set_json("sigma_latency_cache_v39", {
        "email": "revendedor@exemplo.com",
        "base": "/api",
        "auth_mode": "bearer+cookie",
        "proved_at": time.time(),
        "routes": ["/api/servers", "/api/customers/{id}/details"],
        "route_cache": {"servers": "/servers"},
        "details_route": "/customers/{id}/details",
    })
    return SigmaClient(
        email="revendedor@exemplo.com", token="T" * 40,
        base="/api", session=fake,
        cache_get=lambda k: state.get_json(k),
        cache_set=lambda k, v: state.set_json(k, v))


class FakeSigma(SigmaClient):
    def __init__(self, fail_first=False, ambiguous=False):
        super().__init__(email="revendedor@exemplo.com", base="/api")
        self.list_servers_calls = 0
        self.list_packages_calls = 0
        self.create_calls = 0
        self.fail_first = fail_first
        self.ambiguous = ambiguous

    def list_servers(self):
        self.list_servers_calls += 1
        return [{"id": 1, "name": "STAR PLAY - IPTV",
                 "host": "star.example"}]

    def list_packages(self, server=None, require=None):
        self.list_packages_calls += 1
        return [{"id": 2, "name": "2HR - TESTE COMPLETO"},
                {"id": 3, "name": "1 MÊS PACOTE COMPLETO 3 TELAS"}]

    def create_customer(self, body):
        self.create_calls += 1
        if self.ambiguous:
            raise DeliveryError("rede", "timeout ambíguo")
        if self.fail_first and self.create_calls == 1:
            raise DeliveryError("api", "pacote inválido", status=422)
        return {"data": {"id": 5, "username": "cli1",
                         "password": "p1", "connections": 1}}

    def customer_details(self, row):
        return row

    def list_customers(self):
        return []


class TestLatencyCacheV39(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "s.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_auth_rota_detalhes_cacheados_sem_bundle(self):
        fake = FakeSession()
        client = cached_client(self.state, fake)
        rows = client.list_servers()
        self.assertEqual(rows[0]["name"], "STAR PLAY - IPTV")
        detail = client.customer_details(
            {"id": 5, "username": "cli1"})
        self.assertIn("BEM-VINDO", detail["message"])
        urls = [url for _method, url in fake.calls]
        self.assertFalse(any(url.endswith("/api/resellers")
                             for url in urls))
        self.assertFalse(any(url.endswith("starcontrole.top/")
                             for url in urls))
        self.assertEqual(len(urls), 2)

    def test_segunda_entrega_sem_listar_catalogo(self):
        sigma = FakeSigma()
        engine = Engine(self.state, sigma, Lojinha("secret"))
        order = {"id": "ord-1", "plan": "trial",
                 "name": "Cliente", "email": "c@exemplo.com",
                 "phone": "65900000000"}
        engine.deliver_customer(dict(order), trial=True)
        self.assertEqual(
            (sigma.list_servers_calls, sigma.list_packages_calls),
            (1, 1))
        engine.deliver_customer(
            dict(order, id="ord-2", email="d@exemplo.com"),
            trial=True)
        self.assertEqual(
            (sigma.list_servers_calls, sigma.list_packages_calls),
            (1, 1))
        self.assertEqual(sigma.create_calls, 2)

    def test_cache_expirado_relista(self):
        sigma = FakeSigma()
        engine = Engine(self.state, sigma, Lojinha("secret"))
        order = {"id": "ord-1", "plan": "trial",
                 "name": "Cliente", "email": "c@exemplo.com"}
        engine.deliver_customer(dict(order), trial=True)
        data = self.state.get_json("sigma_catalog_cache_v39")
        data["packages"]["trial"]["at"] = time.time() - 90000
        self.state.set_json("sigma_catalog_cache_v39", data)
        engine.deliver_customer(dict(order, id="ord-2"), trial=True)
        self.assertEqual(sigma.list_servers_calls, 2)
        self.assertEqual(sigma.list_packages_calls, 2)

    def test_pacote_cacheado_recusado_relista_uma_vez(self):
        sigma = FakeSigma()
        engine = Engine(self.state, sigma, Lojinha("secret"))
        order = {"id": "ord-1", "plan": "trial",
                 "name": "Cliente", "email": "c@exemplo.com"}
        engine.deliver_customer(dict(order), trial=True)
        sigma.fail_first = True
        sigma.create_calls = 0
        engine.deliver_customer(dict(order, id="ord-2"), trial=True)
        self.assertEqual(sigma.create_calls, 2)
        self.assertEqual(sigma.list_servers_calls, 2)

    def test_post_ambiguo_nao_repete_e_mantem_marcador(self):
        sigma = FakeSigma(ambiguous=True)
        engine = Engine(self.state, sigma, Lojinha("secret"))
        order = {"id": "ord-amb", "plan": "trial",
                 "name": "Cliente", "email": "c@exemplo.com"}
        with self.assertRaises(DeliveryError):
            engine.deliver_customer(order, trial=True)
        self.assertEqual(sigma.create_calls, 1)
        self.assertTrue(self.state.get("cliente-criando:ord-amb"))


if __name__ == "__main__":
    unittest.main()
