"""v44 — pausa presa zera por versão/config/reset_pauses."""
import sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.remote_config import refresh_config, validate_config
from entregador.state import State

class FakeLojinha:
    def __init__(self, raw): self.raw=raw
    def remote_config(self): return self.raw

class TestPauseResetV44(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.state=State(Path(self.tmp.name)/"s.db")
        self.state.set_json("tentativas:pedido1", {"n":2,"next":time.time()+540,"last":"role"})
        self.state.set_json("cliente-criando:pedido1", {"id":"x"})
    def tearDown(self): self.tmp.cleanup()
    def test_versao_config_maior_zera_uma_vez(self):
        refresh_config(self.state, FakeLojinha({"version":2}), now=1000, force=True)
        self.assertEqual(self.state.get_json("tentativas:pedido1", {}), {})
        self.assertEqual(self.state.get_json("cliente-criando:pedido1"), {"id":"x"})
        self.state.set_json("tentativas:pedido1", {"n":1,"next":time.time()+60})
        refresh_config(self.state, FakeLojinha({"version":2}), now=2000, force=True)
        self.assertNotEqual(self.state.get_json("tentativas:pedido1", {}), {})
    def test_nonce_reset_pauses_zera_sem_subir_versao(self):
        refresh_config(self.state, FakeLojinha({"version":1,"reset_pauses":"2026-12-22-a"}), now=1000, force=True)
        self.assertEqual(self.state.get_json("tentativas:pedido1", {}), {})
    def test_nonce_invalido_e_tempos_curtos(self):
        cfg=validate_config({"reset_pauses":"../evil","timings":{"attempt_waits_seconds":[5,5],"long_pause_seconds":5,"config_refresh_seconds":30}})
        self.assertEqual(cfg["reset_pauses"], "")
        self.assertEqual(cfg["timings"]["attempt_waits_seconds"], [5,5])
        self.assertEqual(cfg["timings"]["long_pause_seconds"], 5)
        self.assertEqual(cfg["timings"]["config_refresh_seconds"], 30)
if __name__=="__main__": unittest.main()
