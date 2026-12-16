"""v38 — sessão morta reutilizada pra sempre (log 2026-12-15 20:03).

Trial travou: /api/resellers=401 Unauthenticated em todas as
variantes, tentativa 1/3, pausa — e nunca relogava, porque
login() curto-circuitava por existir token/cookie salvo.
Correção: prova de auth recusada reloga UMA vez com a senha
salva e prova de novo; se ainda falhar, engine pausa e pede
login (sem martelar variantes).
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.sigma import SigmaClient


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


class SessaoMortaFake:
    """Sessão velha = 401; POST de login emite token novo que abre."""

    def __init__(self):
        self.cookies = Cookies()
        self.calls = []
        self.logins = 0

    def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url))
        if url.endswith("/sanctum/csrf-cookie"):
            self.cookies["XSRF-TOKEN"] = "xsrf"
            return Resp(204)
        if url.endswith("starcontrole.top/"):
            return Resp(200, text="<html>spa</html>")
        return self.request("GET", url, headers=headers)

    def post(self, url, json=None, headers=None, timeout=None):
        return self.request("POST", url, json=json, headers=headers)

    def request(self, method, url, json=None, headers=None,
                timeout=None):
        self.calls.append((method, url))
        if method == "POST" and url.endswith("/api/auth/login"):
            self.logins += 1
            return Resp(200, data={"token": "N" * 40})
        if url.endswith("/api/resellers") and method == "GET":
            if (headers or {}).get("Authorization") == \
                    "Bearer " + "N" * 40:
                return Resp(200, data={"data": [
                    {"id": 1, "username": "revendedor",
                     "credits": 5}]})
            return Resp(401, data={"message": "Unauthenticated."})
        return Resp(404, data={"message": "not found"})


class TestReloginAutomatico(unittest.TestCase):
    def test_sessao_morta_reloga_uma_vez_e_entrega(self):
        fake = SessaoMortaFake()
        diag = []
        c = SigmaClient(email="revendedor@exemplo.com",
                        password="senha-salva", token="V" * 40,
                        session=fake, on_diag=diag.append)
        c.logged_in = True
        c._discovered = True
        c.import_cookies({"laravel_session": "morta",
                          "cf_clearance": "cf-ok"})
        rows = c.list_resellers()
        self.assertEqual(rows[0]["username"], "revendedor")
        self.assertEqual(fake.logins, 1)
        self.assertEqual(c.token, "N" * 40)
        self.assertTrue(any("relogando" in d for d in diag))

    def test_sem_senha_nao_inventa_relogin(self):
        fake = SessaoMortaFake()
        c = SigmaClient(email="revendedor@exemplo.com",
                        token="V" * 40, session=fake)
        c.logged_in = True
        c._discovered = True
        with self.assertRaises(Exception):
            c.list_resellers()
        self.assertEqual(fake.logins, 0)


if __name__ == "__main__":
    unittest.main()
