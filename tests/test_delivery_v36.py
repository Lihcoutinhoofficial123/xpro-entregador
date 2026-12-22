"""v36 — log real (2026-12-14 22:55, v35 no aparelho):
só PATCH /resellers/{id} de candidata, respondeu e NÃO
mexeu no saldo (10); rejeitados CreditsConsumed/
CrditsConsomms/Credits (chaves i18n, sem barra); chunks
baixados: 4; falhou sem entregar. Causas: extrator de
chunk só via assets/NOME.js, descoberta parava em 24,
contexto do modal só frase PT, e edição não transfere
crédito por desenho (doc oficial: ResellerUpdate sem
credits). Agora: chunk em qualquer formato com prioridade
revenda, chave i18n é contexto do modal, caminho de
saldo/transação com id entra, corpos *_amount/*_type e
enums, log em linhas curtas sem corte.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.errors import DeliveryError
from entregador.lojinha import Lojinha
from entregador.sigma import SigmaClient
from entregador.state import State

MSG404 = ('Painel POST -> 404: {"message":'
          '"The route could not be found."}')

# Bundle principal como o do log v35: dicionário i18n +
# citação do chunk preguiçoso SEM prefixo assets/.
BUNDLE_MAIN = (
    'const textos={CreditsConsumed:"Créditos consumidos",'
    'CrditsConsomms:"x",Credits:"Créditos",'
    'RemoveCredits:"Remover créditos",'
    'CurrentBalance:"Saldo Atual",'
    'AfterRemoval:"Após Remoção"};'
    'const rotas=[()=>import("./Resellers-a1b2c3.js"),'
    '()=>import("./Customers-d4e5f6.js"),'
    '()=>import("assets/Dashboard-99.js")];'
    'const comprar=()=>api.post("/credit-purchase",'
    '{credits:10});'
)

# Chunk da tela de revendas: modal com chave i18n e chamada
# de ação específica (itens separados Adicionar/Remover).
CHUNK_RESELLERS = (
    'function Modal({id}){const t=useT();'
    'return [t("RemoveCredits"),t("CurrentBalance"),'
    't("AfterRemoval"),'
    'api.post(`/resellers/${id}/remove-credits`,'
    '{credits:qtd})];}'
)

ORDER = {"id": "3f419654-e4a6-45fb-b40a-90267462adba",
         "product": "revenda", "plan": "pre1", "username": "eu",
         "email": "compradora@exemplo.com", "phone": "6699"}


class Resp:
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status


class FakeSigma(SigmaClient):
    """Réplica: revenda do pre1 já criada (saldo 10)."""

    def __init__(self, bundle=BUNDLE_MAIN, chunks=None,
                 behavior=None, row_extra=None):
        super().__init__()
        self.posts = []
        self.diag = []
        self.on_diag = self.diag.append
        self.behavior = behavior or {}
        self.chunks = chunks or {}
        if bundle:
            self._bundle_texts = [bundle]
            self._discovered = True
        row = {"id": "VdWXEza13q", "username": "eu3419",
               "credits": 10, "role": "reseller",
               "email": "compradora@exemplo.com"}
        row.update(row_extra or {})
        self.rows = [row,
                     {"id": 11, "username": "revendaum",
                      "credits": 5, "role": "reseller"}]
        self._last_resellers = [dict(r) for r in self.rows]

    def _http(self, method, url, body=None, headers=None,
              timeout=None):
        for name, text in self.chunks.items():
            if url.endswith(name):
                return Resp(text)
        return Resp("", 404)

    def list_resellers(self):
        rows = [dict(r) for r in self.rows]
        self._last_resellers = rows
        return rows

    def find_reseller(self, username):
        for r in self.list_resellers():
            if r["username"] == username:
                return r
        return None

    def call(self, method, path, body=None):
        body = dict(body or {})
        self.posts.append((method, path, body))
        row = self.rows[0]
        mode = self.behavior.get((method, path))
        if mode == "wrong-balance":
            row["credits"] = 7
            return {"ok": True}
        if path == "/resellers/VdWXEza13q/remove-credits":
            row["credits"] -= body["credits"]
            return {"ok": True}
        if path == "/resellers/VdWXEza13q/credit-transactions":
            if body.get("transaction_type") == \
                    "REMOVE_CREDITS":
                row["credits"] -= body["credits_amount"]
                return {"ok": True}
            raise DeliveryError(
                "api", "422", status=422,
                errors={"transaction_type": ["x"]})
        if path == "/wallet/adjust":
            if body.get("type") == "debit" and \
                    body.get("reseller_id") == row["id"]:
                row["credits"] -= body["credits"]
                return {"ok": True}
            raise DeliveryError("api", "422", status=422,
                                errors={"type": ["x"]})
        if method == "PATCH" and \
                path == "/resellers/VdWXEza13q":
            # Edição real v35: responde, ignora credits.
            # Campo de saldo da linha, se vier, aplica.
            for key in ("credit_balance", "balance"):
                if key in body and \
                        self.behavior.get("edit-balance"):
                    row["credits"] = body[key]
            return {"ok": True}
        raise DeliveryError("api", MSG404, status=404)


def run_engine(sigma):
    class FakeHttp:
        def __init__(self):
            self.posts = []

        def get(self, url, headers=None, timeout=None):
            data = ({"pending": [ORDER]} if url.endswith(
                "/api/pending") else {"status": "FULFILLED"})
            return type("R", (), {
                "raise_for_status": lambda s: None,
                "json": lambda s: data})()

        def post(self, url, json=None, headers=None,
                 timeout=None):
            self.posts.append((url, json))
            return type("R", (), {
                "raise_for_status": lambda s: None})()

    tmp = tempfile.TemporaryDirectory()
    state = State(Path(tmp.name) / "s.db")
    state.set(f"revenda-pass:{ORDER['id']}", "Star1234")
    state.set(f"revenda-user:{ORDER['id']}", "eu3419")
    http = FakeHttp()
    eng = Engine(state, sigma, Lojinha("s", http))
    result = eng.run_once()
    tmp.cleanup()
    return result, http


class TestV36(unittest.TestCase):
    def test_chunk_sem_prefixo_assets_eh_baixado(self):
        names = SigmaClient._chunk_names(BUNDLE_MAIN)
        self.assertIn("assets/Resellers-a1b2c3.js", names)
        self.assertIn("assets/Customers-d4e5f6.js", names)
        self.assertIn("assets/Dashboard-99.js", names)
        # Revenda primeiro na fila.
        ordered = sorted(names,
                         key=SigmaClient._chunk_priority)
        self.assertTrue(ordered[0].startswith(
            "assets/Resellers-"))

    def test_log_v35_chunk_do_modal_entrega_5(self):
        # Fase 1: só edição (ignorada, saldo 10). Fase 2:
        # chunk Resellers baixado, rota do modal abre.
        sigma = FakeSigma(chunks={
            "Resellers-a1b2c3.js": CHUNK_RESELLERS})
        result, http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        # Anti-duplicado: nenhuma criação.
        self.assertFalse(any(p[1] == "/resellers"
                             for p in sigma.posts))
        # Compra nunca chamada.
        self.assertFalse(any("purchase" in p[1]
                             for p in sigma.posts))
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        self.assertTrue(fulfill["emailBuyer"])
        diag = "\n".join(sigma.diag)
        self.assertIn("saldo conferido: 5", diag)
        # v41: rota provada entrega de primeira, sem chunk.
        self.assertNotIn("Chunk lido:", diag)
        self.assertIn(
            "Candidata: POST /resellers/{id}/remove-credits",
            diag)
        # Log sem corte: nenhuma linha de candidata longa.
        for line in sigma.diag:
            self.assertLessEqual(len(line), 220)

    def test_transacao_com_id_e_enum(self):
        bundle = (
            't("RemoveCredits");t("CurrentBalance");'
            'const f=(id,credits_amount)=>api.post('
            '`/resellers/${id}/credit-transactions`,'
            '{credits_amount:credits_amount,'
            'transaction_type:"REMOVE_CREDITS"});')
        sigma = FakeSigma(bundle=bundle)
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        # Sem id continua morta (404 v33).
        self.assertIsNone(SigmaClient._normalize_credit_path(
            "/resellers/credit-transactions"))
        self.assertEqual(
            SigmaClient._normalize_credit_path(
                "/resellers/{id}/credit-transactions"),
            "/resellers/{id}/credit-transactions")

    def test_wallet_adjust_contexto_i18n(self):
        bundle = (
            't("CreditsConsumed");t("AfterRemoval");'
            'const f=(reseller_id,credits)=>api.post('
            '"/wallet/adjust",{reseller_id:reseller_id,'
            'credits:credits,type:"debit"});')
        sigma = FakeSigma(bundle=bundle)
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)

    def test_edicao_campo_saldo_da_linha(self):
        sigma = FakeSigma(
            bundle='"Adicionar créditos Saldo Atual"',
            behavior={"edit-balance": True},
            row_extra={"credit_balance": 10})
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        self.assertIn("Campos de saldo na linha:",
                      "\n".join(sigma.diag))
        self.assertIn("credit_balance=10",
                      "\n".join(sigma.diag))

    def test_saldo_errado_para_sem_entregar(self):
        bundle = (
            't("RemoveCredits");'
            'const f=id=>api.post('
            '`/resellers/${id}/remove-credits`,'
            '{credits:5});')
        sigma = FakeSigma(
            bundle=bundle,
            behavior={("POST",
                       "/resellers/VdWXEza13q/"
                       "remove-credits"): "wrong-balance"})
        result, http = run_engine(sigma)
        self.assertEqual(result, 0)
        self.assertEqual(sigma.rows[0]["credits"], 7)
        self.assertFalse(any("/fulfill/" in u
                             for u, _b in http.posts))


if __name__ == "__main__":
    unittest.main()
