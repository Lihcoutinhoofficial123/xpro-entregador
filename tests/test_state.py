import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.state import State


class TestState(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.db"
        self.state = State(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_kv_sobrevive_reabrir(self):
        self.state.set("revenda-pass:1", "Star1234")
        self.assertEqual(State(self.path).get("revenda-pass:1"), "Star1234")

    def test_sessao_amarrada_ao_email(self):
        self.state.save_session("a@x.com", {"s": "1"}, "tok")
        self.assertEqual(self.state.load_session("a@x.com"),
                         ({"s": "1"}, "tok"))
        self.assertEqual(self.state.load_session("b@x.com"), ({}, ""))
        self.assertTrue(self.state.has_session("A@x.com"))
        self.assertFalse(self.state.has_session("b@x.com"))

    def test_login_novo_zera_tentativas_e_acorda_fila(self):
        # Trial em pausa (2/3, sessão recusada): relogou, contador
        # zera e a vigia acorda na hora — sem esperar pausa/ciclo.
        self.state.set_json("tentativas:227cc5fe",
                            {"failures": 2, "next": 9999999999})
        self.state.set_json("tentativas:outro", {"failures": 3})
        self.state.set("needs_human", "1")
        self.state.set_json("notif_estado", {"erro": True})
        self.state.save_session("a@x.com", {"s": "2"}, "tok-novo")
        stamp = self.state.get("sigma_session_at")
        self.assertTrue(stamp)
        self.state.session_renewed()
        self.assertEqual(self.state.get_json("tentativas:227cc5fe"), None)
        self.assertEqual(self.state.get_json("tentativas:outro"), None)
        self.assertEqual(self.state.get("needs_human"), "0")
        self.assertEqual(self.state.get_json("notif_estado"), {})
        self.assertTrue(self.state.get("queue_wake_at"))
        # Sessão nova substitui a velha de verdade.
        self.assertEqual(self.state.load_session("a@x.com"),
                         ({"s": "2"}, "tok-novo"))

    def test_log_apagar_nao_apaga_estado(self):
        self.state.set("k", "v")
        self.state.log("oi")
        self.state.clear_log()
        self.assertEqual(self.state.logs(), [])
        self.assertEqual(self.state.get("k"), "v")

    def test_threads_juntas(self):
        def work(n):
            for i in range(50):
                self.state.set(f"k{n}", str(i))
                self.state.log(f"m{n}-{i}")
        threads = [threading.Thread(target=work, args=(n,))
                   for n in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(self.state.logs(500)), 200)


if __name__ == "__main__":
    unittest.main()
