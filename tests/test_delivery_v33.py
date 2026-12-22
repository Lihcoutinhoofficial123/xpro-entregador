"""v33 — 404 real (2026-12-14 20:55, v32 no aparelho):
permissão destravou (role=reseller), revenda criada com 10
créditos, mas POST /api/resellers/{id}/credits/remove -> 404
"The route ... could not be found" e o pre1 ficou na fila sem
e-mails. A rota era inventada e nunca provada. Agora a rota de
créditos se aprende do bundle/mapa do painel (modal único
Adicionar créditos com tipo Remover), 2xx só vale com saldo
conferido, saldo já certo entrega direto e a criação vai com
créditos exatos do pacote.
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

MSG404 = ('Painel POST /api/resellers/VdWXEza13q/credits/remove'
          ' -> 404: {"message":"The route '
          'resellers/VdWXEza13q/credits/remove could not be '
          'found."}')

# Modal real (rótulos da automação de tela antiga) + chamada
# que a SPA faz, no formato que o bundle minificado traz.
BUNDLE_MODAL = (
    'var opts=[{value:"reseller",label:"Revenda"}];'
    'function Modal(){return "Adicionar créditos Saldo Atual '
    'Após Remoção Após Adição Confirmar"}'
    'const ajustar=(id,credits,type)=>api.post('
    '`/resellers/${id}/credits`,{credits:credits,type:type});'
    'const historico=id=>api.get(`/resellers/${id}/credits/'
    'history`);'
    'const velha=id=>api.post(`/resellers/${id}/credits/'
    'remove`,{credits:1});'
)

ORDER = {"id": "3f419654-e4a6-45fb-b40a-90267462adba",
         "product": "revenda", "plan": "pre1", "username": "eu",
         "email": "compradora@exemplo.com", "phone": "6699"}


class FakeSigma(SigmaClient):
    """Réplica: revenda do pre1 já criada (saldo 10), rota
    inventada 404, rota do modal ajusta com tipo."""

    def __init__(self, rows=None, bundle=BUNDLE_MODAL,
                 routes=None, credit_routes=None,
                 create_min10=False):
        super().__init__()
        self.posts = []
        self.diag = []
        self.on_diag = self.diag.append
        self.create_min10 = create_min10
        self.credit_routes = credit_routes  # path -> comportamento
        if bundle:
            self._bundle_texts = [bundle]
            self._discovered = True
        if routes is not None:
            self._routes = routes
            self._discovered = True
        self.rows = rows if rows is not None else [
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

    def _row(self, rid):
        for r in self.rows:
            if str(r["id"]) == str(rid):
                return r
        return None

    def call(self, method, path, body=None):
        body = dict(body or {})
        if method == "GET":
            raise DeliveryError("api", "404", status=404)
        self.posts.append((method, path, body))
        if method == "POST" and path == "/resellers":
            if self.create_min10 and body.get("credits", 0) < 10:
                raise DeliveryError(
                    "api",
                    "Painel POST /api/resellers -> 422: "
                    '{"message":"The credits must be at least '
                    '10.","errors":{"credits":["The credits '
                    'must be at least 10."]}}',
                    status=422, errors={"credits": ["min"]})
            row = {"id": 21, "username": body["username"],
                   "credits": body["credits"],
                   "role": body.get("role")}
            self.rows.append(row)
            return {"data": dict(row)}
        # Rotas de crédito configuradas pela réplica.
        behavior = (self.credit_routes or {}).get(path)
        if behavior is None and path.endswith("/credits") and \
                "/resellers/" in path:
            behavior = "modal"
        if behavior == "404":
            raise DeliveryError("api", MSG404, status=404)
        if behavior == "sem-mexer":
            return {"ok": True}
        if behavior in ("modal", "modal-id-corpo"):
            rid = path.split("/")[2] if behavior == "modal" \
                else body.get("reseller_id")
            row = self._row(rid)
            amount = body.get("credits") or body.get("amount")
            tipo = str(body.get("type") or body.get("action")
                       or "")
            if row is None or amount is None or \
                    tipo not in ("remove", "add"):
                raise DeliveryError(
                    "api", "422 type/credits", status=422,
                    errors={"type": ["invalid"]})
            if tipo == "remove":
                row["credits"] -= amount
            else:
                row["credits"] += amount
            return {"ok": True, "credits": row["credits"]}
        raise DeliveryError("api", MSG404, status=404)


def run_engine(sigma, saved_pass=True):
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
    if saved_pass:
        state.set(f"revenda-pass:{ORDER['id']}", "Star1234")
        state.set(f"revenda-user:{ORDER['id']}", "eu3419")
    http = FakeHttp()
    eng = Engine(state, sigma, Lojinha("s", http))
    result = eng.run_once()
    tmp.cleanup()
    return result, http


class TestV33(unittest.TestCase):
    def test_pre1_existente_ajusta_pela_rota_do_modal(self):
        sigma = FakeSigma()
        result, http = run_engine(sigma)
        self.assertEqual(result, 1)
        row = sigma._row("VdWXEza13q")
        self.assertEqual(row["credits"], 5)
        # Nada duplicado: criação nenhuma, só o ajuste.
        creates = [p for p in sigma.posts if p[1] == "/resellers"]
        self.assertEqual(creates, [])
        ajustes = [p for p in sigma.posts
                   if p[1].endswith("/credits")]
        self.assertEqual(len(ajustes), 1)
        self.assertEqual(ajustes[0][2]["type"], "remove")
        self.assertEqual(ajustes[0][2]["credits"], 5)
        # Rota inventada que deu 404 nunca é tentada.
        self.assertFalse(any("credits/remove" in p[1]
                             for p in sigma.posts))
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        self.assertTrue(fulfill["emailBuyer"])
        log = "\n".join(sigma.diag)
        self.assertIn("Candidata: POST", log)
        self.assertIn("saldo conferido: 5", log)
        self.assertNotIn("exemplo.com", log)

    def test_404_na_primeira_candidata_tenta_proxima(self):
        bundle = (
            'const a=id=>api.post(`/resellers/${id}/credits/'
            'remove-credits`,{credits:1});'
            # v35: "/credits" genérica deu 404 real e saiu;
            # a próxima conhecida é a do modal de revenda.
            'const b=(id,credits,type)=>api.post('
            '`/resellers/${id}/credits`,'
            '{credits:credits,type:type});'
            '"Adicionar créditos Saldo Atual"')
        sigma = FakeSigma(
            bundle=bundle,
            credit_routes={
                "/resellers/VdWXEza13q/credits/remove-credits":
                    "404",
                "/resellers/VdWXEza13q/credits": "modal"})
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma._row("VdWXEza13q")["credits"], 5)

    def test_2xx_sem_mexer_no_saldo_tenta_proxima(self):
        bundle = (
            'const a=id=>api.post(`/resellers/${id}/credits/'
            'remove-credits`,{credits:1});'
            'const b=(id,credits,type)=>api.post('
            '`/resellers/${id}/credits`,'
            '{credits:credits,type:type});'
            '"Remover créditos Após Remoção"')
        sigma = FakeSigma(
            bundle=bundle,
            credit_routes={
                "/resellers/VdWXEza13q/credits/remove-credits":
                    "sem-mexer"})
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma._row("VdWXEza13q")["credits"], 5)
        self.assertIn("não mexeu no saldo",
                      "\n".join(sigma.diag))

    def test_saldo_ja_certo_entrega_direto(self):
        rows = [{"id": None, "username": "eu3419",
                 "credits": 5, "role": "reseller"}]
        sigma = FakeSigma(rows=rows, bundle="")
        result, http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma.posts, [])  # nenhum ajuste
        fulfill = next(b for u, b in http.posts
                       if "/fulfill/" in u)
        self.assertTrue(fulfill["emailBuyer"])

    def test_sem_rota_conhecida_nao_chuta(self):
        # v35/v36: sem bundle/mapa, só variantes de edição
        # PATCH — nenhuma rota inventada. Nesta réplica elas
        # respondem 404: saldo intacto, sem entrega.
        sigma = FakeSigma(bundle="", routes=[])
        with self.assertRaises(DeliveryError):
            sigma.remove_credits(
                "VdWXEza13q", 5, username="eu3419",
                current=10, target=5)
        self.assertEqual(
            sigma.posts,
            [("POST", "/resellers/VdWXEza13q/remove-credits",
              {"credits": 5}),
             ("PATCH", "/resellers/VdWXEza13q",
              {"username": "eu3419", "credit_balance": 5}),
             ("PATCH", "/resellers/VdWXEza13q",
              {"username": "eu3419", "balance": 5}),
             ("PATCH", "/resellers/VdWXEza13q",
              {"username": "eu3419", "credits": 5})])
        self.assertEqual(sigma._row("VdWXEza13q")["credits"], 10)
        self.assertIn("PATCH /resellers/{id}",
                      "\n".join(sigma.diag))

    def test_criacao_com_creditos_exatos_sem_ajuste(self):
        rows = [{"id": 11, "username": "revendaum",
                 "credits": 5, "role": "reseller"}]
        sigma = FakeSigma(rows=rows)
        result, _http = run_engine(sigma, saved_pass=False)
        self.assertEqual(result, 1)
        creates = [p for p in sigma.posts if p[1] == "/resellers"]
        self.assertEqual(len(creates), 1)
        self.assertEqual(creates[0][2]["credits"], 5)
        self.assertEqual(sigma._row(21)["credits"], 5)
        ajustes = [p for p in sigma.posts
                   if p[1].endswith("/credits")]
        self.assertEqual(ajustes, [])

    def test_criacao_min10_sobe_e_remove_excedente(self):
        rows = [{"id": 11, "username": "revendaum",
                 "credits": 5, "role": "reseller"}]
        sigma = FakeSigma(rows=rows, create_min10=True)
        result, _http = run_engine(sigma, saved_pass=False)
        self.assertEqual(result, 1)
        creates = [p for p in sigma.posts if p[1] == "/resellers"]
        self.assertEqual([c[2]["credits"] for c in creates],
                         [5, 10])
        self.assertEqual(sigma._row(21)["credits"], 5)

    def test_adicionar_creditos_pela_mesma_rota(self):
        rows = [{"id": "VdWXEza13q", "username": "eu3419",
                 "credits": 2, "role": "reseller"}]
        sigma = FakeSigma(rows=rows)
        result, _http = run_engine(sigma)
        self.assertEqual(result, 1)
        self.assertEqual(sigma._row("VdWXEza13q")["credits"], 5)
        ajustes = [p for p in sigma.posts
                   if p[1].endswith("/credits")]
        self.assertEqual(ajustes[0][2]["type"], "add")
        self.assertEqual(ajustes[0][2]["credits"], 3)

    def test_extracao_exclui_oposta_historico_e_morta(self):
        sigma = FakeSigma()
        paths = [c["path"] for c in
                 sigma._credit_candidates("remove")]
        self.assertIn("/resellers/{id}/credits", paths)
        self.assertNotIn("/resellers/{id}/credits/remove",
                         paths)
        self.assertNotIn("/resellers/{id}/credits/history",
                         paths)
        bundle = ('api.post("/resellers/1/credits/add",{});'
                  'api.post("/resellers/1/membership-credits",'
                  '{});')
        sigma2 = FakeSigma(bundle=bundle)
        paths2 = [c["path"] for c in
                  sigma2._credit_candidates("remove")]
        # v41: só a rota provada no aparelho sobra.
        self.assertEqual(paths2,
                         ["/resellers/{id}/remove-credits"])


if __name__ == "__main__":
    unittest.main()
