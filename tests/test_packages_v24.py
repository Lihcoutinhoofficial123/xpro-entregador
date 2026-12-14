"""v24 — log real v23: pacotes vieram aninhados no servidor
(65), mas "Pacote com duração casada não achei" pro trial.
Causa: nome real é "2HR - TESTE COMPLETO" (sem "pacote") e a
regra antiga exigia "pacote completo". Correção: reconhecimento
por nome/duração/tipo com score, log nome/duração dos aninhados,
reservas unidas e rota /Trial do mapa como última leitura.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.rules import (choose_package, package_matches,
                              package_score, packages_diag_lines)
from entregador.state import State
from test_packages_v23 import PanelV22Fake
from test_trial_route import ORDER, Resp, client

NESTED_65 = (
    [{"id": 100 + i, "name": f"{1 + i % 6} MÊS PACOTE COMPLETO"}
     for i in range(58)]
    + [{"id": 1, "name": "12HR - TESTE SSIPTV"},
       {"id": 2, "name": "2HR - TESTE SEM ADULTO"},
       {"id": 3, "name": "4HR - TESTE COMPLETO"},
       {"id": 4, "name": "TESTE 2 HORAS"},
       {"id": 42, "title": "TESTE COMPLETO", "type": "trial",
        "duration": {"value": 120, "unit": "minutos"}},
       {"id": 43, "name": "2HR - TESTE COMPLETO"},
       {"id": 44, "name": "1 MÊS - PACOTE COMPLETO 3 TELAS"}])


class TestPackageScoreV24(unittest.TestCase):
    def test_nome_real_2hr_sem_pacote(self):
        self.assertTrue(package_matches("2HR - TESTE COMPLETO",
                                        1, True))
        self.assertFalse(package_matches("12HR - TESTE SSIPTV",
                                         1, True))
        self.assertFalse(package_matches(
            "2HR - TESTE SEM ADULTO", 1, True))
        self.assertFalse(package_matches("4HR - TESTE COMPLETO",
                                         1, True))

    def test_formatos_variados_duracao_tipo(self):
        rows = [
            {"id": 1, "title": "Teste rápido", "type": "trial",
             "category": "Completo", "duration_hours": 2},
            {"id": 2, "name": "Completo", "is_trial": True,
             "duration": "2 horas"},
            {"id": 3, "plan": {"name": "TESTE COMPLETO"},
             "trial_hours": "2"},
            {"id": 4, "name": "TESTE COMPLETO",
             "duration": 2, "duration_unit": "horas"},
            {"id": 5, "name": "TESTE COMPLETO",
             "duration_minutes": 120},
        ]
        for row in rows:
            self.assertGreaterEqual(package_score(row, 1, True),
                                    90, row)

    def test_duracao_contradizendo_barra(self):
        self.assertEqual(package_score(
            {"id": 1, "name": "2HR - TESTE COMPLETO",
             "duration_hours": 4}, 1, True), 0)
        self.assertEqual(package_score(
            {"id": 2, "name": "TESTE COMPLETO", "type": "trial",
             "duration_days": 1}, 1, True), 0)
        self.assertEqual(package_score(
            {"id": 3, "name": "1 MÊS PACOTE COMPLETO",
             "duration_months": 6}, 1, False), 0)

    def test_completo_vence_e_sem_completo_nao_entrega(self):
        rows = [{"id": 4, "name": "TESTE 2 HORAS"},
                {"id": 43, "name": "2HR - TESTE COMPLETO"}]
        self.assertEqual(choose_package(rows, 1, True)["id"], 43)
        # Sem "completo" em campo nenhum não entrega (pode ser
        # variante sem adulto/internacional sem marcador).
        self.assertIsNone(choose_package(rows[:1], 1, True))
        self.assertIsNone(choose_package(
            [{"id": 1, "name": "12HR - TESTE SSIPTV"}], 1, True))
        # Completo só na descrição conta como evidência.
        self.assertEqual(choose_package(
            [{"id": 5, "name": "2HR - TESTE",
              "description": "Pacote completo"}], 1, True)["id"], 5)

    def test_pago_duracao_em_campo_e_3_telas(self):
        rows = [
            {"id": 7, "name": "1 MÊS - PACOTE COMPLETO - 1 TELA"},
            {"id": 8, "name": "1 MÊS - PACOTE COMPLETO 3 TELAS"},
            {"id": 9, "name": "PACOTE COMPLETO",
             "duration_months": 1},
            {"id": 10, "name": "12 MESES PACOTE COMPLETO"},
        ]
        self.assertEqual(choose_package(rows, 1, False)["id"], 8)
        self.assertEqual(choose_package(rows[2:], 1, False)["id"], 9)

    def test_diag_linhas_curtas_sem_sensivel(self):
        lines = packages_diag_lines(NESTED_65, "Pacotes aninhados")
        self.assertTrue(all(len(line) <= 220 for line in lines))
        joined = "\n".join(lines)
        self.assertIn("2HR - TESTE COMPLETO", joined)
        self.assertIn("dur=2h", joined)
        self.assertIn("/65", joined)


class PanelV23Fake(PanelV22Fake):
    """Como no aparelho v23: rotas de pacote recusam/HTML,
    servidor traz 65 pacotes aninhados, mapa tem /Trial."""

    def get(self, url, headers=None, timeout=None):
        if url.endswith("/assets/app.js"):
            return Resp(200, 'a.get("/api/customers");'
                             'b="/Plan";c="/Servers";d="/Packages";'
                             'e="/Trial";f="/Bouquets"')
        return super().get(url, headers=headers, timeout=timeout)

    def request(self, method, url, json=None, headers=None,
                timeout=None):
        path = url.split("starcontrole.top", 1)[-1]
        if method == "GET" and path == "/api/server":
            self.calls.append((method, url, json))
            return Resp(200, data={"data": [
                {"id": 3, "name": "STAR PLAY - IPTV",
                 "packages": NESTED_65}]})
        if method == "GET" and path in ("/api/bouquets",
                                        "/api/Trial", "/api/trial"):
            self.calls.append((method, url, json))
            return Resp(404, data={"message": "not found"})
        return super().request(method, url, json=json,
                               headers=headers, timeout=timeout)


class TestNestedTrialV24(unittest.TestCase):
    def test_trial_entrega_dos_65_aninhados(self):
        s = PanelV23Fake()
        diags = []
        state = State(Path(tempfile.mkdtemp()) / "t.db")

        class LojinhaFake:
            def pending(self):
                return []

        engine = Engine(state, client(s, on_diag=diags.append),
                        LojinhaFake())
        result = engine.deliver_customer(dict(ORDER), trial=True)
        self.assertEqual(result["user"], "teste1abc")
        self.assertEqual(len(s.customers), 1)
        # Vencedor é um dos dois completos 2h, nunca o decoy.
        self.assertIn(s.create_bodies[-1]["package_id"],
                      ("42", "43"))
        self.assertEqual(s.create_bodies[-1]["connections"], 1)  # v25: trial = 1 conexão (ordem do Willian)
        joined = "\n".join(diags + state.logs(100))
        self.assertIn("aninhados no servidor (packages: 65)",
                      joined)
        self.assertIn("Pacotes aninhados", joined)
        self.assertIn("2HR - TESTE COMPLETO", joined)
        self.assertIn("Pacote escolhido:", joined)

    def test_aninhado_dict_de_linhas(self):
        s = PanelV23Fake()
        c = client(s)
        server = {"id": 3, "name": "STAR PLAY - IPTV",
                  "packages": {"data": [
                      {"id": 43, "name": "2HR - TESTE COMPLETO"}]}}
        rows = c.list_packages(
            server,
            require=lambda r: package_score(r, 1, True) >= 80)
        self.assertEqual(rows[0]["id"], 43)


if __name__ == "__main__":
    unittest.main()
