import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.session import (Identity, PanelSession, PanelState,
                                cookies_logged_in, text_logged_in,
                                token_from_storage, url_logged_in)

DASH = "https://starcontrole.top/#/dashboard"
SIGNIN = "https://starcontrole.top/#/sign-in"


class TestSignals(unittest.TestCase):
    def test_url(self):
        self.assertTrue(url_logged_in(DASH))
        self.assertFalse(url_logged_in(SIGNIN))
        self.assertFalse(url_logged_in("https://starcontrole.top/#/"))

    def test_texto_dashboard_print(self):
        self.assertTrue(text_logged_in(
            "Dashboard Clientes Revendas Teste Rápido"))
        self.assertFalse(text_logged_in("Faça login verificação humana"))

    def test_cookie_csrf_nao_conta(self):
        self.assertFalse(cookies_logged_in({"XSRF-TOKEN": "x"}))
        self.assertTrue(cookies_logged_in({"laravel_session": "x"}))

    def test_token_storage(self):
        tok = "a" * 40
        self.assertEqual(token_from_storage({"auth_token": tok}), tok)
        self.assertEqual(token_from_storage({"theme": tok}), "")


class TestPanelSession(unittest.TestCase):
    def make(self):
        p = PanelSession(login_email="revendedor@exemplo.com")
        p.open()
        return p

    def test_dashboard_dois_polls_aceita_sem_identidade(self):
        p = self.make()
        args = (DASH, "Dashboard Clientes Revendas", {}, "t" * 40,
                Identity())
        self.assertEqual(p.poll(*args), "wait")
        self.assertEqual(p.poll(*args), "accept")
        self.assertIs(p.state, PanelState.ACCEPTED)

    def test_email_nao_confiavel_nao_acusa_outra_conta(self):
        # Bug v7: e-mail de rota qualquer (ex.: Master) ≠ conta errada.
        p = self.make()
        ident = Identity(ok=True, email="master@x.com", trusted=False)
        self.assertEqual(p.poll(DASH, "", {}, "t" * 40, ident), "accept")

    def test_outra_conta_de_verdade_avisa_uma_vez(self):
        p = self.make()
        ident = Identity(ok=True, email="outra@x.com", trusted=True)
        self.assertEqual(p.poll(DASH, "", {}, "", ident), "wrong")
        self.assertEqual(p.poll(DASH, "", {}, "", ident), "wait")

    def test_fechar_manual_idempotente_sem_loop(self):
        p = self.make()
        p.poll(DASH, "", {}, "t" * 40, Identity())
        self.assertEqual(p.manual_close(), "saved")
        self.assertEqual(p.manual_close(), "noop")
        self.assertEqual(p.manual_close(), "noop")

    def test_fechar_sem_sessao(self):
        p = self.make()
        p.poll(SIGNIN, "", {}, "", Identity())
        self.assertEqual(p.manual_close(), "empty")


class TestReloginNaoFechaSozinho(unittest.TestCase):
    """Relato 2026-12-14 14:16: abriu o painel pra relogar, tava
    "logado" (resto da sessão velha recusada, 403) e fechou sozinho
    em ~4s — 2 polls de sinal forte aceitavam sem relogar."""

    OLD = "o" * 40
    NEW = "n" * 40

    def make(self):
        p = PanelSession(login_email="revendedor@exemplo.com")
        p.open(relogin=True, old_token=self.OLD,
               old_cookies={"laravel_session": "velho"})
        return p

    def test_sessao_velha_nunca_aceita_nem_fecha(self):
        p = self.make()
        args = (DASH, "Dashboard Clientes Revendas",
                {"laravel_session": "velho"}, self.OLD,
                Identity(ok=True, email="revendedor@exemplo.com",
                         trusted=True))
        for _ in range(10):  # 20s de poll: continua aberto
            self.assertEqual(p.poll(*args), "wait")
        self.assertIs(p.state, PanelState.OPEN)
        self.assertFalse(p.new_login)

    def test_fechar_sem_relogar_mantem_sessao_velha(self):
        p = self.make()
        p.poll(DASH, "", {"laravel_session": "velho"}, self.OLD,
               Identity())
        self.assertEqual(p.manual_close(), "unchanged")
        self.assertEqual(p.manual_close(), "noop")

    def test_login_novo_so_fecha_no_botao_e_salva(self):
        p = self.make()
        p.poll(DASH, "", {"laravel_session": "velho"}, self.OLD,
               Identity())
        # Saiu e entrou de novo: token/cookies trocados.
        self.assertEqual(p.poll(DASH, "",
                                {"laravel_session": "novo"}, self.NEW,
                                Identity()), "wait")
        self.assertTrue(p.new_login)
        self.assertIs(p.state, PanelState.OPEN)  # não fechou sozinho
        self.assertEqual(p.manual_close(), "saved")
        self.assertEqual(p.last["token"], self.NEW)

    def test_saiu_e_nao_entrou_nao_substitui_sessao(self):
        p = self.make()
        p.poll(SIGNIN, "", {"laravel_session": "anonimo"}, "",
               Identity())
        self.assertEqual(p.manual_close(), "empty")

    def test_conta_errada_no_relogin_nao_congela_captura(self):
        p = self.make()
        ident = Identity(ok=True, email="outra@x.com", trusted=True)
        self.assertEqual(p.poll(DASH, "", {}, self.NEW, ident), "wrong")
        # Trocou pra conta certa: poll seguinte captura o novo.
        self.assertEqual(p.poll(DASH, "", {}, "c" * 40, Identity()),
                         "wait")
        self.assertEqual(p.last["token"], "c" * 40)
        self.assertEqual(p.manual_close(), "saved")


if __name__ == "__main__":
    unittest.main()
