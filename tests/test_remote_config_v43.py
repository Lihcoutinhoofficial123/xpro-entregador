"""v43 — role provado + config remota segura sem APK novo."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.background import attempt_wait, poll_delay
from entregador.gmail_trigger import should_wake
from entregador.remote_config import (DEFAULT_CONFIG, cached_config,
                                     refresh_config,
                                     validate_config)
from entregador.sigma import SigmaClient
from entregador.state import State


class FakeLojinha:
    def __init__(self, raw=None, fail=False):
        self.raw = raw
        self.fail = fail
        self.calls = 0

    def remote_config(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("rede fora")
        return self.raw


class TestRemoteConfigV43(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "s.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_padrao_role_reseller_primeiro(self):
        cfg = validate_config(None)
        self.assertEqual(cfg["role_candidates"],
                         ["reseller", "Reseller", "Revenda"])
        sigma = SigmaClient()
        sigma._last_resellers = []
        sigma._bundle_texts = []
        roles = [a["role"] for a in sigma._role_attempts("Revenda")]
        self.assertEqual(roles[:3],
                         ["reseller", "Reseller", "Revenda"])

    def test_config_remota_muda_ordem_tempos_flags(self):
        raw = {
            "version": 2,
            "role_candidates": ["Reseller", "reseller"],
            "credit_remove_routes": [
                ["PATCH", "/resellers/{id}"],
                ["POST", "/resellers/{id}/remove-credits"]],
            "details_routes": ["/customers/{id}/details",
                               "/customers/{id}"],
            "timings": {
                "poll_fast_seconds": 10,
                "gmail_fallback_seconds": 45,
                "gmail_debounce_seconds": 10,
                "backoff_seconds": [10, 20, 40],
                "attempt_waits_seconds": [30, 120],
                "long_pause_seconds": 900,
                "config_refresh_seconds": 120,
            },
            "flags": {"gmail_trigger": False,
                      "details_fast_path": False},
            "segredo": "nao-entra",
        }
        cfg = refresh_config(self.state, FakeLojinha(raw),
                             now=1000, force=True)
        self.assertEqual(cfg["role_candidates"][:2],
                         ["Reseller", "reseller"])
        self.assertIn("Revenda", cfg["role_candidates"])
        self.assertEqual(poll_delay(0, False, cfg), 10)
        # Flag Gmail desligada: mesmo provado, volta ao rápido.
        self.assertEqual(poll_delay(0, True, cfg), 10)
        self.assertEqual(poll_delay(2, False, cfg), 20)
        self.assertEqual(attempt_wait(1, cfg), 30)
        self.assertEqual(attempt_wait(3, cfg), 900)
        self.assertFalse(should_wake(
            "com.google.android.gm", 100, 109, 10))
        self.assertTrue(should_wake(
            "com.google.android.gm", 100, 110, 10))
        sigma = SigmaClient(remote_config=cfg)
        credits = sigma._credit_candidates(
            "remove", target=5, username="teste2xpro",
            discover=False)
        self.assertEqual(
            [(c["method"], c["path"]) for c in credits[:2]],
            [("PATCH", "/resellers/{id}"),
             ("POST", "/resellers/{id}/remove-credits")])
        details = sigma._details_candidates(9)
        self.assertEqual(details[:2],
                         ["/customers/9/details",
                          "/customers/9"])
        # Cache local guarda a última boa, sem campo extra.
        self.assertEqual(cached_config(self.state), cfg)
        self.assertNotIn("segredo", cfg)
        base = Path(self.tmp.name)
        self.assertEqual(
            (base / "gmail_debounce_ms").read_text(), "10000")
        self.assertEqual(
            (base / "gmail_trigger_enabled").read_text(), "0")

    def test_valores_invalidos_caem_no_padrao(self):
        cfg = validate_config({
            "role_candidates": ["../admin", ""],
            "credit_remove_routes": [
                ["DELETE", "/resellers/{id}"],
                ["POST", "https://evil.example/resellers"],
                ["POST", "/customers/{id}"]],
            "details_routes": ["/admin/{id}", "/customers/no-id"],
            "timings": {"poll_fast_seconds": 0,
                        "backoff_seconds": [300, 15],
                        "gmail_debounce_seconds": 999},
            "flags": {"gmail_trigger": "sim"},
        })
        self.assertEqual(cfg["role_candidates"],
                         DEFAULT_CONFIG["role_candidates"])
        self.assertEqual(cfg["credit_remove_routes"],
                         DEFAULT_CONFIG["credit_remove_routes"])
        self.assertEqual(cfg["details_routes"],
                         DEFAULT_CONFIG["details_routes"])
        self.assertEqual(cfg["timings"]["poll_fast_seconds"], 5)
        self.assertEqual(cfg["timings"]["backoff_seconds"],
                         [15, 30, 60, 120, 300])
        self.assertEqual(
            cfg["timings"]["gmail_debounce_seconds"], 15)
        self.assertTrue(cfg["flags"]["gmail_trigger"])

    def test_endpoints_rotas_textos_limites_allowlist(self):
        cfg = validate_config({
            "endpoints": {
                "lojinha_base": "https://loja.xprosoftware.com.br",
                "sigma_panel_url": "https://evil.example",
                "sigma_base_paths": ["/api/v2", "../admin"],
            },
            "routes": {
                "lojinha": {"pending": "/api/fila"},
                "sigma": {"resellers": "/revendedores"},
            },
            "limits": {"max_attempts": 5,
                       "queue_batch_limit": 7},
            "flags": {"trial_enabled": False,
                      "revenda_enabled": True},
            "texts": {"watching": "Vigia remota"},
        })
        self.assertEqual(cfg["endpoints"]["lojinha_base"],
                         "https://loja.xprosoftware.com.br")
        self.assertEqual(cfg["endpoints"]["sigma_panel_url"],
                         "https://starcontrole.top")
        self.assertEqual(cfg["endpoints"]["sigma_base_paths"][0],
                         "/api/v2")
        self.assertEqual(cfg["routes"]["lojinha"]["pending"],
                         "/api/fila")
        self.assertEqual(cfg["routes"]["sigma"]["resellers"],
                         "/revendedores")
        self.assertEqual(cfg["limits"]["max_attempts"], 5)
        self.assertFalse(cfg["flags"]["trial_enabled"])
        self.assertEqual(cfg["texts"]["watching"], "Vigia remota")

    def test_falha_rede_usa_cache_e_depois_padrao(self):
        raw = {"timings": {"poll_fast_seconds": 12}}
        refresh_config(self.state, FakeLojinha(raw),
                       now=1000, force=True)
        cfg = refresh_config(self.state, FakeLojinha(fail=True),
                             now=2000, force=True)
        self.assertEqual(cfg["timings"]["poll_fast_seconds"], 12)
        outro = State(Path(self.tmp.name) / "outro.db")
        cfg = refresh_config(outro, FakeLojinha(fail=True),
                             now=2000, force=True)
        self.assertEqual(cfg, validate_config(None))


if __name__ == "__main__":
    unittest.main()
