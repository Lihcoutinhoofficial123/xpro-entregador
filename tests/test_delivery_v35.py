"""v35 — log real (2026-12-14 21:32, v34 no aparelho):
"Rotas de crédito no painel (bundle/mapa): nenhuma
(rótulos do modal no bundle: 67)" — achou os textos do
modal, o filtro barrou tudo e o log não dizia o quê.
Saldo intacto, pre1 na fila, nenhum e-mail. Agora:
(1) caminho rejeitado perto do modal entra no log com
motivo, sanitizado; (2) chamada dinâmica resolve pro
caminho final (concatenação, template com variável de
base, balance de revenda perto do modal); (3) edição da
revenda PATCH /resellers/{id} (rota provada v11) com
username + credits=alvo entra como candidata conhecida,
422 completa com valores existentes sem tocar em senha,
e credits recusado para sem mexer o saldo. Saldo sempre
conferido na lista; anti-duplicado reaproveitando a
revenda do pre1 já criada.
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

# Bundle como o do log v34: textos do modal (dicionário),
# compra/genéricas/oposta por perto, NENHUMA chamada do
# modal com "credit" no caminho.
BUNDLE_LOG_V34 = (
    'const textos=["Adicionar créditos","Saldo Atual",'
    '"Após Remoção","Após Adição","Remover créditos"];'
    'const comprar=()=>api.post("/credit-purchase",'
    '{credits:10});'
    'const menu=["/credits","/creditos"];'
    'const somar=id=>api.post(`/resellers/${id}/add-credits`,'
    '{credits:1});'
)

ORDER = {"id": "3f419654-e4a6-45fb-b40a-90267462adba",
         "product": "revenda", "plan": "pre1", "username": "eu",
         "email": "compradora@exemplo.com", "phone": "6699"}


class FakeSigma(SigmaClient):
    """Réplica: revenda do pre1 já criada (saldo 10)."""

    def __init__(self, bundle=BUNDLE_LOG_V34, behavior=None):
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
        mode = self.behavior.get((method, path))
        row = self.rows[0]
        if mode == "edit-422-campos" and "role" not in body:
            raise DeliveryError(
                "api", "422", status=422,
                errors={"role": ["x"], "email": ["x"]})
        if mode == "edit-delta":
            # v36: variantes de campo de saldo antes do
            # credits são ignoradas; delta só no credits.
            if "credits" in body:
                row["credits"] += body["credits"]
            return {"ok": True}
        if mode == "edit-422-credits":
            raise DeliveryError(
                "api", "422 credits minimo 10", status=422,
                errors={"credits": ["min"]})
        if method in ("PATCH", "PUT") and \
                path == "/resellers/VdWXEza13q":
            if not body.get("username"):
                raise DeliveryError(
                    "api", "username field is required",
                    status=422, errors={"username": ["x"]})
            if "credits" in body:
                row["credits"] = body["credits"]
            return {"ok": True}
        if path in ("/resellers/VdWXEza13q/credits",
                    "/resellers/VdWXEza13q/balance"):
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
    tmp.cleanup()
    return result, http


class TestV35(unittest.TestCase):
    def test_log_v34_sem_modal_entrega_pela_edicao(self):
        sigma = FakeSigma()
        result, http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        # Anti-duplicado: nenhuma criação, só a edição.
        self.assertFalse(any(p[1] == "/resellers"
                             for p in sigma.posts))
        edit = [p for p in sigma.posts if p[0] == "PATCH"]
        # v36: variantes de saldo antes, credits por último.
        self.assertEqual(edit[-1][2],
                         {"username": "eu3419", "credits": 5})
        # Compra/genérica/oposta nunca foram chamadas.
        self.assertFalse(any(
            "purchase" in p[1] or p[1] in ("/credits",)
            or "add-credits" in p[1] for p in sigma.posts))
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        self.assertTrue(fulfill["emailBuyer"])
        diag = "\n".join(sigma.diag)
        self.assertIn("saldo conferido: 5", diag)
        # Rejeitados no log, com motivo e sem dado pessoal.
        self.assertIn("Rejeitado: /credit-purchase "
                      "(compra/billing/historico)", diag)
        self.assertIn("Rejeitado: /credits "
                      "(rota-morta-404)", diag)
        self.assertIn("sentido-oposto", diag)
        self.assertNotIn("compradora@exemplo.com", diag)

    def test_concatenacao_resolve_caminho_final(self):
        bundle = (
            '"Adicionar créditos Saldo Atual Após Remoção"'
            'const ajustar=(id,credits,type)=>api.post('
            '"/resellers/" + id + "/credits",'
            '{credits:credits,type:type});')
        sigma = FakeSigma(bundle=bundle)
        paths = [c["path"] for c in sigma._credit_candidates(
            "remove", target=5, username="eu3419")]
        # v41: provada primeiro; concatenação do modal é reserva.
        self.assertEqual(paths[0],
                         "/resellers/{id}/remove-credits")
        self.assertIn("/resellers/{id}/credits", paths)
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        # Modal de verdade antes da edição.
        self.assertFalse(any(p[0] == "PATCH"
                             for p in sigma.posts))

    def test_template_com_variavel_de_base(self):
        bundle = (
            '"Adicionar créditos Saldo Atual Após Remoção"'
            'const ajustar=(id,credits,type)=>api.post('
            '`${baseUrl}/resellers/${id}/credits`,'
            '{credits:credits,type:type});')
        sigma = FakeSigma(bundle=bundle)
        paths = [c["path"] for c in sigma._credit_candidates(
            "remove", target=5, username="eu3419")]
        self.assertIn("/resellers/{id}/credits", paths)
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)

    def test_balance_de_revenda_perto_do_modal(self):
        bundle = (
            '"Adicionar créditos Saldo Atual Após Remoção"'
            'const ajustar=(id,credits,type)=>api.post('
            '`/resellers/${id}/balance`,'
            '{credits:credits,type:type});')
        sigma = FakeSigma(bundle=bundle)
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        self.assertFalse(any(p[0] == "PATCH"
                             for p in sigma.posts))

    def test_edicao_422_completa_sem_tocar_senha(self):
        sigma = FakeSigma(behavior={
            ("PATCH", "/resellers/VdWXEza13q"):
                "edit-422-campos"})
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.rows[0]["credits"], 5)
        edits = [p[2] for p in sigma.posts if p[0] == "PATCH"]
        completo = [b for b in edits
                    if b.get("credits") == 5
                    and b.get("role") == "reseller"]
        self.assertTrue(completo)
        self.assertEqual(completo[-1]["email"],
                         "compradora@exemplo.com")
        for body in edits:
            self.assertNotIn("password", body)

    def test_edicao_credits_recusado_saldo_intacto(self):
        sigma = FakeSigma(behavior={
            ("PATCH", "/resellers/VdWXEza13q"):
                "edit-422-credits"})
        result, http = run_engine(sigma)
        self.assertEqual(result, 0)
        self.assertEqual(sigma.rows[0]["credits"], 10)
        self.assertFalse(any("/fulfill/" in u
                             for u, _b in http.posts))
        self.assertIn("Edição da revenda recusou credits=5",
                      "\n".join(sigma.diag))

    def test_edicao_delta_nao_escala_saldo(self):
        # Se credits da edição fosse delta, saldo iria 10->15:
        # para sem entregar e a edição sai das candidatas —
        # retry não pode escalar pra 20.
        sigma = FakeSigma(behavior={
            ("PATCH", "/resellers/VdWXEza13q"): "edit-delta"})
        with self.assertRaises(DeliveryError):
            sigma.remove_credits(
                "VdWXEza13q", 5, username="eu3419",
                current=10, target=5)
        self.assertEqual(sigma.rows[0]["credits"], 15)
        paths = [c["path"] for c in sigma._credit_candidates(
            "remove", target=5, username="eu3419")]
        self.assertNotIn("/resellers/{id}", paths)


if __name__ == "__main__":
    unittest.main()
