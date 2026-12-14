import unittest

from entregador.background import (CHECK_INTERVAL, LONG_PAUSE,
                                   MAX_ATTEMPTS, attempt_wait,
                                   backoff_delay, crash_wait,
                                   service_alive, service_proof,
                                   should_run, ui_sync_state)


class TestBackground(unittest.TestCase):
    def test_intervalo_normal(self):
        self.assertEqual(backoff_delay(0), CHECK_INTERVAL)

    def test_backoff_cresce_e_trava(self):
        self.assertEqual([backoff_delay(n) for n in (1, 2, 3, 4, 5, 9)],
                         [30, 60, 120, 240, 300, 300])

    def test_heartbeat(self):
        self.assertTrue(service_alive(1000, 1100))
        self.assertFalse(service_alive(1000, 1200))
        self.assertFalse(service_alive(0, 1000))

    def test_crash_wait_sem_loop(self):
        self.assertEqual(crash_wait([], 1000), 0)
        self.assertEqual(crash_wait([900, 950], 1000), 0)
        self.assertEqual(crash_wait([900, 950, 990], 1000), 300)
        self.assertEqual(crash_wait([0, 10, 20], 1000), 0)  # fora da janela

    def test_should_run(self):
        self.assertTrue(should_run("1", "0"))
        # painel aberto AGORA (carimbo fresco): espera o login
        self.assertFalse(should_run("1", "1", 1000, 1100))
        # estado velho sem carimbo (v18): nao trava a vigia pra sempre
        self.assertTrue(should_run("1", "1"))
        # carimbo vencido (+10 min): painel nao esta aberto de verdade
        self.assertTrue(should_run("1", "1", 1000, 2000))
        self.assertFalse(should_run("0", "0"))   # desligado pelo Willian
        self.assertFalse(should_run("", ""))

    def test_limite_tentativas_por_pedido(self):
        self.assertEqual(attempt_wait(0), 0)
        self.assertEqual(attempt_wait(1), 60)
        self.assertEqual(attempt_wait(2), 300)
        self.assertEqual(attempt_wait(MAX_ATTEMPTS), LONG_PAUSE)
        self.assertEqual(attempt_wait(99), LONG_PAUSE)

    def test_prova_segundo_plano(self):
        # batimento avancando + notificacao ativa = provado
        ok, _ = service_proof(1000, 1010, True, 1012)
        self.assertTrue(ok)
        # caso v15/v16: escreveu um batimento e morreu (nao avancou)
        ok, motivo = service_proof(1000, 1000, False, 1010)
        self.assertFalse(ok)
        self.assertIn("parou", motivo)
        # vivo mas sem notificacao (permissao negada/canal invisivel)
        ok, motivo = service_proof(1000, 1010, False, 1012)
        self.assertFalse(ok)
        self.assertIn("notificação", motivo)
        # nenhum sinal
        self.assertFalse(service_proof(0, 0, False, 1010)[0])
        # batimento velho
        self.assertFalse(service_proof(100, 110, True, 1010)[0])

    def test_sincronia_tela_v26(self):
        # defeito v25: servico vivo + UI nova mostrava DESLIGADO
        self.assertEqual(ui_sync_state("1", 1000, True, 1010), "ligado")
        # heartbeat fresco prova vivo mesmo sem notificacao visivel
        self.assertEqual(ui_sync_state("1", 1000, False, 1025), "ligado")
        # heartbeat envelhecendo + notificacao na barra = ligado
        self.assertEqual(ui_sync_state("1", 1000, True, 1100), "ligado")
        # flag desligada manda, mesmo com heartbeat/notificacao residuais
        self.assertEqual(ui_sync_state("0", 1000, True, 1005),
                         "desligado")
        self.assertEqual(ui_sync_state("", 0, False, 1000), "desligado")
        # flag ligada, servico morto de verdade: retomar (religar),
        # nunca fingir ligado nem mostrar desligado
        self.assertEqual(ui_sync_state("1", 1000, False, 1200), "retomar")
        self.assertEqual(ui_sync_state("1", 0, False, 1000), "retomar")
        # notificacao residual sem heartbeat recente nao prova vivo
        self.assertEqual(ui_sync_state("1", 1000, True, 2000), "retomar")


if __name__ == "__main__":
    unittest.main()
