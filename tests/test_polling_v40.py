import unittest
from pathlib import Path

from entregador.background import CHECK_INTERVAL, poll_delay

ROOT = Path(__file__).resolve().parents[1]


class TestPollingV40(unittest.TestCase):
    def test_fila_cinco_segundos_ligado(self):
        self.assertEqual(CHECK_INTERVAL, 5)
        self.assertEqual(poll_delay(0), 5)
        self.assertEqual(poll_delay(-1), 5)

    def test_erro_offline_backoff_sem_martelar(self):
        self.assertEqual(
            [poll_delay(n) for n in (1, 2, 3, 4, 5, 99)],
            [15, 30, 60, 120, 300, 300])

    def test_estimativa_requisicoes_dia_um_vigia(self):
        # Teto teórico de um único vigia ligado 24h, sem contar o
        # tempo da própria requisição: antes 30s, v40 5s.
        self.assertEqual(86400 // 30, 2880)
        self.assertEqual(86400 // CHECK_INTERVAL, 17280)

    def test_servico_e_fallback_usam_mesmo_ritmo(self):
        service = (ROOT / "service.py").read_text(encoding="utf-8")
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn(
            "sleep_interruptible(poll_delay(0, proven))", service)
        self.assertIn("sleep_interruptible(poll_delay(errors))", service)
        self.assertIn(
            "poll_delay(errors, self._gmail_is_proven())", main)
        # Login Sigma recusado continua protegido em 30s: acelerar
        # a fila não pode virar martelada de login no painel.
        self.assertEqual(main.count("time.sleep(30)"), 2)

    def test_painel_aberto_nao_consulta_fila(self):
        service = (ROOT / "service.py").read_text(encoding="utf-8")
        main = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("should_run(", service)
        self.assertIn("sleep_interruptible(5)", service)
        self.assertIn("painel aberto: fila espera", main)


if __name__ == "__main__":
    unittest.main()
