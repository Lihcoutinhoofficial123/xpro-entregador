import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.errors import DeliveryError, HumanVerificationRequired
from entregador.sigma import SigmaClient


class Resp:
    def __init__(self, status, text="", data=None):
        self.status_code, self.text, self._data = status, text, data

    def json(self):
        if self._data is None:
            raise ValueError("sem json")
        return self._data


class Cookies(dict):
    pass


class FakeSession:
    """Painel Sanctum simulado: bundle aponta /api/auth/login."""

    def __init__(self, login_status=200, login_msg="", identity_email=None):
        self.cookies = Cookies()
        self.login_status, self.login_msg = login_status, login_msg
        self.identity_email = identity_email
        self.posts = []

    def get(self, url, headers=None, timeout=None):
        if url.endswith("/"):
            return Resp(200, '<script src="/assets/app.js"></script>')
        if url.endswith("app.js"):
            return Resp(200, 'fetch("/api/auth/login")')
        if "csrf-cookie" in url:
            self.cookies["XSRF-TOKEN"] = "tok%3D"
            return Resp(204)
        if url.endswith("/api/user"):
            if self.identity_email:
                return Resp(200, data={"email": self.identity_email})
            return Resp(401)
        if url.endswith("/api/dashboard"):
            # Dashboard traz e-mail do Master — NÃO pode virar identidade.
            return Resp(200, data={"email": "master@x.com"})
        return Resp(404)

    def post(self, url, json=None, headers=None, timeout=None):
        self.posts.append((url, headers or {}))
        if self.login_status == 200:
            self.identity_email = "revendedor@exemplo.com"
            return Resp(200, data={"ok": True})
        return Resp(self.login_status, data={"message": self.login_msg})


class TestSigma(unittest.TestCase):
    def client(self, session):
        return SigmaClient(email="revendedor@exemplo.com",
                           password="x", session=session)

    def test_login_sanctum_com_xsrf(self):
        s = FakeSession()
        c = self.client(s)
        c.login()
        self.assertTrue(c.logged_in)
        url, headers = s.posts[0]
        self.assertTrue(url.endswith("/api/auth/login"))
        self.assertEqual(headers.get("X-XSRF-TOKEN"), "tok=")

    def test_verificacao_humana_422(self):
        s = FakeSession(422, "Please complete the human verification")
        with self.assertRaises(HumanVerificationRequired):
            self.client(s).login()

    def test_senha_errada_para_na_primeira(self):
        s = FakeSession(401, "Invalid credentials")
        with self.assertRaises(DeliveryError):
            self.client(s).login()
        self.assertEqual(len(s.posts), 1)

    def test_identidade_dashboard_nao_acusa(self):
        s = FakeSession(identity_email=None)
        ident = self.client(s).identity()
        self.assertTrue(ident.ok)
        self.assertFalse(ident.trusted)
        self.assertFalse(ident.wrong_account("revendedor@exemplo.com"))

    def test_sessao_salva_reaproveita_sem_post(self):
        s = FakeSession(identity_email="revendedor@exemplo.com")
        s.cookies["laravel_session"] = "abc"
        c = self.client(s)
        c.login()
        self.assertTrue(c.logged_in)
        self.assertEqual(s.posts, [])


if __name__ == "__main__":
    unittest.main()
