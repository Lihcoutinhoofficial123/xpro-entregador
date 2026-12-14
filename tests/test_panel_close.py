import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
MAIN = (Path(__file__).resolve().parents[1] / "main.py").read_text()


class TestFecharGarantido(unittest.TestCase):
    def test_botao_nao_morre_no_poll(self):
        # Bug v9: click/back numa lista truncada a cada poll (2s);
        # em ~10s o botão fechar era coletado e o clique não fazia nada.
        self.assertNotIn("self._listeners", MAIN)
        self.assertIn("self._click_listener, self._back_listener", MAIN)
        self.assertIn("self._js_callbacks = (self._js_callbacks", MAIN)

    def test_noop_ainda_fecha_a_tela(self):
        trecho = MAIN.split("def _manual_close")[1].split("def _panel_back")[0]
        self.assertIn('if result == "noop":', trecho)
        self.assertIn("self._close_panel()", trecho.split('"noop"')[1])

    def test_close_esconde_remove_destroi_isolado(self):
        trecho = MAIN.split("def _close_panel")[1].split("# --- log ---")[0]
        self.assertIn("setVisibility(8)", trecho)   # GONE primeiro
        self.assertIn("removeView", trecho)
        self.assertIn("removeAllViews", trecho)
        self.assertGreaterEqual(trecho.count("except Exception"), 3)

    def test_relogin_fica_aberto_ate_ele_fechar(self):
        # v19: abrir pra relogar fechava sozinho pelo resto da
        # sessão velha na WebView. Relogin = tudo que não é 1º login.
        trecho = MAIN.split("def open_panel")[1].split("def _listener")[0]
        self.assertIn("relogin=not first_login", trecho)
        self.assertIn("old_token=old_token", trecho)
        manual = MAIN.split("def _manual_close")[1].split("def _panel_back")[0]
        self.assertIn("session_renewed()", manual)
        self.assertIn('"unchanged"', manual)

    def test_dashboard_nao_espera_identidade(self):
        trecho = MAIN.split("def _on_panel")[1].split("def _panel_verdict")[0]
        self.assertIn("_empty_identity()", trecho)
        self.assertNotIn("or self._checking:\n            return\n        token", trecho)


if __name__ == "__main__":
    unittest.main()
