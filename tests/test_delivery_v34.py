"""v34 — log real (2026-12-14 21:18, v33 no aparelho):
candidatas genéricas /Credits, /credits, /creditos e
/resellers/credit-transactions deram 404, e a fila caiu em
POST /api/credit-purchase -> 500 "Este painel está sendo
atualizado. Tente novamente em 10 minutos." Compra de
créditos pra si e billing não são o modal de ajustar a
sub-revenda. Agora: compra/billing/pedido/pagamento nunca
entram; candidata só com contexto real do modal (Saldo
Atual/Após Remoção perto), caminho de revenda ou corpo
id+tipo; 500 de painel atualizando = pausa de 10 min sem
contar tentativa; saldo conferido na lista antes de
entregar; anti-duplicado reaproveitando a revenda do pre1.
"""
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from entregador.engine import Engine
from entregador.errors import DeliveryError, is_panel_updating
from entregador.lojinha import Lojinha
from entregador.sigma import SigmaClient
from entregador.state import State

MSG500 = ('Painel POST /api/credit-purchase -> 500: '
          '{"message":"Este painel está sendo atualizado. '
          'Tente novamente em 10 minutos."}')
MSG404 = ('Painel POST /api/credits -> 404: {"message":'
          '"The route credits could not be found."}')

# Bundle como o real: compra/billing/genéricas espalhadas e
# o modal de verdade com a chamada perto dos rótulos.
BUNDLE_REAL = (
    'const comprar=()=>api.post("/credit-purchase",'
    '{credits:10});'
    'const fatura=()=>api.post("/billing/credit-orders",{});'
    'const dominio=()=>api.post('
    '"/billing/domain-registration-credits",{});'
    'const menu=["/Credits","/credits","/creditos"];'
    'const extrato=()=>api.put('
    '"/resellers/credit-transactions",{});'
    'function Modal(){return "Adicionar créditos Saldo '
    'Atual Após Remoção Após Adição Confirmar"}'
    'const ajustar=(id,credits,type)=>api.post('
    '`/resellers/${id}/credits`,{credits:credits,type:type});'
)

ORDER = {"id": "3f419654-e4a6-45fb-b40a-90267462adba",
         "product": "revenda", "plan": "pre1", "username": "eu",
         "email": "compradora@exemplo.com", "phone": "6699"}


class FakeSigma(SigmaClient):
    """Réplica: revenda do pre1 já criada (saldo 10)."""

    def __init__(self, bundle=BUNDLE_REAL, behavior=None):
        super().__init__()
        self.posts = []
        self.diag = []
        self.on_diag = self.diag.append
        self.behavior = behavior or {}
        if bundle:
            self._bundle_texts = [bundle]
            self._discovered = True
        self.rows = [
            {"id": "VdWXEza13q", "username": "eu3419",
             "credits": 10, "role": "reseller",
             "email": "compradora@exemplo.com"},
            {"id": 11, "username": "revendaum", "credits": 5,
             "role": "reseller"},
        ]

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
        mode = self.behavior.get(path)
        if mode == "atualizando":
            raise DeliveryError("api", MSG500, status=500)
        if mode == "500-sem-mexer":
            raise DeliveryError(
                "api", "Painel POST -> 500: erro interno",
                status=500)
        if mode == "404":
            raise DeliveryError("api", MSG404, status=404)
        if path == "/resellers/VdWXEza13q/credits":
            row = self.rows[0]
            if body.get("type") == "remove":
                row["credits"] -= body["credits"]
            elif body.get("type") == "add":
                row["credits"] += body["credits"]
            else:
                raise DeliveryError("api", "422", status=422,
                                    errors={"type": ["x"]})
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
    attempts = state.get_json(f"tentativas:{ORDER['id']}", {})
    logs = state.logs(500)
    tmp.cleanup()
    return result, http, attempts, logs


class TestV34(unittest.TestCase):
    def test_compra_billing_e_genericas_fora_do_modal(self):
        sigma = FakeSigma()
        paths = [c["path"] for c in
                 sigma._credit_candidates("remove")]
        self.assertEqual(paths, [
            "/resellers/{id}/remove-credits",
            "/resellers/{id}/credits"])
        for fora in ("/credit-purchase",
                     "/billing/credit-orders",
                     "/billing/domain-registration-credits",
                     "/Credits", "/credits", "/creditos",
                     "/resellers/credit-transactions"):
            self.assertNotIn(fora, paths)

    def test_pre1_reaproveita_ajusta_e_entrega(self):
        sigma = FakeSigma()
        result, http, _att, _logs = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        # Anti-duplicado: nenhuma criação, só o ajuste.
        self.assertFalse(any(p[1] == "/resellers"
                             for p in sigma.posts))
        # Compra/billing nunca foram chamadas.
        self.assertFalse(any("purchase" in p[1]
                             or "billing" in p[1]
                             for p in sigma.posts))
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        self.assertTrue(fulfill["emailBuyer"])
        self.assertIn("saldo conferido: 5",
                      "\n".join(sigma.diag))

    def test_500_atualizando_pausa_10_min(self):
        sigma = FakeSigma(behavior={
            "/resellers/VdWXEza13q/credits": "atualizando"})
        antes = time.time()
        result, http, attempts, logs = run_engine(sigma)
        self.assertEqual(result, 0)
        # Nada entregue, saldo intacto, sem fulfill/e-mail.
        self.assertEqual(sigma.rows[0]["credits"], 10)
        self.assertFalse(any("/fulfill/" in u
                             for u, _b in http.posts))
        # Pausa de 10 min, sem contar tentativa.
        self.assertEqual(attempts.get("n"), 0)
        espera = attempts.get("next", 0) - antes
        self.assertGreaterEqual(espera, 590)
        self.assertLessEqual(espera, 620)
        self.assertIn("pausa de 10 min", "\n".join(logs))

    def test_500_sem_mexer_tenta_proxima_conhecida(self):
        bundle = (
            'const a=id=>api.post(`/resellers/${id}/credits/'
            'remove-credits`,{credits:1});'
            '"Adicionar créditos Saldo Atual Após Remoção"'
            'const b=(id,credits,type)=>api.post('
            '`/resellers/${id}/credits`,'
            '{credits:credits,type:type});')
        sigma = FakeSigma(bundle=bundle, behavior={
            "/resellers/VdWXEza13q/credits/remove-credits":
                "500-sem-mexer"})
        result, _http, _att, _logs = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        self.assertIn("500 sem mexer no saldo",
                      "\n".join(sigma.diag))

    def test_is_panel_updating(self):
        self.assertTrue(is_panel_updating(
            DeliveryError("api", MSG500, status=500)))
        self.assertFalse(is_panel_updating(
            DeliveryError("api", "500 erro interno",
                          status=500)))
        self.assertFalse(is_panel_updating(
            DeliveryError("api", MSG500, status=404)))


if __name__ == "__main__":
    unittest.main()
