"""v22 — 403 "Just a moment..." em todas as variantes (log v21).

Causa: desafio da Cloudflare barrando o HTTP cru do Python,
mesmo com login novo salvo (token=1) e sessão boa. Correção:
chamadas pela WebView logada (fetch na página), cf_clearance
preservado/semeado, desafio para na hora sem martelar variante
nem base, e pausa longa pedindo login no painel.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.errors import DeliveryError
from entregador.sigma import SigmaClient
from entregador.state import State
from entregador.transport import (PanelResponse, WebViewTransport,
                                  clean_headers,
                                  is_cloudflare_challenge)

CHALLENGE = ("<html><head><title>Just a moment...</title></head>"
             "<body>Checking your browser</body></html>")


class Resp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text
        self.headers = {}

    def json(self):
        if self._data is None:
            raise ValueError("sem json")
        return self._data


class Cookies(dict):
    def set(self, name, value, domain=None, path=None):
        self[name] = value


class ChallengeRawFake:
    """HTTP cru: Cloudflare barra tudo com Just a moment."""

    def __init__(self):
        self.cookies = Cookies()
        self.calls = []

    def request(self, method, url, json=None, headers=None,
                timeout=None):
        self.calls.append((method, url, headers or {}))
        return Resp(403, text=CHALLENGE)

    def get(self, url, headers=None, timeout=None):
        return self.request("GET", url, headers=headers)

    def post(self, url, json=None, headers=None, timeout=None):
        return self.request("POST", url, json=json, headers=headers)


class TestDesafio(unittest.TestCase):
    def test_detecta_just_a_moment_e_nao_confunde_unauthenticated(self):
        self.assertTrue(is_cloudflare_challenge(403, CHALLENGE))
        self.assertTrue(is_cloudflare_challenge(
            503, "<html>cf-chl challenge-platform</html>"))
        self.assertFalse(is_cloudflare_challenge(
            403, '{"message":"Unauthenticated."}'))
        self.assertFalse(is_cloudflare_challenge(200, CHALLENGE))

    def test_http_cru_para_na_primeira_sem_martelar(self):
        fake = ChallengeRawFake()
        c = SigmaClient(email="a@b.c", session=fake, token="T" * 40)
        c.logged_in = True
        c.import_cookies({"laravel_session": "boa",
                          "cf_clearance": "liberado"})
        with self.assertRaises(DeliveryError) as ctx:
            c.list_resellers()
        self.assertEqual(ctx.exception.step, "cloudflare")
        # Uma chamada só: nada de variante/base repetindo o erro
        # que apertou a proteção entre a v12 e a v21.
        self.assertEqual(len(fake.calls), 1)

    def test_bearer_mantem_cf_clearance_no_http_cru(self):
        c = SigmaClient(token="T" * 40)
        c.import_cookies({"laravel_session": "boa",
                          "cf_clearance": "liberado"})
        headers = c._headers(("bearer", "T" * 40))
        self.assertEqual(headers["Cookie"],
                         "cf_clearance=liberado")
        self.assertNotIn("laravel_session", headers["Cookie"])

    def test_cf_clearance_preservado_sem_captura_nova(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State(Path(tmp) / "s.db")
            state.save_session(
                "a@b.c",
                {"laravel_session": "boa",
                 "cf_clearance": "liberado"}, "T" * 40)
            state.save_session(
                "a@b.c", {"laravel_session": "nova"}, "U" * 40)
            cookies = state.load_session_full("a@b.c")["cookies"]
            self.assertEqual(cookies["laravel_session"], "nova")
            self.assertEqual(cookies["cf_clearance"], "liberado")


class TestWebViewTransport(unittest.TestCase):
    def test_fetch_na_pagina_com_cookies_semeados(self):
        seen = {}

        def bridge(context, request_json):
            seen["context"] = context
            seen["req"] = json.loads(request_json)
            return json.dumps({
                "status": 200,
                "text": json.dumps({"data": [
                    {"id": 1, "username": "revendedor",
                     "credits": 5}]}),
                "cookie": "XSRF-TOKEN=fresco",
                "url": seen["req"]["url"]})

        transport = WebViewTransport(
            "https://starcontrole.top", lambda: "ctx",
            bridge_caller=bridge)
        diag = []
        c = SigmaClient(email="a@b.c", token="T" * 40,
                        transport=transport, on_diag=diag.append)
        c.logged_in = True
        c.import_cookies({"laravel_session": "boa",
                          "cf_clearance": "liberado"})
        rows = c.list_resellers()
        self.assertEqual(rows[0]["credits"], 5)
        # Cookies do login semeados na WebView do serviço.
        self.assertEqual(seen["req"]["cookies"]["cf_clearance"],
                         "liberado")
        self.assertEqual(seen["req"]["cookies"]["laravel_session"],
                         "boa")
        # Cabeçalho proibido não vai pro fetch; Authorization vai.
        self.assertNotIn("Cookie", seen["req"]["headers"])
        self.assertNotIn("User-Agent", seen["req"]["headers"])
        self.assertTrue(seen["req"]["headers"]["Authorization"]
                        .startswith("Bearer "))
        self.assertTrue(any("via webview" in d for d in diag))
        # XSRF fresco da página entrou no jar sem apagar sessão.
        self.assertEqual(c.export_cookies()["XSRF-TOKEN"], "fresco")
        self.assertEqual(c.export_cookies()["cf_clearance"],
                         "liberado")

    def test_clean_headers(self):
        self.assertEqual(
            clean_headers({"Cookie": "x", "Origin": "y",
                           "Authorization": "Bearer t",
                           "Accept": "application/json", "Vazio": ""}),
            {"Authorization": "Bearer t",
             "Accept": "application/json"})

    def test_ponte_indisponivel_cai_pro_http_cru(self):
        def bridge(context, request_json):
            raise RuntimeError("classe nao achada")

        transport = WebViewTransport(
            "https://starcontrole.top", lambda: "ctx",
            bridge_caller=bridge)
        fake = ChallengeRawFake()
        # HTTP cru de reserva também desafiado: para com
        # cloudflare, sem loop entre ponte e cru.
        c = SigmaClient(email="a@b.c", session=fake,
                        token="T" * 40, transport=transport)
        c.logged_in = True
        with self.assertRaises(DeliveryError) as ctx:
            c.list_resellers()
        self.assertEqual(ctx.exception.step, "cloudflare")
        self.assertEqual(len(fake.calls), 1)
        self.assertIsNone(c.transport)


if __name__ == "__main__":
    unittest.main()
