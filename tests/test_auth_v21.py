"""v21 — 403 em todas as rotas mesmo relogando (2026-12-14).

Causa: captura levava só 1 token (cookies=- no log, storage
truncado em 2000, CookieManager lido sem flush e só na raiz) e a
chamada levava UA inventado, sem nunca tentar o modo da SPA
(cookie de sessão + X-XSRF-TOKEN). Correção provada aqui:
captura completa, variantes de autenticação provadas só com
leitura em /resellers, 403-sem-cookie -> 200-com-cookie.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.session import parse_cookie_header, token_candidates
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


class SanctumSpaFake:
    """SPA Laravel Sanctum: só cookie de sessão + XSRF abre.

    Bearer (token do storage) sozinho = 403, igual ao aparelho.
    /sanctum/csrf-cookie entrega o XSRF fresco.
    """

    def __init__(self):
        self.cookies = Cookies()
        self.calls = []

    def _authed(self, headers):
        cookie = (headers or {}).get("Cookie")
        # requests manda o jar sozinho; aqui o fake lê o jar, salvo
        # quando o cliente suprime o cookie (modo bearer).
        jar = {} if cookie == "" else dict(self.cookies)
        return (jar.get("laravel_session") == "sessao-boa"
                and (headers or {}).get("X-XSRF-TOKEN") == "xsrf-fresco")

    def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url, headers or {}))
        if url.endswith("/sanctum/csrf-cookie"):
            self.cookies["XSRF-TOKEN"] = "xsrf-fresco"
            return Resp(204)
        if url.endswith("starcontrole.top/"):
            return Resp(200, text="<html>spa</html>")
        return self.request("GET", url, headers=headers)

    def request(self, method, url, json=None, headers=None, timeout=None):
        self.calls.append((method, url, headers or {}))
        if url.endswith("/api/resellers") and method == "GET":
            if self._authed(headers):
                return Resp(200, data={"data": [
                    {"id": 1, "username": "revendedor",
                     "credits": 5}]})
            return Resp(403, data={"message": "Unauthenticated."})
        return Resp(404, data={"message": "not found"})


class TestCapturaCompleta(unittest.TestCase):
    def test_candidatos_todos_sem_truncar_e_sem_refresh(self):
        auth_json = json.dumps({"user": {"name": "x" * 3000},
                                "access_token": "A" * 40})
        storage = {"auth": auth_json,
                   "refresh_token": "R" * 40,
                   "turnstile_token": "T" * 40,
                   "token": "B" * 40}
        candidates = token_candidates(storage)
        self.assertIn("A" * 40, candidates)
        self.assertIn("B" * 40, candidates)
        self.assertNotIn("R" * 40, candidates)
        self.assertNotIn("T" * 40, candidates)

    def test_parse_cookie_header(self):
        self.assertEqual(
            parse_cookie_header("a=1; laravel_session=xyz; XSRF-TOKEN=q%3D"),
            {"a": "1", "laravel_session": "xyz", "XSRF-TOKEN": "q%3D"})
        self.assertEqual(parse_cookie_header(""), {})

    def test_captura_vazia_nao_apaga_cookie_salvo(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = State(Path(tmp) / "s.db")
            state.save_session("a@b.c", {"laravel_session": "boa"},
                               "T" * 40, tokens=["T" * 40],
                               user_agent="UA-REAL")
            # Relogin com cookies=- (captura falhou): mantém o salvo.
            state.save_session("a@b.c", {}, "U" * 40)
            full = state.load_session_full("a@b.c")
            self.assertEqual(full["cookies"],
                             {"laravel_session": "boa"})
            self.assertEqual(full["token"], "U" * 40)
            self.assertEqual(full["user_agent"], "UA-REAL")


class TestVariantesAuth(unittest.TestCase):
    def client(self, session, **kw):
        c = SigmaClient(email="revendedor@exemplo.com",
                        session=session, **kw)
        c.logged_in = True
        c._discovered = True  # bundle fora da prova
        return c

    def test_403_sem_cookie_200_com_cookie_e_xsrf(self):
        fake = SanctumSpaFake()
        diag = []
        c = self.client(fake, token="T" * 40, on_diag=diag.append,
                        user_agent="UA-REAL-DA-WEBVIEW")
        c.import_cookies({"laravel_session": "sessao-boa"})
        rows = c.list_resellers()
        self.assertEqual(rows[0]["username"], "revendedor")
        self.assertEqual(c.auth_mode, "cookie+xsrf")
        self.assertTrue(any("Autenticação provada: modo cookie+xsrf"
                            in d for d in diag))
        self.assertTrue(any("cookies: XSRF-TOKEN,laravel_session" in d
                            for d in diag))
        # UA real em todas as chamadas, nunca o inventado.
        self.assertTrue(all(
            h.get("User-Agent") == "UA-REAL-DA-WEBVIEW"
            for _, _, h in fake.calls if h))

    def test_token_candidato_certo_prova_sem_cookie(self):
        class BearerFake(SanctumSpaFake):
            def _authed(self, headers):
                return (headers or {}).get(
                    "Authorization") == "Bearer " + "C" * 40

        fake = BearerFake()
        c = self.client(fake, token="V" * 40,
                        tokens=["V" * 40, "C" * 40])
        rows = c.list_resellers()
        self.assertEqual(rows[0]["credits"], 5)
        self.assertEqual(c.token, "C" * 40)
        self.assertIn(c.auth_mode, ("bearer", "bearer+cookie"))

    def test_tudo_recusado_erro_com_motivo_e_sem_escrever(self):
        fake = SanctumSpaFake()
        diag = []
        c = self.client(fake, token="T" * 40, on_diag=diag.append)
        with self.assertRaises(Exception) as ctx:
            c.list_resellers()
        self.assertIn("Unauthenticated", str(ctx.exception))
        self.assertTrue(any("Variantes de autenticação" in d
                            for d in diag))
        self.assertFalse(any(m in ("POST", "PUT", "PATCH")
                             for m, _, _ in fake.calls))


if __name__ == "__main__":
    unittest.main()
