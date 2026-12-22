import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.errors import DeliveryError
from entregador.lojinha import Lojinha
from entregador.rules import valid_user
from entregador.sigma import SigmaClient
from entregador.state import State

ORDER = {"id": "21cacadf-f652-4876-ae49-3c55a4e7b146",
         "product": "revenda", "plan": "pre1",
         "username": "teste willian", "email": "revendedor@exemplo.com",
         "name": "teste willian", "phone": "5566999990000"}


class FakeSigma(SigmaClient):
    def __init__(self, rows=None):
        super().__init__()
        self.rows, self.created, self.removed = rows or [], 0, []
        self.customers = 0

    def list_resellers(self):
        return [dict(r) for r in self.rows]

    def create_reseller(self, body):
        assert valid_user(body["username"])
        self.created += 1
        self.last_body = dict(body)
        row = {"id": 99, "username": body["username"],
               "credits": body["credits"]}
        self.rows.append(row)
        return {"data": dict(row)}

    def remove_credits(self, rid, credits, **kw):
        self.removed.append(credits)
        for r in self.rows:
            if r["id"] == rid:
                r["credits"] -= credits

    def add_credits(self, rid, credits, **kw):
        for r in self.rows:
            if r["id"] == rid:
                r["credits"] += credits

    def list_servers(self):
        return [{"id": 1, "name": "STAR PLAY - IPTV"}]

    def list_packages(self, server=None, require=None):
        return [{"id": 2, "name": "TESTE 2 HORAS PACOTE COMPLETO"},
                {"id": 3, "name": "1 MÊS PACOTE COMPLETO 3 TELAS"},
                {"id": 4, "name": "6 MESES PACOTE COMPLETO 3 TELAS"}]

    def reset_reseller_password(self, row_or_id, password, defaults=None):
        self.reset = (row_or_id, password)
        return {"data": {"id": 7}}

    def create_customer(self, body):
        self.customers += 1
        return {"data": {"id": 5, "username": "cli1",
                         "password": "p1",
                         "connections": body.get("connections")}}

    def customer_details(self, row):
        return row

    def set_customer_connections(self, row, target):
        return {**row, "connections": target}

    def list_customers(self):
        return []


class FakeHttp:
    def __init__(self, pending=None):
        self.fulfilled = []
        self.pending = pending

    def get(self, url, headers=None, timeout=None):
        class R:
            def __init__(s, data): s._d = data
            def raise_for_status(s): pass
            def json(s): return s._d
        if url.endswith("/api/pending"):
            return R({"pending": self.pending
                      if self.pending is not None else [dict(ORDER)]})
        return R({"status": "FULFILLED"})

    def post(self, url, json=None, headers=None, timeout=None):
        self.fulfilled.append((url, json))
        class R:
            def raise_for_status(s): pass
        return R()


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "s.db")

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, sigma):
        return Engine(self.state, sigma, Lojinha("secret", FakeHttp()))

    def test_existente_saldo5_reaproveita(self):
        sigma = FakeSigma([{"id": 1, "username": "testewillian",
                            "credits": 5}])
        self.state.set(f"revenda-pass:{ORDER['id']}", "Star1234")
        r = self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertTrue(r["reused"])
        self.assertEqual((sigma.created, sigma.removed), (0, []))

    def test_cria_10_remove_5_retry_nao_repoe(self):
        sigma = FakeSigma()
        eng = self.engine(sigma)
        eng.deliver_reseller(dict(ORDER))
        self.assertEqual(sigma.rows[0]["credits"], 5)
        sigma.rows[0]["credits"] = 3  # cliente usou 2
        eng.deliver_reseller(dict(ORDER))  # retry
        self.assertEqual(sigma.rows[0]["credits"], 3)
        self.assertEqual(sigma.created, 1)

    def test_existente_sem_senha_redefine_sem_duplicar(self):
        # v11: pre1 já existe saldo 5 sem senha salva -> redefine
        # pela sessão e entrega essa, nunca cria outra.
        sigma = FakeSigma([{"id": 1, "username": "testewillian",
                            "credits": 5}])
        r = self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertEqual(sigma.created, 0)
        self.assertEqual(r["u"], "testewillian")
        self.assertEqual(sigma.reset[0]["username"], "testewillian")
        self.assertEqual(r["p"], sigma.reset[1])

    def test_pos_pago_modelo_unico(self):
        sigma = FakeSigma()
        r = self.engine(sigma).deliver_reseller(dict(ORDER, plan="pos"))
        self.assertIn("modelo único", r["note"])
        self.assertIn("adesão R$ 45", r["note"])
        self.assertIn("R$ 6 por cliente ativo/mês", r["note"])
        self.assertIn("1 ativo = até 3 clientes/telas", r["note"])
        self.assertEqual(sigma.rows[0]["credits"], 100)
        self.assertEqual(sigma.last_body["membership_cost"], "6")
        self.assertEqual(sigma.last_body["membership_active"], "YES")
        self.assertIn("R$ 6,00/cliente ativo",
                      sigma.last_body["note"])

    def test_chave_antiga_de_pedido_nasce_no_modelo_unico(self):
        # Sem planos (2026-12-15): chave antiga de pedido é só
        # apelido de compatibilidade; revenda NOVA sempre R$ 6.
        for chave in ("1", "2", "3", "4",
                      "pos1", "pos2", "pos3", "pos4", "mensalista"):
            with self.subTest(chave=chave):
                sigma = FakeSigma()
                with tempfile.TemporaryDirectory() as tmp:
                    eng = Engine(State(Path(tmp) / "s.db"), sigma,
                                 Lojinha("secret", FakeHttp()))
                    r = eng.deliver_reseller(
                        dict(ORDER, id=f"ord-{chave}", plan=chave))
                self.assertEqual(
                    sigma.last_body["membership_cost"], "6")
                self.assertIn("modelo único", r["note"])
                self.assertNotIn("plano", r["note"].lower())

    def test_cliente_antigo_existente_nao_muda_de_modelo(self):
        # Já existe no Sigma com valor do modelo antigo: reaproveita
        # sem criar outra, sem reescrever o valor dele e sem
        # anunciar modelo único pra ele.
        sigma = FakeSigma([{"id": 1, "username": "testewillian",
                            "credits": 100, "membership_cost": 7}])
        r = self.engine(sigma).deliver_reseller(
            dict(ORDER, plan="pos"))
        self.assertEqual(sigma.created, 0)
        self.assertEqual(sigma.rows[0]["membership_cost"], 7)
        self.assertIn("modelo antigo mantido", r["note"])
        self.assertIn("R$ 7 por cliente ativo", r["note"])

    def test_lista_retry_nao_duplica(self):
        sigma = FakeSigma()
        eng = self.engine(sigma)
        order = dict(ORDER, product="app", plan="1")
        eng.deliver_customer(order)
        eng.deliver_customer(order)
        self.assertEqual(sigma.customers, 1)

    def test_fila_completa_fulfill(self):
        sigma = FakeSigma([{"id": 1, "username": "testewillian",
                            "credits": 5}])
        self.state.set(f"revenda-pass:{ORDER['id']}", "Star1234")
        http = FakeHttp()
        eng = Engine(self.state, sigma, Lojinha("secret", http))
        self.assertEqual(eng.run_once(), 1)
        self.assertEqual(http.fulfilled[0][1]["u"], "testewillian")

    def test_fulfill_manda_email_buyer_nos_tres_produtos(self):
        # v12 entregou mas o e-mail não chegou: faltava a flag
        # emailBuyer no body do fulfill (Worker só manda com ela).
        self.state.set(f"revenda-pass:{ORDER['id']}", "Star1234")
        orders = [dict(ORDER),
                  dict(ORDER, id="trial-1", product="trial", plan="2h"),
                  dict(ORDER, id="app-1", product="app", plan="1")]
        sigma = FakeSigma([{"id": 1, "username": "revendedor",
                            "credits": 5}])
        http = FakeHttp(pending=orders)
        eng = Engine(self.state, sigma, Lojinha("secret", http))
        self.assertEqual(eng.run_once(), 3)
        fulfills = [f for f in http.fulfilled
                    if "/fulfill/" in f[0]]
        self.assertEqual(len(fulfills), 3)
        for _url, body in fulfills:
            self.assertIs(body["emailBuyer"], True)


if __name__ == "__main__":
    unittest.main()


class TestLimiteTentativas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "s.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_tres_tentativas_depois_pausa_longa(self):
        import time as _time
        order = dict(ORDER, id="trial-x", product="trial", plan="2h")
        sigma = FakeSigma()
        sigma.list_servers = lambda: (_ for _ in ()).throw(
            DeliveryError("api-auth", "403"))
        eng = Engine(self.state, sigma,
                     Lojinha("secret", FakeHttp(pending=[order])))
        for _ in range(3):
            self.assertEqual(eng.run_once(), 0)
            data = self.state.get_json("tentativas:trial-x")
            # simula a espera vencendo pra proxima tentativa
            data["next"] = _time.time() - 1
            self.state.set_json("tentativas:trial-x", data)
        data = self.state.get_json("tentativas:trial-x")
        # apos a 3a, pausa longa agendada mesmo com next forcado:
        eng.run_once()  # esta ja e o ciclo novo (next vencido)
        data = self.state.get_json("tentativas:trial-x")
        self.assertGreater(data["next"], _time.time() + 30)
        # em pausa: nao tenta de novo (sem martelar o Sigma)
        antes = len(self.state.logs(500))
        eng.run_once()
        novas = self.state.logs(500)[antes:]
        self.assertFalse(any("entregando" in x for x in novas))
        # erro virou estado da notificacao
        self.assertTrue(self.state.get_json("notif_estado")["erro"])

    def test_desligado_nao_tenta(self):
        order = dict(ORDER, id="trial-y", product="trial", plan="2h")
        sigma = FakeSigma()
        eng = Engine(self.state, sigma,
                     Lojinha("secret", FakeHttp(pending=[order])),
                     should_continue=lambda: False)
        self.assertEqual(eng.run_once(), 0)
        self.assertEqual(sigma.customers, 0)
