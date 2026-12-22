import re
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.rules import (derive_user, next_due_day3, package_matches,
                              row_credits, star_password, valid_user)

ORDER = {"id": "21cacadf-f652-4876-ae49-3c55a4e7b146",
         "username": "teste willian", "email": "revendedor@exemplo.com"}


class TestRules(unittest.TestCase):
    def test_usuario_digitado_com_espaco_normaliza(self):
        self.assertEqual(derive_user(ORDER), "testewillian")
        self.assertEqual(
            derive_user({"username": "teste 2xpro",
                         "email": "outro@exemplo.com"}),
            "teste2xpro")
        self.assertTrue(valid_user(derive_user(ORDER, with_suffix=True)))

    def test_usuario_curto_completa(self):
        u = derive_user({"email": "ab@x.com", "id": "1"})
        self.assertTrue(valid_user(u), u)

    def test_senha_star(self):
        self.assertRegex(star_password(), r"^Star\d{4}$")

    def test_vencimento_dia3_futuro(self):
        self.assertEqual(next_due_day3(date(2026, 12, 13)),
                         date(2027, 1, 3))
        self.assertEqual(next_due_day3(date(2026, 12, 1)),
                         date(2026, 12, 3))
        self.assertEqual(next_due_day3(date(2026, 12, 3)),
                         date(2027, 1, 3))

    def test_pacote_duracao_casada(self):
        self.assertTrue(package_matches(
            "1 MÊS PACOTE COMPLETO 3 TELAS", 1, False))
        self.assertFalse(package_matches(
            "6 MESES PACOTE COMPLETO 3 TELAS", 1, False))
        self.assertTrue(package_matches(
            "TESTE 2 HORAS PACOTE COMPLETO", 1, True))
        self.assertFalse(package_matches(
            "1 MÊS PACOTE COMPLETO", 1, True))

    def test_saldo_varios_formatos(self):
        self.assertEqual(row_credits({"credits": "5"}), 5)
        self.assertEqual(row_credits({"balance": 5.0}), 5)
        self.assertIsNone(row_credits({}))


if __name__ == "__main__":
    unittest.main()
