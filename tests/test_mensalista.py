"""Mensalista automático: leitura, snapshot e ciclo dia 03.

Modelo único (2026-12-15): adesão R$ 45, R$ 6/cliente ativo/mês,
dia 03; 1 ativo = até 3 clientes/telas no mesmo acesso. Cliente
antigo com valor legado gravado é mantido, nunca migrado sozinho.
"""
import unittest
from datetime import date, datetime

from entregador.mensalista import (
    ADESAO, CONNECTIONS_PER_ACTIVE, UNIT_VALUE, close_cycle,
    confirm_renewal, count_active_customers, is_mensalista,
    mark_overdue, note_value, read_snapshots, register_payment,
    snapshot_from_row)

CYCLE = date(2027, 1, 3)


def row(**kw):
    base = {"id": "r1", "username": "revenda1", "name": "Revenda Um",
            "email": "r1@x.com", "whatsapp": "5566999999999",
            "membership_active": "YES",
            "membership_type": "PER_ACTIVE_CUSTOMER",
            "membership_cost": 6, "active_customers": 3,
            "membership_expiry_date": "2027-01-03", "status": "ACTIVE",
            "note": "Pós-pago mensalista modelo único — "
                    "R$ 6/cliente ativo"}
    base.update(kw)
    return base


class LeituraTest(unittest.TestCase):
    def test_filtra_mensalista(self):
        self.assertTrue(is_mensalista(row()))
        self.assertFalse(is_mensalista(row(membership_active="NO",
                                           membership_type="")))
        self.assertTrue(is_mensalista({"membership_type":
                                       "PER_ACTIVE_CUSTOMER"}))

    def test_modelo_unico_constantes(self):
        self.assertEqual((ADESAO, UNIT_VALUE,
                          CONNECTIONS_PER_ACTIVE), (45, 6, 3))

    def test_snapshot_ok_e_valor(self):
        snap = snapshot_from_row(row(), CYCLE)
        self.assertEqual(snap.needs_review, "")
        self.assertEqual(snap.modelo, "unico")
        self.assertEqual(snap.amount, 18)  # 3 ativos x R$ 6

    def test_cliente_antigo_legado_e_mantido_sem_migrar(self):
        # Valor antigo gravado no Sigma continua valendo pra quem
        # já estava nele: cobra no valor dele, não vira R$ 6.
        for legado, total in ((7, 21), (5, 15), (4, 12)):
            snap = snapshot_from_row(
                row(membership_cost=legado,
                    note=f"Pós-pago mensalista — R$ {legado}/cliente"),
                CYCLE)
            self.assertEqual(snap.needs_review, "", legado)
            self.assertEqual(snap.modelo, "legado")
            self.assertEqual(snap.amount, total)

    def test_um_ativo_tres_telas_conta_um(self):
        # 1 cliente ativo com 3 conexões/telas = 1 ativo = R$ 6,
        # nunca 3 ativos/R$ 18 por esse cliente.
        customers = [{"id": 1, "status": "ACTIVE", "connections": 3}]
        self.assertEqual(count_active_customers(customers, CYCLE), 1)

    def test_divergencia_campo_x_observacao(self):
        snap = snapshot_from_row(row(membership_cost=7), CYCLE)
        self.assertIn("divergente", snap.needs_review)

    def test_sem_ativos_no_campo_vai_pra_revisao(self):
        r = row()
        del r["active_customers"]
        snap = snapshot_from_row(r, CYCLE)
        self.assertIn("ativos", snap.needs_review)

    def test_valor_fora_do_modelo_unico_e_legado(self):
        snap = snapshot_from_row(
            row(membership_cost=9, note="R$ 9/cliente"), CYCLE)
        self.assertIn("fora do modelo único/legado",
                      snap.needs_review)
        self.assertEqual(snap.modelo, "")

    def test_read_snapshots_so_mensalistas(self):
        class Sigma:
            def list_resellers(self):
                return [row(), row(id="r2", username="pre1",
                                   membership_active="NO",
                                   membership_type="")]
        snaps = read_snapshots(Sigma(), CYCLE)
        self.assertEqual([s.username for s in snaps], ["revenda1"])

    def test_note_value(self):
        self.assertEqual(note_value("Pós-pago mensalista — R$ 6/cliente"), 6)
        self.assertIsNone(note_value("sem valor"))

    def test_count_active_customers(self):
        customers = [
            {"status": "ACTIVE", "expiry_date": "2027-02-01",
             "connections": 3},
            {"status": "ACTIVE", "expiry_date": "2026-12-01"},
            {"status": "DISABLED", "expiry_date": "2027-02-01"},
            {"status": "ACTIVE"},
        ]
        self.assertEqual(count_active_customers(customers, CYCLE), 2)


class CicloTest(unittest.TestCase):
    def items(self, *rows):
        return close_cycle([snapshot_from_row(r, CYCLE) for r in rows])

    def test_sem_uso_renova_direto_sem_cobrar(self):
        items = self.items(row(active_customers=0))
        item = next(iter(items.values()))
        self.assertEqual(item.state, "renewal_queued")
        self.assertEqual(item.renewal_task["reason"], "no_usage")
        self.assertEqual(item.renewal_task["target_expiry"], "2027-02-03")

    def test_com_uso_cobra_e_snapshot_repetido_nao_duplica(self):
        items = self.items(row(), row())
        self.assertEqual(len(items), 1)
        item = next(iter(items.values()))
        self.assertEqual(item.state, "charged")
        self.assertEqual(item.snap.amount, 18)

    def test_pagamento_ok_enfileira_uma_renovacao(self):
        item = next(iter(self.items(row()).values()))
        out = register_payment(item, 18, "pix1",
                               datetime(2027, 1, 3, 10, 0))
        self.assertIn("ok", out)
        self.assertEqual(item.state, "renewal_queued")
        out2 = register_payment(item, 18, "pix1",
                                datetime(2027, 1, 3, 10, 1))
        self.assertIn("duplicado", out2)

    def test_valor_divergente_vai_pra_revisao(self):
        item = next(iter(self.items(row()).values()))
        out = register_payment(item, 20, "pixX",
                               datetime(2027, 1, 3, 10, 0))
        self.assertIn("revisão", out)
        self.assertEqual(item.state, "needs_review")
        self.assertIsNone(item.renewal_task)

    def test_nao_pagou_vira_overdue_e_pagamento_atrasado_renova(self):
        item = next(iter(self.items(row()).values()))
        self.assertTrue(mark_overdue(item, datetime(2027, 1, 3, 23, 31)))
        self.assertEqual(item.state, "overdue")
        out = register_payment(item, 18, "pix2",
                               datetime(2027, 1, 4, 9, 0))
        self.assertIn("ok", out)
        self.assertEqual(item.renewal_task["reason"], "paid_late")

    def test_aparelho_desligado_mantem_fila_sem_afirmar(self):
        item = next(iter(self.items(row(active_customers=0)).values()))
        out = confirm_renewal(item, "2027-02-03", device_online=False)
        self.assertIn("aguardando aparelho", out)
        self.assertEqual(item.state, "renewal_queued")

    def test_confirmacao_so_com_prova(self):
        item = next(iter(self.items(row(active_customers=0)).values()))
        out = confirm_renewal(item, "2027-01-03")
        self.assertIn("ainda não renovou", out)
        out = confirm_renewal(item, "2027-02-03")
        self.assertIn("ok", out)
        self.assertEqual(item.state, "renewed")
        self.assertIn("duplicado", confirm_renewal(item, "2027-02-03"))

    def test_vencimento_inesperado_falha(self):
        item = next(iter(self.items(row(active_customers=0)).values()))
        out = confirm_renewal(item, "2027-03-03")
        self.assertIn("falha", out)
        self.assertEqual(item.state, "renewal_failed")


if __name__ == "__main__":
    unittest.main()


class CorrecoesNemotronTest(unittest.TestCase):
    def test_cliente_repetido_conta_um(self):
        customers = [{"id": 1, "status": "ACTIVE"},
                     {"id": 1, "status": "ACTIVE"},
                     {"id": 2, "status": "ACTIVE"}]
        self.assertEqual(count_active_customers(customers, CYCLE), 2)

    def test_observacao_com_centavos_diverge(self):
        snap = snapshot_from_row(row(note="R$ 6,50/cliente"), CYCLE)
        self.assertIn("divergente", snap.needs_review)

    def test_snapshot_duplicado_divergente_revisao(self):
        items = close_cycle([snapshot_from_row(row(), CYCLE),
                             snapshot_from_row(row(active_customers=9),
                                               CYCLE)])
        item = next(iter(items.values()))
        self.assertEqual(item.state, "needs_review")

    def test_expiry_invalido_nao_vira_data_minima(self):
        snap = snapshot_from_row(
            row(membership_expiry_date="lixo"), CYCLE)
        self.assertEqual(snap.expiry, "")
