import unittest

from entregador.app_rules import (BATTERY_INTENTS, log_failure_message,
                                  log_secret, merge_fields)
from entregador.lojinha import Lojinha


class TestMergeFields(unittest.TestCase):
    def test_vazio_nao_apaga_salvo(self):
        saved = {"email": "a@b.c", "password": "x", "secret": "s"}
        typed = {"email": "", "password": "", "secret": "  "}
        self.assertEqual(merge_fields(saved, typed), saved)

    def test_digitado_manda(self):
        saved = {"email": "a@b.c", "password": "x", "secret": "s"}
        typed = {"email": " novo@b.c ", "password": "y", "secret": ""}
        out = merge_fields(saved, typed)
        self.assertEqual(out["email"], "novo@b.c")
        self.assertEqual(out["password"], "y")
        self.assertEqual(out["secret"], "s")

    def test_sem_salvo_e_sem_digitado(self):
        out = merge_fields({}, {"email": "", "password": "", "secret": ""})
        self.assertEqual(out, {"email": "", "password": "", "secret": ""})


class TestBatteryIntents(unittest.TestCase):
    def test_acoes_com_nome_real(self):
        actions = [a for a, _ in BATTERY_INTENTS]
        self.assertEqual(actions[0],
                         "android.settings."
                         "REQUEST_IGNORE_BATTERY_OPTIMIZATIONS")
        self.assertNotIn("ACTION_", "".join(actions))
        self.assertEqual(len(actions), 3)

    def test_fallbacks_com_package(self):
        self.assertTrue(BATTERY_INTENTS[0][1])
        self.assertFalse(BATTERY_INTENTS[1][1])
        self.assertTrue(BATTERY_INTENTS[2][1])


class FakeResp:
    def __init__(self, status):
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            err = Exception(f"HTTP {self.status_code}")
            err.response = self
            raise err


class FakeHttp:
    def __init__(self, status):
        self.status = status
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, headers))
        return FakeResp(self.status)


class TestSendLog(unittest.TestCase):
    def test_200_confirma(self):
        http = FakeHttp(200)
        self.assertEqual(
            Lojinha("segredo", http=http).send_log("16", "ok", "log"),
            200)

    def test_401_nao_finge_enviado(self):
        with self.assertRaises(Exception):
            Lojinha("", http=FakeHttp(401)).send_log("16", "ok", "log")

    def test_secret_digitado_ou_salvo(self):
        self.assertEqual(log_secret(" abc ", "salvo"), "abc")
        self.assertEqual(log_secret("", " salvo "), "salvo")
        self.assertEqual(log_secret("", ""), "")

    def test_mensagem_simples(self):
        err = Exception("401 Client Error: ... url ...")
        err.response = FakeResp(401)
        msg = log_failure_message(err)
        self.assertIn("pareamento", msg)
        self.assertNotIn("url", msg)
        self.assertIn("internet", log_failure_message(Exception("dns")))


if __name__ == "__main__":
    unittest.main()


class TestLogTail(unittest.TestCase):
    def test_linhas_novas_aparecem_e_cabe_no_coletor(self):
        from entregador.app_rules import format_log_tail
        lines = [f"tentativa velha {i} " + "x" * 150
                 for i in range(200)] + ["LINHA NOVA v19"]
        out = format_log_tail(lines, header="ESTADO: ligado")
        self.assertLessEqual(len(out), 12000)
        self.assertTrue(out.startswith("ESTADO: ligado"))
        self.assertIn("LINHA NOVA v19", out)   # o rabo, nao a cabeca
        self.assertNotIn("tentativa velha 0 ", out)

    def test_repetidas_resumidas(self):
        from entregador.app_rules import format_log_tail
        out = format_log_tail(["erro 403"] * 35 + ["outra"])
        self.assertIn("erro 403 (x35)", out)
