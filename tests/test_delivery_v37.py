"""v37 — log real (2026-12-15 00:56, v36 no aparelho):
pedido pré-pago username=lihwilliannn, e-mail suporte.
Revenda lihwilliannn não existe no painel (a existente é
outra), caiu na criação com credits=5 e o painel recusou
400 {"message":"Você não pode criar um revenda com menos
de 10 créditos"} — com acento ESCAPADO no JSON cru
(cr\\u00e9ditos). O retry pra 10 buscava "credit" no texto
sem decodificar o escape: nunca casou, nunca reenviou.
Correções: norm() decodifica \\uXXXX; identidade da revenda
por username/e-mail/WhatsApp sem duplicar e sem entregar
conta de outra pessoa; payload da criação no log.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.errors import DeliveryError
from entregador.lojinha import Lojinha
from entregador.rules import norm
from entregador.sigma import SigmaClient, fields_from_422
from entregador.state import State

# Erro EXATO do painel, como chegou no log (JSON cru).
MSG_MIN10 = ('Painel POST /api/resellers -> 400: '
             '{"message":"Voc\\u00ea n\\u00e3o pode criar um '
             'revenda com menos de 10 cr\\u00e9ditos"}')

ORDER = {"id": "a3492df1-22d7-429f-ae23-40effcda8dd5",
         "product": "revenda", "plan": "pre1",
         "username": "lihwilliannn",
         "email": "xprosoftwaresuporte@gmail.com",
         "phone": "5566981552536"}


class FakeSigma(SigmaClient):
    """Painel réplica: criação exige mínimo 10 (erro escapado),
    remove-credits provado na v36."""

    def __init__(self, rows=None):
        super().__init__()
        self.rows = [dict(r) for r in (rows or [])]
        self.posts = []
        self.diag = []
        self.on_diag = self.diag.append
        self.reset = None
        self._last_resellers = [dict(r) for r in self.rows]
        self._bundle_texts = [
            'api.post(`/resellers/${id}/remove-credits`,'
            '{credits:qtd});t("RemoveCredits");'
            't("CurrentBalance");t("AfterRemoval")']
        self._discovered = True

    def list_resellers(self):
        rows = [dict(r) for r in self.rows]
        self._last_resellers = rows
        return rows

    def reset_reseller_password(self, row, password,
                                defaults=None):
        self.reset = (row, password)
        return {"data": {"id": row.get("id")}}

    def call(self, method, path, body=None):
        body = dict(body or {})
        self.posts.append((method, path, body))
        if method == "POST" and path == "/resellers":
            if (body.get("credits") or 0) < 10:
                raise DeliveryError("api", MSG_MIN10,
                                    status=400)
            row = {"id": 77, "username": body["username"],
                   "credits": body["credits"],
                   "role": "reseller",
                   "email": body.get("email") or "",
                   "whatsapp": body.get("whatsapp") or ""}
            self.rows.append(row)
            return {"data": dict(row)}
        if path.endswith("/remove-credits"):
            rid = path.split("/")[2]
            for row in self.rows:
                if str(row["id"]) == rid:
                    row["credits"] -= body["credits"]
            return {"ok": True}
        if path.endswith("/add-credits"):
            rid = path.split("/")[2]
            for row in self.rows:
                if str(row["id"]) == rid:
                    row["credits"] += body["credits"]
            return {"ok": True}
        raise DeliveryError("api", "404", status=404)


class TestV37(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = State(Path(self.tmp.name) / "s.db")

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, sigma):
        return Engine(self.state, sigma, Lojinha("s"))

    def test_norm_decodifica_acento_escapado(self):
        self.assertEqual(norm(MSG_MIN10).count("creditos"), 1)
        self.assertIn("credit", norm(MSG_MIN10))
        self.assertEqual(norm("Créditos"), "creditos")

    def test_fields_422_com_acento_escapado(self):
        exc = DeliveryError(
            "api", '{"message":"\\u00c9 obrigat\\u00f3ria a '
            'indica\\u00e7\\u00e3o para o campo status."}',
            status=422)
        self.assertEqual(fields_from_422(exc), ["status"])

    def test_pedido_travado_cria_10_remove_5_entrega(self):
        # Réplica do pedido real: revenda existente é OUTRA
        # (eu3419, outro e-mail/WhatsApp) — não reaproveita,
        # cria lihwilliannn, sobe pra 10 no 400 escapado,
        # remove excedente e entrega saldo 5.
        sigma = FakeSigma(rows=[{
            "id": "VdWXEza13q", "username": "eu3419",
            "credits": 5, "role": "reseller",
            "email": "principal@exemplo.com",
            "whatsapp": "5566996209039"}])
        r = self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertEqual(r["u"], "lihwilliannn")
        self.assertFalse(r["reused"])
        creates = [p for p in sigma.posts
                   if p[1] == "/resellers"]
        self.assertEqual([c[2]["credits"] for c in creates],
                         [5, 10])
        row = next(x for x in sigma.rows
                   if x["username"] == "lihwilliannn")
        self.assertEqual(row["credits"], 5)
        # Existente intocada.
        self.assertEqual(sigma.rows[0]["credits"], 5)
        self.assertIsNone(sigma.reset)
        # Payload no log, sem senha.
        diag = "\n".join(sigma.diag)
        self.assertIn("Criando revenda lihwilliannn com 5 "
                      "créditos", diag)
        self.assertIn("Criando revenda lihwilliannn com 10 "
                      "créditos", diag)
        self.assertNotIn(r["p"], diag)

    def test_cliente_novo_cria_e_entrega(self):
        sigma = FakeSigma()
        order = dict(ORDER, username="novocliente",
                     email="novo@exemplo.com")
        r = self.engine(sigma).deliver_reseller(order)
        self.assertEqual(r["u"], "novocliente")
        self.assertEqual(sigma.rows[0]["credits"], 5)

    def test_volta_mesmo_username_mesmo_email_reaproveita(self):
        sigma = FakeSigma(rows=[{
            "id": 5, "username": "lihwilliannn", "credits": 5,
            "role": "reseller",
            "email": "xprosoftwaresuporte@gmail.com",
            "whatsapp": "5566981552536"}])
        r = self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertTrue(r["reused"])
        self.assertEqual(
            [p for p in sigma.posts if p[1] == "/resellers"],
            [])

    def test_volta_username_diferente_mesmo_email(self):
        # Mesmo e-mail, username digitado outro: reaproveita a
        # conta existente, não duplica identidade.
        sigma = FakeSigma(rows=[{
            "id": 5, "username": "contaantiga", "credits": 5,
            "role": "reseller",
            "email": "xprosoftwaresuporte@gmail.com"}])
        r = self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertTrue(r["reused"])
        self.assertEqual(r["u"], "contaantiga")
        self.assertEqual(len(sigma.rows), 1)

    def test_username_tomado_outro_email_nao_entrega(self):
        # Username existe com e-mail de outra pessoa: NÃO
        # redefine senha, NÃO entrega, NÃO cria outra.
        sigma = FakeSigma(rows=[{
            "id": 5, "username": "lihwilliannn", "credits": 5,
            "role": "reseller",
            "email": "outrapessoa@exemplo.com",
            "whatsapp": "5566981552536"}])
        with self.assertRaises(DeliveryError) as ctx:
            self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertEqual(ctx.exception.step,
                         "revenda-identidade")
        self.assertIsNone(sigma.reset)
        self.assertEqual(sigma.posts, [])
        self.assertEqual(len(sigma.rows), 1)

    def test_identidade_ambigua_para_sem_entregar(self):
        sigma = FakeSigma(rows=[
            {"id": 5, "username": "lihwilliannn",
             "credits": 5, "role": "reseller",
             "email": "a@exemplo.com"},
            {"id": 6, "username": "outraconta",
             "credits": 5, "role": "reseller",
             "email": "xprosoftwaresuporte@gmail.com"}])
        with self.assertRaises(DeliveryError) as ctx:
            self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertEqual(ctx.exception.step,
                         "revenda-identidade")
        self.assertIsNone(sigma.reset)
        self.assertEqual(sigma.posts, [])

    def test_username_sem_email_cadastrado_reaproveita(self):
        sigma = FakeSigma(rows=[{
            "id": 5, "username": "lihwilliannn", "credits": 5,
            "role": "reseller"}])
        r = self.engine(sigma).deliver_reseller(dict(ORDER))
        self.assertTrue(r["reused"])
        self.assertEqual(r["u"], "lihwilliannn")


if __name__ == "__main__":
    unittest.main()
