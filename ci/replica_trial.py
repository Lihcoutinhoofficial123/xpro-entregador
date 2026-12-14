"""Prova do fluxo trial inteiro contra RÉPLICA do painel Sigma.

Por que réplica: o Sigma bloqueia IP de datacenter/nuvem
(Cloudflare/403 — constatado na VM, no CI e no emulador; a
tentativa real fica registrada no log do workflow). Só o aparelho
do Willian (IP residencial) fala com o painel real.

A réplica reproduz as respostas REAIS capturadas nos logs do
aparelho:
- GET /api/resellers -> 200 lista (provado v12, base /api)
- GET /api/servers   -> 403 em todas as bases (provado v17)
- v21: autenticação Sanctum SPA — bearer sozinho 403
  "Unauthenticated" em tudo (aparelho 2026-12-14, cookies=-);
  só cookie de sessão + X-XSRF-TOKEN fresco abre.
- v22: HTTP cru fora da WebView = 403 "Just a moment..."
  (desafio Cloudflare, log real v21 mesmo com login novo);
  fetch dentro da WebView logada = 200.
- v23 (log real v22): /api/packages 403, /api/package 404,
  /api/plans 200 HTML da SPA — e a base "" devolvendo o mesmo
  HTML mascarava tudo ("GET /plans sem JSON"). Base provada é
  a única, leitura sem JSON registra status/corpo e segue o
  próximo nome.
- v24 (log real v23): rotas de pacote recusaram, servidor
  trouxe 65 pacotes ANINHADOS e nenhum casou ("Pacote com
  duração casada não achei") — nome real "2HR - TESTE COMPLETO"
  não tem "pacote". Réplica: 65 aninhados em formatos variados
  (nome, título+tipo+duração dict, decoys SSIPTV/sem adulto/
  4HR), reconhecimento por nome/duração/tipo com score e log
  dos nomes/durações. Mapa com /Plan /Servers /Packages
  /Trial /Bouquets, igual ao aparelho.
"""
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import entregador.sigma as sigma_mod
from entregador.engine import Engine
from entregador.lojinha import Lojinha
from entregador.errors import DeliveryError
from entregador.sigma import SigmaClient
from entregador.state import State
from entregador.transport import PanelResponse

CALLS = []

# 65 pacotes aninhados como no aparelho v23: formatos variados,
# decoys que já causaram entrega errada e os dois completos 2h.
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
assert len(NESTED_65) == 65


class Replica(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _challenge(self):
        # Fora da WebView (HTTP cru): Cloudflare barra tudo.
        if self.headers.get("X-Xpro-Transport") == "webview":
            return False
        body = (b"<html><head><title>Just a moment...</title>"
                b"</head><body>Checking your browser</body></html>")
        self.send_response(403)
        self.send_header("Content-Type", "text/html")
        self.send_header("Server", "cloudflare")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return True

    def _authed(self):
        cookie = self.headers.get("Cookie") or ""
        return ("laravel_session=sessao-boa" in cookie
                and self.headers.get("X-XSRF-TOKEN") == "xsrf-fresco")

    def do_GET(self):
        CALLS.append(("GET", self.path))
        if self._challenge():
            return
        if self.path == "/sanctum/csrf-cookie":
            body = b""
            self.send_response(204)
            self.send_header(
                "Set-Cookie", "XSRF-TOKEN=xsrf-fresco; Path=/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/":
            body = b'<script src="/assets/app.js"></script>'
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/assets/app.js":
            # Mapa real v23 (trecho): rotas da sessão da SPA.
            body = (b'a="/Plan";b="/Servers";c="/Packages";'
                    b'd="/Trial";e="/Bouquets";'
                    b'f.get("/api/customers");g.get("/api/server");'
                    b'h.get("/api/customers/${id}/details")')
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/") and not self._authed():
            return self._json(403, {"message": "Unauthenticated."})
        if self.path == "/api/resellers":
            return self._json(200, {"data": [
                {"id": 1, "username": "revendedor", "credits": 5}]})
        if self.path in ("/api/servers", "/api/packages"):
            return self._json(403, {"message": "Forbidden"})
        if self.path == "/api/package":
            return self._json(404, {"message": "not found"})
        if self.path == "/api/plans":
            body = b"<html><title>Sigma</title></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/server":
            return self._json(200, {"data": [
                {"id": 1, "name": "STAR PLAY - IPTV",
                 "packages": NESTED_65}]})
        if self.path in ("/api/bouquets", "/api/Bouquets",
                         "/api/Trial", "/api/trial",
                         "/api/Packages", "/api/Plan"):
            return self._json(404, {"message": "not found"})
        if self.path == "/api/customers":
            return self._json(200, {"data": []})
        if self.path == "/api/customers/9/details":
            # v27: caixa de sucesso do painel (botao Copiar) —
            # bloco verbatim com Cod downloader/Ntdow/link apk
            # de cada aplicativo parceiro, M3U completo/curto/
            # HLS/SSIPTV, renovacao e informacoes da conta.
            block = (
                "🚀 BEM-VINDO À STARPLAY 🚀\n"
                "🌐 INFORMAÇÕES DE ACESSO\n"
                "👤 Usuário: teste123\n🔑 Senha: Star1234\n"
                "📱 APLICATIVOS PARCEIROS\n"
                "STAR TIVIMATE — Cód downloader: 111111 — "
                "Cód Ntdow: 222 — apk: https://exemplo.invalid/t.apk\n"
                "STAR FLIX — Cód downloader: 333333 — "
                "Cód Ntdow: 444 — apk: https://exemplo.invalid/f.apk\n"
                + "linha do painel\n" * 30
                + "🔗 LINKS DE REPRODUÇÃO\nM3U completo: x\n"
                  "M3U curto: y\nHLS: z\nSSIPTV: w\n"
                  "💳 GERENCIAR PLANO/PAGAMENTOS\nrenovação: link\n"
                  "📅 INFORMAÇÕES DA CONTA\nConexões: 1\n"
                  "⚡ STAR PLAY — SUA TV COMPLETA! ⚡")
            return self._json(200, {"data": {
                "id": 9, "username": "teste123",
                "password": "Star1234", "connections": 1,
                "details": block}})
        if self.path.startswith("/api/customers/"):
            return self._json(404, {"message": "not found"})
        return self._json(404, {"message": "not found"})

    def do_POST(self):
        CALLS.append(("POST", self.path))
        if self._challenge():
            return
        if self.path.startswith("/api/") and not self._authed():
            return self._json(403, {"message": "Unauthenticated."})
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/customers":
            assert body["connections"] == 1, body  # v25 trial=1
            assert body["trial_hours"] == 2, body
            # Um dos completos 2h aninhados, nunca decoy SSIPTV/
            # sem adulto/4HR nem o reserva sem completo.
            assert body["package_id"] in ("42", "43"), body
            # Linha real v24: connections=1, M3U/host, sem bloco.
            return self._json(201, {"data": {
                "id": 9, "username": "teste123",
                "password": "Star1234", "name": body.get("name"),
                "connections": 1,
                "server_name": "STAR PLAY - IPTV",
                "package_name": "2HR - TESTE COMPLETO",
                "expires_at": "2026-12-14T19:17:00",
                "m3u": "http://stappbr.top:8080/get.php?u=teste123",
                "reseller": {"id": 1}, "is_mag": False}})
        return self._json(404, {"message": "not found"})


class FakeHttp:
    def __init__(self, pending):
        self.pending, self.fulfilled = pending, []

    def get(self, url, headers=None, timeout=None):
        data = {"pending": self.pending} if url.endswith(
            "/api/pending") else {"status": "FULFILLED"}
        return type("R", (), {"raise_for_status": lambda s: None,
                              "json": lambda s: data})()

    def post(self, url, json=None, headers=None, timeout=None):
        self.fulfilled.append((url, json))
        return type("R", (), {"raise_for_status": lambda s: None})()


class FakeWebViewTransport:
    """Fetch dentro da página logada: browser manda os cookies
    semeados (sessão + cf_clearance) e o XSRF atual da página."""

    name = "webview"

    def __init__(self):
        self.jar = {}

    def __call__(self, method, url, body=None, headers=None,
                 cookies=None, timeout=30):
        import requests as _requests
        self.jar.update(cookies or {})
        h = dict(headers or {})
        h["X-Xpro-Transport"] = "webview"
        h["Cookie"] = "; ".join(
            f"{k}={v}" for k, v in self.jar.items())
        if self.jar.get("XSRF-TOKEN"):
            h["X-XSRF-TOKEN"] = self.jar["XSRF-TOKEN"]
        resp = _requests.request(method, url, json=body,
                                 headers=h, timeout=timeout)
        cookie = ""
        set_cookie = resp.headers.get("Set-Cookie") or ""
        if "XSRF-TOKEN=" in set_cookie:
            value = set_cookie.split("XSRF-TOKEN=", 1)[1] \
                .split(";", 1)[0]
            self.jar["XSRF-TOKEN"] = value
            cookie = f"XSRF-TOKEN={value}"
        return PanelResponse(resp.status_code, resp.text,
                             dict(resp.headers), url, cookie)


def main():
    server = HTTPServer(("127.0.0.1", 0), Replica)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    sigma_mod.PANEL = f"http://127.0.0.1:{server.server_port}"
    tmp = tempfile.TemporaryDirectory()
    state = State(Path(tmp.name) / "s.db")
    order = {"id": "trial-replica", "product": "trial", "plan": "2h",
             "username": "Teste 1", "name": "Teste 1",
             "email": "revendedor@exemplo.com", "phone": "66984801682"}
    http = FakeHttp([order])
    # Igual ao log real v21: login novo salvo, HTTP cru fora da
    # WebView toma 403 Just a moment e para na primeira chamada.
    raw = SigmaClient(email="revendedor@exemplo.com",
                      token="T" * 40, user_agent="UA-REAL-REPLICA")
    raw.import_cookies({"laravel_session": "sessao-boa",
                        "cf_clearance": "liberado"})
    before = len(CALLS)
    try:
        raw.list_resellers()
        raise AssertionError("HTTP cru devia tomar desafio")
    except DeliveryError as exc:
        assert exc.step == "cloudflare", exc.step
    assert len(CALLS) - before == 1, CALLS[before:]
    print("PROVA REPLICA v22a OK - HTTP cru 403 Just a moment, "
          "parou na 1a chamada sem martelar")
    CALLS.clear()
    sigma = SigmaClient(email="revendedor@exemplo.com",
                        token="T" * 40, user_agent="UA-REAL-REPLICA",
                        transport=FakeWebViewTransport(),
                        on_diag=lambda m: state.log(m),
                        on_base=lambda b: state.set("sigma_base", b))
    # Dentro da WebView: token recusado, cookie de sessão +
    # cf_clearance semeados, XSRF fresco abre (cookie+xsrf).
    sigma.import_cookies({"laravel_session": "sessao-boa",
                          "cf_clearance": "liberado"})
    eng = Engine(state, sigma, Lojinha("secret", http))
    done = eng.run_once()
    for line in state.logs(50):
        print("LOG:", line)
    print("CALLS:", CALLS)
    assert done == 1, "trial nao entregou na replica"
    assert http.fulfilled and http.fulfilled[0][1]["emailBuyer"]
    assert http.fulfilled[0][1]["user"] == "teste123"
    full = http.fulfilled[0][1]["full"]
    assert not full.lstrip().startswith("{"), full[:80]
    assert "APLICATIVOS PARCEIROS" in full
    assert "Cód downloader: 111111" in full, full
    assert "Cód Ntdow: 444" in full and "SSIPTV: w" in full
    assert "Conexões: 1" in full and "reseller" not in full
    assert ("GET", "/api/customers/9/details") in CALLS, CALLS
    assert http.fulfilled[0][1]["server"] == "http://stappbr.top:8080"
    assert state.get("sigma_base") == "/api"
    assert sigma.auth_mode == "cookie+xsrf", sigma.auth_mode
    # Base provada é a única: nada de vagar por /api/v1 etc.
    after_auth = CALLS[CALLS.index(("GET", "/api/servers")):]
    wandered = [p for _m, p in after_auth
                if not p.startswith("/api/")]
    assert not wandered, wandered
    assert ("GET", "/api/bouquets") in CALLS, CALLS
    logs = "\n".join(state.logs(100))
    assert "aninhados no servidor (packages: 65)" in logs, logs
    assert "Pacotes aninhados" in logs, logs
    assert "2HR - TESTE COMPLETO" in logs, logs
    assert "Pacote escolhido:" in logs, logs
    print("PROVA REPLICA OK - fora da WebView 403 Just a moment; "
          "dentro dela 200 cookie+xsrf, trial inteiro: base "
          "/resellers unica, /server reserva, packages 403 + "
          "plans HTML registrados, 65 pacotes aninhados em "
          "formatos variados reconhecidos por nome/duracao/tipo "
          "(decoys SSIPTV/sem adulto/4HR fora), cliente criado, "
          "fulfill+email")


if __name__ == "__main__":
    main()
