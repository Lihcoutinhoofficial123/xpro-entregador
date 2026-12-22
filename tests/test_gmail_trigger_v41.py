"""v41 — gatilho Gmail, rota de créditos provada, detalhes.

Réplicas sem rede/crédito real: filtro só Gmail, debounce 15s,
prova exige listener conectado, fallback 30s só provado,
remove-credits primeira com PATCH/bundle de reserva, cache da
rota e /customers/{id} primeiro parando na linha completa.
"""
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.background import poll_delay
from entregador.errors import DeliveryError
from entregador.gmail_trigger import (DEBOUNCE_SECONDS,
                                      gmail_proven,
                                      listener_enabled,
                                      parse_listener_state,
                                      read_signal, should_wake)
from entregador.sigma import SigmaClient
from entregador.state import State

ROOT = Path(__file__).resolve().parents[1]


class TestGmailTrigger(unittest.TestCase):
    def test_so_gmail_acorda(self):
        self.assertTrue(should_wake("com.google.android.gm", 0, 100))
        self.assertFalse(should_wake("com.whatsapp", 0, 100))
        self.assertFalse(should_wake("", 0, 100))

    def test_debounce_15s(self):
        self.assertEqual(DEBOUNCE_SECONDS, 15)
        self.assertFalse(should_wake(
            "com.google.android.gm", 100, 100 + 14.9))
        self.assertTrue(should_wake(
            "com.google.android.gm", 100, 100 + 15))

    def test_listener_enabled_parse(self):
        self.assertTrue(listener_enabled(
            "com.xpro.xproentregador/"
            "com.xpro.xproentregador.GmailWakeListener"))
        self.assertTrue(listener_enabled(
            "outro/pkg:com.xpro.xproentregador/"
            ".GmailWakeListener"))
        self.assertFalse(listener_enabled("outro/pkg"))
        self.assertFalse(listener_enabled(""))
        self.assertFalse(listener_enabled(None))

    def test_prova_exige_conectado(self):
        self.assertTrue(gmail_proven("1", "connected 123"))
        self.assertFalse(gmail_proven("1", "disconnected 123"))
        self.assertFalse(gmail_proven("1", ""))
        self.assertFalse(gmail_proven("0", "connected 123"))
        self.assertEqual(parse_listener_state("connected 42"),
                         ("connected", 42))
        self.assertEqual(parse_listener_state("lixo"), ("", 0))

    def test_ritmo_hibrido(self):
        self.assertEqual(poll_delay(0), 5)
        self.assertEqual(poll_delay(0, gmail_proven=False), 5)
        self.assertEqual(poll_delay(0, gmail_proven=True), 30)
        # Erro/offline: backoff manda nos dois modos.
        self.assertEqual(
            [poll_delay(n, gmail_proven=True)
             for n in (1, 2, 3, 4, 5)],
            [15, 30, 60, 120, 300])

    def test_sinal_em_arquivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "app"
            base.mkdir()
            (Path(tmp) / "queue_wake_at").write_text("999")
            self.assertEqual(
                read_signal(base, "queue_wake_at"), "999")
            self.assertEqual(read_signal(base, "nada"), "")

    def test_java_nao_le_conteudo(self):
        java = (ROOT / "src/android/java/com/xpro/"
                "xproentregador/GmailWakeListener.java") \
            .read_text(encoding="utf-8")
        self.assertIn("com.google.android.gm", java)
        self.assertIn("getPackageName", java)
        for proibido in ("getNotification", "extras",
                         "EXTRA_TITLE", "EXTRA_TEXT",
                         "getCharSequence"):
            self.assertNotIn(proibido, java)
        manifest = (ROOT / "xml/receivers.xml") \
            .read_text(encoding="utf-8")
        self.assertIn("GmailWakeListener", manifest)
        self.assertIn(
            "BIND_NOTIFICATION_LISTENER_SERVICE", manifest)
        self.assertIn(
            "android.service.notification."
            "NotificationListenerService", manifest)

    def test_servico_e_tela_acordam_pelo_sinal(self):
        service = (ROOT / "service.py").read_text(encoding="utf-8")
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("WAKE_FILE", service)
        self.assertIn("0, proven, cached_config(state)", service)
        self.assertIn("gmail_trigger_proven", service)
        self.assertIn("Acordar pelo Gmail", main)
        self.assertIn(
            "ACTION_NOTIFICATION_LISTENER_SETTINGS", main)
        self.assertIn("poll_delay(errors, self._gmail_is_proven(),",
                      main)


class FakeCredits(SigmaClient):
    def __init__(self, behavior="ok"):
        super().__init__(email="revendedor@exemplo.com",
                         base="/api")
        self.behavior = behavior
        self.posts = []
        self.diag = []
        self.on_diag = self.diag.append
        self.rows = [{"id": "R1", "username": "eu3419",
                      "credits": 10, "role": "reseller"}]
        self._last_resellers = [dict(r) for r in self.rows]
        self._discovered = True

    def find_reseller(self, username):
        for row in self.rows:
            if row["username"] == username:
                self._last_resellers = [dict(row)]
                return dict(row)
        return None

    def call(self, method, path, body=None):
        body = dict(body or {})
        self.posts.append((method, path, body))
        if path == "/resellers/R1/remove-credits":
            if self.behavior == "404":
                raise DeliveryError("api", "404", status=404)
            self.rows[0]["credits"] -= body.get("credits", 0)
            return {"ok": True}
        raise DeliveryError("api", "404", status=404)


class TestCreditosV41(unittest.TestCase):
    def test_remove_credits_primeira_e_entrega(self):
        sigma = FakeCredits()
        sigma.remove_credits("R1", 5, username="eu3419",
                             current=10, target=5)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        self.assertEqual(sigma.posts[0][0], "POST")
        self.assertEqual(sigma.posts[0][1],
                         "/resellers/R1/remove-credits")
        # De primeira: nenhuma reserva tentada.
        self.assertEqual(len(sigma.posts), 1)

    def test_reservas_continuam_existindo(self):
        sigma = FakeCredits()
        cands = sigma._credit_candidates(
            "remove", target=5, username="eu3419",
            discover=False)
        self.assertEqual(
            (cands[0]["method"], cands[0]["path"]),
            ("POST", "/resellers/{id}/remove-credits"))
        paths = [(c["method"], c["path"]) for c in cands]
        self.assertIn(("PATCH", "/resellers/{id}"), paths)

    def test_rota_provada_persiste_em_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State(Path(tmp) / "s.db")
            sigma = FakeCredits()
            sigma.cache_get = lambda k: state.get_json(k)
            sigma.cache_set = lambda k, v: state.set_json(k, v)
            sigma.remove_credits("R1", 5, username="eu3419",
                                 current=10, target=5)
            data = state.get_json("sigma_latency_cache_v39")
            self.assertEqual(
                data["credit_routes"]["remove"],
                ["POST", "/resellers/{id}/remove-credits"])


class TestDetalhesV41(unittest.TestCase):
    def _client(self, routes):
        sigma = SigmaClient(email="revendedor@exemplo.com",
                            base="/api")
        sigma.diag = []
        sigma.on_diag = sigma.diag.append
        sigma._discovered = True
        sigma._routes = []
        calls = []

        def call(method, path, body=None):
            calls.append(path)
            if path in routes:
                return {"data": routes[path]}
            raise DeliveryError("api", "404", status=404)

        sigma.call = call
        return sigma, calls

    def test_customers_id_primeiro_e_para(self):
        linha = {"id": 9, "username": "cli9", "password": "p",
                 "connections": 1, "status": "ACTIVE",
                 "created_at": "2026-12-22", "expires_at": "x",
                 "server_id": 1, "package_id": 2}
        sigma, calls = self._client({"/customers/9": linha})
        row = sigma.customer_details(
            {"id": 9, "username": "cli9"})
        self.assertEqual(calls, ["/customers/9"])
        self.assertEqual(row["connections"], 1)

    def test_falha_da_provada_cai_nas_reservas(self):
        sigma, calls = self._client({
            "/customers/9/details": {
                "id": 9, "username": "cli9",
                "message": "BEM-VINDO"}})
        row = sigma.customer_details(
            {"id": 9, "username": "cli9"})
        self.assertEqual(calls[0], "/customers/9")
        self.assertIn("/customers/9/details", calls)
        self.assertEqual(row["message"], "BEM-VINDO")


if __name__ == "__main__":
    unittest.main()
