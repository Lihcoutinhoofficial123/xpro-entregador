"""Parte 4 — cliente do painel Sigma.

Login igual ao navegador: csrf-cookie -> X-XSRF-TOKEN -> POST JSON
na rota descoberta no bundle público. Primeiro login pode pedir
verificação humana (422): vira erro próprio, nunca "senha errada".

v22: no aparelho, as chamadas saem de dentro da WebView logada
(fetch na página — entregador/transport.py). O HTTP cru do
Python tomou 403 "Just a moment..." (desafio Cloudflare) em
todas as variantes mesmo com login novo (log v21); ele fica só
como reserva quando a ponte WebView não existe.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import unquote, urljoin, urlparse

import requests

from .errors import (DeliveryError, HumanVerificationRequired,
                     is_panel_updating)
from .remote_config import validate_config
from .rules import (PANEL, norm, packages_diag_lines,
                    partner_apps_from, row_credits, row_id,
                    verbatim_block)
from .session import Identity, _token_in
from .transport import (TransportUnavailable, is_cloudflare_challenge,
                        merge_response_cookies)

# Só estas rotas podem dizer QUEM está logado. /api/dashboard pode
# trazer e-mail do Master/contato — foi o "outra conta" falso da v7.
_IDENTITY_ROUTES = ("/api/user", "/api/me", "/api/auth/me")
_SESSION_ROUTES = ("/api/dashboard", "/api/reseller-api/v1/me/webhooks")


def fields_from_422(exc: DeliveryError) -> list[str]:
    """Campos exigidos num 422 — com ou sem dicionário `errors`.

    Erro real (2026-12-14, criação de revenda): o painel respondeu
    SÓ {"message": "É obrigatória a indicação de um valor para o
    campo status."}, sem `errors`. A adaptação da v29 exigia
    `exc.errors` e nunca dispararia pro próximo campo. Aqui o
    campo sai também da mensagem (PT/EN), pra completar e
    reenviar na mesma tentativa.
    """
    fields: list[str] = []
    for field in (exc.errors or {}):
        name = str(field).split(".")[0].strip()
        if name and name not in fields:
            fields.append(name)
    # norm decodifica acento escapado do JSON cru (v37).
    text = norm(str(exc))
    patterns = (
        r"campo\s+([a-z_][a-z0-9_]*)",
        r"([a-z_][a-z0-9_]*)\s+field\s+is\s+required",
        r"field\s+([a-z_][a-z0-9_]*)",
        r"([a-z_][a-z0-9_]*)\s+is\s+required",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            name = match.group(1).lower()
            if name not in fields and name not in ("field", "campo"):
                fields.append(name)
    return fields


@dataclass
class SigmaClient:
    email: str = ""
    password: str = ""
    token: str = ""
    # v21: tudo que a SPA usa, capturado no painel — candidatos de
    # token do storage e o User-Agent real da WebView. A chamada
    # antiga levava só 1 token + UA inventado e cookies vazios
    # (cookies=- no log): 403 em todas as rotas mesmo relogando.
    tokens: list = field(default_factory=list)
    user_agent: str = ""
    auth_mode: str = ""
    _auth_proved: bool = False
    # v22: transporte WebView (fetch na página logada). Sem ele,
    # HTTP cru — que a Cloudflare barra com "Just a moment...".
    transport: Callable | None = None
    session: requests.Session = field(default_factory=requests.Session)
    logged_in: bool = False
    on_session: Callable[[dict, str], None] | None = None
    # Rota de sessão do painel (v11): base provada por leitura, mapa
    # aprendido do bundle no aparelho e guardado pra reusar.
    base: str = ""
    on_diag: Callable[[str], None] | None = None
    on_base: Callable[[str], None] | None = None
    # v39: cache persistente (SQLite via callbacks do Engine):
    # auth/base/rotas provadas sobrevivem a remontar o cliente;
    # sem ele cada entrega reprova sessão, baixa bundle e sonda
    # aliases 403/404 (~47s no aparelho, meta 10-15s).
    cache_get: Callable[[str], Any] | None = None
    cache_set: Callable[[str, Any], None] | None = None
    # v43: config remota validada (role/rotas/flags). Engine
    # injeta cache/padrão; Sigma nunca confia em valor cru.
    remote_config: dict = field(default_factory=dict)
    _cache_loaded: bool = False
    _cached_auth: bool = False
    _route_cache: dict = field(default_factory=dict)
    _details_route: str = ""
    _routes: list = field(default_factory=list)
    _diag_done: bool = False
    _discovered: bool = False
    # v32: textos do bundle já baixados na descoberta de rotas —
    # é neles que moram as opções do formulário (value/label da
    # permissão) quando a lista não traz o valor interno.
    _bundle_texts: list = field(default_factory=list)
    _role_cache: dict = field(default_factory=dict)
    # v33: rota de créditos provada (saldo conferido) e chunks
    # preguiçosos já baixados na caça à rota do modal.
    _credit_route_ok: dict = field(default_factory=dict)
    _fetched_chunks: set = field(default_factory=set)
    # v35: caminhos perto do modal que o filtro rejeitou, com
    # motivo — sem isso o log v34 só dizia "nenhuma" e não
    # dava pra saber o que o painel realmente mostra.
    _credit_rejected: list = field(default_factory=list)
    # Edição que mexeu o saldo pra valor errado sai das
    # candidatas neste processo: repetir escalaria o saldo
    # se o campo fosse delta em vez de saldo final.
    _credit_edit_bad: bool = False
    _credit_rejected_logged: tuple = ()
    _relogged: bool = False

    def _cfg(self) -> dict:
        return validate_config(self.remote_config)

    def _panel(self) -> str:
        # Réplica/teste pode trocar PANEL do módulo; produção usa
        # a URL remota validada (allowlist) ou o padrão embutido.
        if PANEL != "https://starcontrole.top":
            return PANEL
        return self._cfg()["endpoints"]["sigma_panel_url"] or PANEL

    def _sigma_route(self, name: str, default: str) -> str:
        return self._cfg()["routes"]["sigma"].get(name) or default

    def _probe_path(self) -> str:
        return self._sigma_route("probe", self._PROBE_PATH)

    # --- cookies ---
    def export_cookies(self) -> dict:
        try:
            return {c.name: c.value for c in self.session.cookies}
        except Exception:
            return dict(self.session.cookies)

    def import_cookies(self, cookies: dict) -> None:
        # Domínio do PANEL, não fixo: cookie importado pra domínio
        # errado simplesmente não viaja na chamada (réplica v21).
        domain = urlparse(self._panel()).hostname or "starcontrole.top"
        for name, value in (cookies or {}).items():
            try:
                self.session.cookies.set(
                    name, value, domain=domain, path="/")
            except (TypeError, AttributeError):
                self.session.cookies[name] = value

    def _save(self) -> None:
        if self.on_session:
            self.on_session(self.export_cookies(), self.token)

    _CACHE_KEY = "sigma_latency_cache_v39"
    _CACHE_TTL = 24 * 3600

    def _cache_read(self) -> dict:
        try:
            data = self.cache_get(self._CACHE_KEY) \
                if self.cache_get else None
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def _cache_write(self, data: dict) -> None:
        try:
            if self.cache_set:
                self.cache_set(self._CACHE_KEY, data)
        except Exception:
            pass

    def _cache_save(self) -> None:
        if not self._auth_proved or not self.auth_mode:
            return
        data = self._cache_read()
        data.update({
            "email": (self.email or "").strip().lower(),
            "base": self.base,
            "auth_mode": self.auth_mode,
            "proved_at": time.time(),
            "routes": list(self._routes)[:160],
            "route_cache": dict(self._route_cache),
            "details_route": self._details_route,
            # v41: rota de créditos provada (saldo conferido)
            # sobrevive a remontar o cliente — primeira da fila.
            "credit_routes": {
                str(k): [v[0], v[1]]
                for k, v in self._credit_route_ok.items()
                if isinstance(v, (tuple, list)) and len(v) == 2},
            # v43: role provado/aprendido sobrevive a remontar.
            "role_attempts": {
                str(k): [dict(a) for a in v]
                for k, v in self._role_cache.items()},
        })
        self._cache_write(data)

    def _cache_load(self) -> None:
        if self._cache_loaded:
            return
        self._cache_loaded = True
        data = self._cache_read()
        if not data:
            return
        try:
            fresh = time.time() - float(data.get("proved_at") or 0) \
                <= self._CACHE_TTL
        except (TypeError, ValueError):
            fresh = False
        if not fresh or data.get("email") != \
                (self.email or "").strip().lower():
            return
        if self.base and data.get("base") not in (None, self.base):
            return
        routes = [r for r in data.get("routes") or []
                  if isinstance(r, str)]
        if routes:
            self._routes = routes
            self._discovered = True
        rc = data.get("route_cache")
        if isinstance(rc, dict):
            self._route_cache = {
                str(k): str(v) for k, v in rc.items()
                if isinstance(v, str) and v.startswith("/")}
        if isinstance(data.get("details_route"), str):
            self._details_route = data["details_route"]
        credit_routes = data.get("credit_routes")
        if isinstance(credit_routes, dict):
            for action, route in credit_routes.items():
                if action in ("add", "remove") and isinstance(
                        route, (list, tuple)) and len(route) == 2 \
                        and str(route[0]).upper() in (
                            "POST", "PUT", "PATCH") \
                        and str(route[1]).startswith("/"):
                    self._credit_route_ok[action] = (
                        str(route[0]).upper(), str(route[1]))
        role_attempts = data.get("role_attempts")
        if isinstance(role_attempts, dict):
            for label, attempts in role_attempts.items():
                if isinstance(attempts, list):
                    clean = [dict(a) for a in attempts
                             if isinstance(a, dict)
                             and a.get("role") is not None]
                    if clean:
                        self._role_cache[str(label)] = clean
        mode = data.get("auth_mode")
        if mode and (self.token or self.tokens
                     or self.export_cookies()):
            self.base = self.base or str(data.get("base") or "")
            self.auth_mode = str(mode)
            self._auth_proved = True
            self._cached_auth = True
            self.logged_in = True
            self._diag(
                f"Cache Sigma v39: auth {mode} base "
                f"{self.base or '/'} rotas={len(routes)} "
                "— sem reprovar sessão nem baixar bundle")

    def _credit_route_persist(self, action: str, method: str,
                              path: str) -> None:
        """Guarda a rota de créditos que mexeu o saldo certo,
        no processo e no cache persistente (v41)."""
        self._credit_route_ok[action] = (method, path)
        data = self._cache_read()
        routes = data.get("credit_routes")
        if not isinstance(routes, dict):
            routes = {}
        routes[action] = [method, path]
        data["credit_routes"] = routes
        self._cache_write(data)

    def _cache_invalidate_auth(self) -> None:
        self._auth_proved = False
        self._cached_auth = False
        self.auth_mode = ""
        data = self._cache_read()
        for key in ("auth_mode", "proved_at"):
            data.pop(key, None)
        self._cache_write(data)

    def _cache_invalidate_route(self, resource: str) -> None:
        if self._route_cache.pop(resource, None) is not None:
            data = self._cache_read()
            rc = data.get("route_cache")
            if isinstance(rc, dict):
                rc.pop(resource, None)
                data["route_cache"] = rc
                self._cache_write(data)

    @property
    def transport_name(self) -> str:
        return getattr(self.transport, "name", "webview") \
            if self.transport else "http-cru"

    def _http(self, method: str, url: str, body=None,
              headers: dict | None = None, timeout: float = 30):
        """Uma chamada ao painel, pelo transporte certo.

        Desafio Cloudflare para na hora (step "cloudflare"): não é
        sessão recusada e tentar outra variante/base só aperta a
        proteção — foi assim que a v12 passava e a v21 não.
        """
        resp = None
        if self.transport is not None:
            try:
                resp = self.transport(
                    method, url, body, headers or self._headers(),
                    self.export_cookies(), timeout=timeout)
            except TransportUnavailable as exc:
                # Ponte fora do ar (ex.: fora do Android): HTTP cru
                # de reserva, com os cookies capturados inclusive
                # o cf_clearance. Se ele tomar desafio, para abaixo.
                self._diag(f"Ponte WebView indisponível ({exc}) — "
                           "tentando HTTP cru com os cookies do login")
                self.transport = None
        if resp is None:
            verb = method.upper()
            fn = getattr(self.session, verb.lower(), None) \
                if verb in ("GET", "POST") else None
            if fn is not None:
                kwargs = {"headers": headers or self._headers(),
                          "timeout": timeout}
                if verb == "POST":
                    kwargs["json"] = body
                resp = fn(url, **kwargs)
            else:
                resp = self.session.request(
                    method, url, json=body,
                    headers=headers or self._headers(),
                    timeout=timeout)
        cookie = getattr(resp, "cookie", "")
        if cookie:
            # XSRF fresco etc. entra no jar sem apagar HttpOnly.
            self.import_cookies(merge_response_cookies(
                self.export_cookies(), cookie))
        if is_cloudflare_challenge(
                resp.status_code, getattr(resp, "text", ""),
                getattr(resp, "headers", None)):
            raise DeliveryError(
                "cloudflare",
                "Cloudflare barrou a chamada ao painel "
                f"({resp.status_code} Just a moment) — abrir o "
                "painel no app e logar de novo; nada foi criado "
                "nem duplicado",
                status=resp.status_code)
        return resp

    def _auth_variants(self) -> list:
        """Jeitos que a SPA pode estar autenticando, em ordem.

        Sanctum SPA = cookie de sessão + X-XSRF-TOKEN; token no
        storage = Bearer. Cookie velho + token novo pode recusar,
        token velho + cookie novo também. Quem decide é a leitura
        de prova (/resellers), variante por variante, sem escrever.
        """
        toks = []
        for tok in [self.token, *self.tokens]:
            if tok and tok not in toks:
                toks.append(tok)
        variants = []
        if toks:
            variants.append(("bearer+cookie", toks[0]))
        variants.append(("cookie", ""))
        variants.append(("cookie+xsrf", ""))  # prime csrf antes
        for tok in toks:
            variants.append(("bearer", tok))
        for tok in toks[1:]:
            variants.append(("bearer+cookie", tok))
        seen, out = set(), []
        for variant in variants:
            if variant not in seen:
                seen.add(variant)
                out.append(variant)
        return out

    def _headers(self, auth=None) -> dict:
        mode, tok = auth or (self.auth_mode or "bearer+cookie",
                             self.token)
        h = {"Accept": "application/json",
             "Content-Type": "application/json",
             "Origin": self._panel(), "Referer": f"{self._panel()}/",
             "X-Requested-With": "XMLHttpRequest",
             # UA real da WebView onde o login aconteceu; o
             # inventado só como reserva (sessão/WAF podem ligar
             # o login ao UA — trocar no meio vira 403).
             "User-Agent": self.user_agent or
             "Mozilla/5.0 (Linux; Android 14) "
             "AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"}
        if mode == "bearer":
            # Cookie de sessão velho fora: só o token manda. Mas o
            # cf_clearance fica: sem ele o HTTP cru cai direto no
            # desafio da Cloudflare (v21/v22).
            clearance = self.session.cookies.get("cf_clearance")
            h["Cookie"] = f"cf_clearance={clearance}" \
                if clearance else ""
        else:
            xsrf = self.session.cookies.get("XSRF-TOKEN")
            if xsrf:
                h["X-XSRF-TOKEN"] = unquote(xsrf)
        if tok and mode != "cookie" and mode != "cookie+xsrf":
            h["Authorization"] = f"Bearer {tok}"
        return h

    @staticmethod
    def _message(resp) -> str:
        try:
            data = resp.json()
        except Exception:
            return re.sub(r"<[^>]+>", " ", resp.text or "")[:160].strip()
        if isinstance(data, dict):
            for key in ("message", "error", "detail"):
                if data.get(key):
                    return str(data[key])[:200]
            errors = data.get("errors")
            if isinstance(errors, dict) and errors:
                return "; ".join(str(v) for v in errors.values())[:200]
        return ""

    def identity(self) -> Identity:
        """Quem está logado — e-mail só de rota confiável."""
        for route in _IDENTITY_ROUTES:
            try:
                resp = self._http("GET", f"{self._panel()}{route}",
                                        timeout=8)
            except requests.RequestException:
                continue
            if resp.status_code != 200:
                continue
            email = None
            try:
                data = resp.json()
            except Exception:
                data = None
            if isinstance(data, dict):
                for node in (data, data.get("data") or {},
                             data.get("user") or {}):
                    if isinstance(node, dict) and node.get("email"):
                        email = str(node["email"]).strip().lower()
                        break
            return Identity(ok=True, email=email, trusted=True)
        for route in _SESSION_ROUTES:
            try:
                resp = self._http("GET", f"{self._panel()}{route}",
                                        timeout=8)
            except requests.RequestException:
                continue
            if resp.status_code == 200:
                return Identity(ok=True, email=None, trusted=False)
        return Identity()

    def _prime_csrf(self, auth=None) -> bool:
        """Fluxo Sanctum SPA: pega XSRF fresco com o cookie salvo."""
        for path in ("/sanctum/csrf-cookie", "/api/sanctum/csrf-cookie"):
            try:
                resp = self._http(
                    "GET", f"{self._panel()}{path}",
                    headers=self._headers(auth or ("cookie", "")),
                    timeout=30)
            except requests.RequestException:
                continue
            if resp.status_code < 400 and \
                    self.session.cookies.get("XSRF-TOKEN"):
                return True
        return False

    def _login_paths(self) -> list[str]:
        paths: list[str] = []
        try:
            page = self._http("GET", f"{self._panel()}/", timeout=30)
            for src in re.findall(r"src=[^ >]+", page.text)[:10]:
                src = src[4:].strip("\"'")
                if ".js" not in src:
                    continue
                js = self._http("GET", urljoin(f"{self._panel()}/", src),
                                      timeout=30)
                for found in re.findall(
                        r"/[A-Za-z0-9_./-]*(?:auth/)?login[A-Za-z0-9_./-]*",
                        js.text):
                    if found not in paths and "logout" not in found:
                        paths.append(found)
        except requests.RequestException:
            pass
        for fallback in ("/api/auth/login", "/api/login", "/login",
                         "/auth/login"):
            if fallback not in paths:
                paths.append(fallback)
        return paths[:8]

    def login(self, force: bool = False) -> None:
        if force:
            # v38: sessão morta (401 em todas as variantes, log
            # 2026-12-15 20:03) era reutilizada pra sempre — o
            # login() curto-circuitava por existir token/cookie e
            # nunca relogava com a senha salva. Forçar limpa a
            # sessão velha (cf_clearance fica: sem ele a
            # Cloudflare barra) e cai no POST de senha abaixo.
            clearance = self.session.cookies.get("cf_clearance")
            self.token, self.tokens = "", []
            self.auth_mode, self._auth_proved = "", False
            self._cached_auth = False
            self._cache_invalidate_auth()
            self.logged_in = False
            try:
                self.session.cookies.clear()
            except Exception:
                pass
            if clearance:
                self.import_cookies({"cf_clearance": clearance})
        elif self._cache_load() or self.token or self.tokens \
                or self.export_cookies():
            # Sessão capturada da SPA: a leitura de prova decide a
            # variante (bearer/cookie/xsrf). POST de senha aqui só
            # traria verificação humana à toa.
            self.logged_in = True
            return
        if self.export_cookies():
            ident = self.identity()
            if ident.ok and not ident.wrong_account(self.email):
                self.logged_in = True
                self._save()
                return
            if ident.wrong_account(self.email):
                try:
                    self.session.cookies.clear()
                except Exception:
                    pass
        payload = {"email": self.email, "username": self.email,
                   "password": self.password, "remember": True}
        attempts = []
        for path in self._login_paths():
            self._prime_csrf()
            resp = self._http("POST", f"{self._panel()}{path}", payload,
                                     timeout=30)
            message = self._message(resp)
            attempts.append(f"{path}={resp.status_code}")
            if resp.status_code in (200, 201, 204):
                try:
                    token = _token_in(resp.json())
                except Exception:
                    token = ""
                if token:
                    self.token = token
                if token or self.identity().ok:
                    self.logged_in = True
                    self._save()
                    return
                attempts.append("sessao-nao-provada")
                continue
            if resp.status_code == 422 and re.search(
                    r"human verification|captcha|turnstile|verifica",
                    message, re.I):
                raise HumanVerificationRequired(
                    "Painel pediu verificação humana no primeiro login — "
                    "conclua na tela que abriu no app")
            if resp.status_code == 429:
                raise DeliveryError(
                    "login", "Painel limitou tentativas — esperar 1 min")
            if resp.status_code in (401, 422) and path.startswith("/api/"):
                raise DeliveryError(
                    "login", f"Login recusado ({resp.status_code})"
                    + (f": {message}" if message
                       else " — confira e-mail/senha"))
        raise DeliveryError(
            "login", "Não consegui logar (" + ", ".join(attempts) + ")")

    # --- rota de sessão do painel (sem API paga) ---
    # A Reseller API (/api/reseller-api/v1) exige token pago: com o
    # token da sessão do painel ela responde 401 (provado v10).
    # A SPA do painel chama as rotas internas dela com esse mesmo
    # token. Descobrimos essas rotas no bundle, no aparelho (IP
    # residencial), provamos a base com LEITURA validada e só então
    # escrevemos. Base provada fica guardada (mapa) pra reusar.
    _CANDIDATE_BASES = ("/api", "/api/v1", "/api/panel", "/api/admin",
                        "/api/reseller", "")
    # v23: "plan"/"bouquet"/"combo"/"pacote" entram — o mapa real
    # (log v22) não tinha packages/package/plans e a leitura caía
    # no HTML da SPA. Casamento é por SEGMENTO do caminho: por
    # substring, MutationObserver/ResizeObserver viravam rota
    # ("server" dentro de Observer) e poluíam o mapa.
    _KEYWORDS = ("reseller", "resellers", "subreseller",
                 "subresellers", "customer", "customers",
                 "cliente", "clientes", "package", "packages",
                 "pacote", "pacotes", "plan", "plans", "plano",
                 "planos", "bouquet", "bouquets", "combo",
                 "combos", "product", "products", "server",
                 "servers", "servidor", "servidores", "credit",
                 "credits", "dashboard", "trial",
                 # v27: a rota do bloco verbatim (Detalhes do
                 # Cliente / copiar / compartilhar) precisa
                 # entrar no mapa — sem estas palavras ela era
                 # descartada na extração do bundle.
                 "detail", "details", "detalhe", "detalhes",
                 "playlist", "message", "mensagem", "share",
                 "copy", "copiar", "template", "whatsapp",
                 "app", "apps", "application", "applications",
                 "aplicativo", "aplicativos", "partner",
                 "partners", "activation", "ativar",
                 # v32: opções do formulário de revenda (valor
                 # interno da permissão) moram em rotas assim.
                 "role", "roles", "permission", "permissions",
                 "option", "options", "form", "create")
    # Rota de prova: /resellers é a ÚNICA leitura provada no
    # aparelho (v12, base /api). /servers responde 403 em todas as
    # bases (v17, trial travado) — provar a base por ele condenava
    # lista/teste mesmo com a sessão boa. Base sempre se prova por
    # aqui primeiro e fica guardada pra reusar.
    _PROBE_PATH = "/resellers"
    # Nomes alternativos de leitura (só GET, formato validado):
    # se o recurso principal der 403/404 na base provada, tenta o
    # nome que o painel usa de verdade, sem escrever no escuro.
    _ALIASES = {"servers": ("servers", "server", "servidores"),
                "packages": ("packages", "package", "plans", "plan",
                             "bouquets", "bouquet", "combos",
                             "pacotes", "planos", "products"),
                # Mapa real v23 traz /Trial: leitura reserva do
                # teste rápido quando nenhum pacote forte abre.
                "trial": ("trial", "trials", "quick-test",
                          "teste-rapido", "testes"),
                "customers": ("customers", "customer", "clientes")}

    def _diag(self, msg: str) -> None:
        if self.on_diag:
            self.on_diag(msg)

    @staticmethod
    def extract_routes(js_text: str) -> list[str]:
        """Rotas internas citadas no bundle da SPA (só caminhos).

        Aceita com e sem barra inicial e com/sem prefixo api/:
        SPA com axios baseURL cita só "customers/${id}".
        """
        found: list[str] = []
        for raw in re.findall(
                r"""["'`](/?(?:api/)?[A-Za-z0-9_./${}-]{2,80})["'`]""",
                js_text or ""):
            route = re.sub(r"\$\{[^}]*\}", "{id}", raw).rstrip("/")
            if not route.startswith("/"):
                route = "/" + route
            low = route.lower()
            if "reseller-api" in low or "logout" in low:
                continue
            segments = {seg.strip("{}") for seg in low.split("/")
                        if seg}
            if segments & set(SigmaClient._KEYWORDS) \
                    and route not in found:
                found.append(route)
        return found[:160]

    @staticmethod
    def _chunk_names(text: str) -> list[str]:
        """Arquivos .js citados no bundle, em qualquer formato.

        v36 (log v35): só 4 chunks baixados e o do modal não
        veio. O extrator antigo só via `assets/NOME.js`; SPA
        Vite cita chunk preguiçoso como `./Resellers-abc.js`,
        `Resellers-abc.js` ou com hash na query — tudo caía
        fora e a rota do modal nunca era lida. Aqui entra
        qualquer .js citado, normalizado pra caminho do site.
        """
        names: list[str] = []
        for raw in re.findall(
                r"""["'`]([^"'`\s]{3,140}?\.js(?:\?[^"'`]*)?)["'`]""",
                text or ""):
            name = raw.split("?")[0].strip()
            if "://" in name or name.startswith("data:"):
                continue
            name = name.lstrip("./")
            if "/" in name and not name.startswith(
                    ("assets/", "build/", "static/", "js/")):
                # Caminho com pasta desconhecida: só o arquivo,
                # resolvido contra /assets/ (padrão Vite).
                name = "assets/" + name.rsplit("/", 1)[-1]
            elif "/" not in name:
                name = "assets/" + name
            if name not in names:
                names.append(name)
        return names

    @staticmethod
    def _chunk_priority(name: str) -> int:
        low = norm(name)
        if any(w in low for w in ("reseller", "subreseller",
                                  "revenda")):
            return 0
        if any(w in low for w in ("credit", "credito",
                                  "wallet", "balance")):
            return 1
        if any(w in low for w in ("customer", "cliente",
                                  "dashboard", "panel")):
            return 2
        return 3

    def discover_routes(self) -> list[str]:
        # Mapa vazio também é resultado: sem cache, cada leitura
        # rebaixava o bundle inteiro (martelar o painel à toa).
        self._cache_load()
        if self._discovered:
            return self._routes
        self._discovered = True
        routes: list[str] = []
        try:
            page = self._http("GET", f"{self._panel()}/", timeout=30)
            queue: list[str] = []
            for attr in re.findall(r"(?:src|href)=[^ >]+",
                                   page.text or ""):
                src = attr.split("=", 1)[1].strip("\"'")
                if ".js" in src and src not in queue:
                    queue.append(src)
            seen: set[str] = set()
            # v36: fila priorizada (chunk de revenda primeiro)
            # e teto maior — 24 em ordem de citação parava antes
            # do chunk preguiçoso da tela de revendas/modal.
            while queue and len(seen) < 48:
                queue.sort(key=self._chunk_priority)
                src = queue.pop(0)
                url = urljoin(f"{self._panel()}/", src)
                if url in seen:
                    continue
                seen.add(url)
                js = self._http("GET", url, timeout=30)
                text = js.text or ""
                if text and sum(len(t) for t in
                                self._bundle_texts) < 20_000_000:
                    self._bundle_texts.append(text)
                for route in self.extract_routes(text):
                    if route not in routes:
                        routes.append(route)
                # Chunks preguiçosos citados no bundle (v36:
                # qualquer formato de nome, não só assets/).
                for chunk in self._chunk_names(text):
                    if chunk not in queue:
                        queue.append(chunk)
        except requests.RequestException:
            pass
        self._routes = routes
        self._cache_save()
        if not self._diag_done:
            self._diag_done = True
            if routes:
                self._diag("Mapa do painel (rotas da sessão): "
                           + ", ".join(routes[:60]))
            else:
                self._diag("Mapa do painel vazio (bundle não lido) — "
                           "provando pela rota conhecida /resellers")
        return routes

    def _bases(self, path: str, discover: bool = True) -> list[str]:
        """Bases candidatas: salva, mapa do bundle, chute depois.

        discover=False na prova de auth: baixar o bundle inteiro
        antes de provar a sessão era chamada pesada à toa (e, no
        HTTP cru, mais uma pra Cloudflare barrar). A base /api já
        é provada no aparelho desde a v12.
        """
        bases: list[str] = []
        if self.base:
            bases.append(self.base)
        if discover:
            resource = "/" + path.strip("/").split("/")[0]
            for route in self.discover_routes():
                if resource in route:
                    base = route.split(resource)[0]
                    if base not in bases:
                        bases.append(base)
        for base in self._cfg()["endpoints"]["sigma_base_paths"]:
            if base not in bases:
                bases.append(base)
        for base in self._CANDIDATE_BASES:
            if base not in bases:
                bases.append(base)
        return bases

    @staticmethod
    def _rows(data, key: str) -> list | None:
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for k in ("data", key, "items", "results"):
                if isinstance(data.get(k), list):
                    return data[k]
                node = data.get(k)
                if isinstance(node, dict) and isinstance(
                        node.get("data"), list):
                    return node["data"]
        return None

    def _shape_ok(self, path: str, data, allow_empty=False) -> bool:
        # v27: leitura de UM cliente (detalhes) devolve objeto,
        # não lista — a validação antiga só aceitava lista e
        # rejeitava a rota de detalhes mesmo com 200 e bloco
        # dentro; a entrega caía no bloco montado resumido
        # (reclamação real do Willian 2026-12-14 18:48).
        if isinstance(data, dict):
            node = data.get("data") \
                if isinstance(data.get("data"), dict) else data
            if isinstance(node, dict) and (
                    node.get("username") or node.get("id")):
                return True
        rows = self._rows(data, path.strip("/").split("/")[0])
        if rows is None:
            return False
        if not rows:
            # Vazia só prova em rota do mapa do bundle ou base já
            # provada: rota chutada devolvendo [] criaria duplicado.
            return allow_empty
        first = rows[0]
        if not isinstance(first, dict):
            return False
        keys = {str(k).lower() for k in first}
        return bool(keys & {"username", "name", "title", "label",
                            "credits", "balance", "id", "email",
                            "server", "package", "plan_id",
                            "package_id"})

    def _request(self, method: str, url: str, body=None, auth=None):
        return self._http(method, url, body,
                          headers=self._headers(auth), timeout=30)

    @staticmethod
    def _body_summary(resp) -> str:
        """Status + tipo + começo do corpo, sem segredo: é o que
        distingue HTML da SPA (rota inexistente) de recusa real."""
        headers = getattr(resp, "headers", None) or {}
        ctype = ""
        try:
            ctype = str(headers.get("Content-Type") or
                        headers.get("content-type") or "")
        except Exception:
            pass
        snippet = re.sub(r"\s+", " ",
                         re.sub(r"<[^>]+>", " ",
                                resp.text or "")).strip()[:80]
        return (f"{resp.status_code} {ctype.split(';')[0]}"
                + (f" {snippet!r}" if snippet else ""))

    @staticmethod
    def _parse(resp, method: str, path: str):
        try:
            return resp.json()
        except ValueError:
            if not resp.text:
                return {}
            raise DeliveryError(
                "api-json",
                f"Painel {method} {path} sem JSON "
                f"({SigmaClient._body_summary(resp)}) — "
                "NÃO entreguei")

    def call(self, method: str, path: str, body: dict | None = None):
        self._cache_load()
        if not self.logged_in:
            self.login()
        resource = "/" + path.strip("/").split("/")[0]
        # Autenticação se prova ANTES de qualquer escrita, só com
        # leitura em /resellers (provada no aparelho v12), variante
        # por variante. Nunca pelo recurso do pedido: /servers dá
        # 403 com a sessão boa e travava o trial inteiro (v17).
        # v39: auth cacheada pula a prova; recusa provada
        # (401/403 = nada criado) invalida, reprova/reloga 1x e
        # repete a chamada 1x. Rede ambígua nunca repete POST.
        if path == self._probe_path() and method == "GET" \
                and not self._auth_proved:
            return self._probe_auth(path)
        if not self._auth_proved:
            self.call("GET", self._probe_path())
        try:
            return self._call_auth(method, path, body)
        except DeliveryError as exc:
            if not self._cached_auth or exc.status not in (401, 403):
                raise
            self._diag("Cache de auth recusado "
                       f"({exc.status}) — invalidando e "
                       "reprovando sessão uma vez")
            self._cache_invalidate_auth()
            self.logged_in = True
            self._probe_auth(self._probe_path())
            return self._call_auth(method, path, body)

    def _probe_auth(self, path: str):
        try:
            return self._probe_auth_once(path)
        except DeliveryError as exc:
            if exc.step not in ("api-auth", "sessao-expirada") \
                    or self._relogged or not self.email \
                    or not self.password:
                raise
            # Sessão expirada de verdade: reloga UMA vez com a
            # senha salva e prova de novo. Verificação humana
            # sobe como erro próprio (tela no app), sem martelar.
            self._relogged = True
            self._diag("Sessão do painel recusada — relogando "
                       "automaticamente com a senha salva")
            try:
                self.login(force=True)
            except HumanVerificationRequired:
                raise
            except DeliveryError:
                raise exc  # erro original: nada foi criado
            return self._probe_auth_once(path)

    def _probe_auth_once(self, path: str):
        """403-sem-cookie -> 200-com-cookie se resolve aqui.

        Cada variante é só GET de prova; escrita nenhuma acontece
        até uma variante abrir a leitura com formato validado.
        Bases conhecidas primeiro; mapa do bundle só se elas
        falharem — sem baixar o bundle à toa nem martelar.
        Desafio Cloudflare (step cloudflare) para tudo na hora.
        """
        assert path == self._probe_path()  # prova é só leitura
        last = None
        tried = []
        phases = [self._bases(path, discover=False)]
        for phase, phase_bases in enumerate(phases):
            for index, auth in enumerate(self._auth_variants()):
                mode, tok = auth
                if mode == "cookie+xsrf":
                    self._prime_csrf()
                if index or phase:
                    bases = []
                    for base in (self.base, "/api", *phase_bases):
                        if base and base not in bases \
                                and len(bases) < 3:
                            bases.append(base)
                else:
                    bases = phase_bases
                try:
                    data = self._call_auth(
                        "GET", path, None, auth=auth, bases=bases)
                except DeliveryError as exc:
                    if exc.step not in ("api-auth",
                                        "sessao-expirada"):
                        raise
                    last = exc
                    if mode not in tried:
                        tried.append(mode)
                    continue
                self.auth_mode = mode
                if tok:
                    self.token = tok
                self._auth_proved = True
                self._cached_auth = False
                self._cache_save()
                cookie_names = ",".join(
                    sorted(self.export_cookies())) or "-"
                self._diag(
                    f"Autenticação provada: modo {mode} "
                    f"via {self.transport_name} "
                    f"(cookies: {cookie_names}; token: "
                    f"{'sim len=' + str(len(tok)) if tok else 'nao'}; "
                    f"UA: {'real' if self.user_agent else 'reserva'})")
                self._save()
                return data
            if phase == 0 and not self._discovered:
                # Bases conhecidas não abriram: agora sim o mapa
                # do bundle. Base do mapa prova até lista vazia
                # (rota real da SPA), mesmo já sendo candidata.
                routes = self.discover_routes()
                map_bases = []
                for base in self._bases(path, discover=False):
                    if any(r == base + path for r in routes) \
                            and base not in map_bases:
                        map_bases.append(base)
                if map_bases:
                    phases.append(map_bases)
        self._diag("Variantes de autenticação tentadas: "
                   + ", ".join(tried))
        raise last or DeliveryError(
            "api-auth", "Nenhuma variante de sessão abriu /resellers")

    def _call_auth(self, method: str, path: str,
                   body: dict | None = None, auth=None, bases=None):
        resource = "/" + path.strip("/").split("/")[0]
        attempts = []
        if bases is None:
            # v23: base já provada é a ÚNICA. Vagar pelas outras
            # bases fazia a última ("") devolver o HTML da SPA
            # 200 e mascarar o status real de /api/packages —
            # além de martelar 6 chamadas por nome tentado.
            bases = [self.base] if self.base and self._auth_proved \
                else self._bases(path)
        for base in bases:
            url = f"{self._panel()}{base}{path}"
            try:
                resp = self._request(method, url, body, auth=auth)
            except requests.RequestException as exc:
                attempts.append(f"{base or '/'}{path}=rede")
                if base == self.base and self.base:
                    raise
                continue
            attempt = f"{base or '/'}{path}={resp.status_code}"
            if resp.status_code in (401, 403):
                # Motivo do painel no log (sem segredo): distingue
                # "Unauthenticated" de permissão/WAF no próximo 403.
                message = self._message(resp)
                if message:
                    attempt += f"({message[:60]})"
            attempts.append(attempt)
            if resp.status_code == 429:
                raise DeliveryError("api-rate",
                                    "Limite do painel — tentar depois")
            if resp.status_code >= 400:
                # Leitura de recurso sem permissão/nome errado na
                # base provada (ex.: /servers 403) NÃO é sessão
                # expirada: segue tentando as outras bases/nomes.
                if method == "GET" and resp.status_code in (403, 404) \
                        and path != self._probe_path():
                    continue
                # Base provada errou de verdade: não mascarar trocando
                # de base no meio de uma escrita. Na PROVA de auth
                # (GET /resellers) segue pras outras bases/variantes:
                # base salva pode ter envelhecido junto com a sessão.
                probing = auth is not None and method == "GET" \
                    and path == self._probe_path()
                if base == self.base and self.base and not probing:
                    if resp.status_code in (401, 403):
                        self.logged_in = False
                        raise DeliveryError(
                            "sessao-expirada",
                            f"Sessão do painel recusada "
                            f"({resp.status_code}) — logar de novo no app")
                    field_errors = {}
                    try:
                        data_err = resp.json()
                        if isinstance(data_err, dict) and isinstance(
                                data_err.get("errors"), dict):
                            field_errors = data_err["errors"]
                    except Exception:
                        pass
                    if resp.status_code == 422 and not field_errors:
                        # 422 só com mensagem (real: "...para o
                        # campo status."): extrai o campo pra
                        # adaptação completar na mesma tentativa.
                        probe = DeliveryError(
                            "api", resp.text[:300], status=422)
                        field_errors = {
                            f: ["obrigatório"]
                            for f in fields_from_422(probe)}
                    raise DeliveryError(
                        "api", f"Painel {method} {base}{path} -> "
                               f"{resp.status_code}: {resp.text[:300]}",
                        status=resp.status_code, errors=field_errors)
                continue
            try:
                data = self._parse(resp, method, path)
            except DeliveryError:
                if method != "GET":
                    raise
                # Leitura sem JSON = nome de rota errado (HTML da
                # SPA) ou recusa disfarçada: registra status/corpo
                # e segue pro próximo nome, sem abortar a entrega.
                attempts[-1] += \
                    f"(sem-json {self._body_summary(resp)})"
                continue
            # Rota do mapa tem que casar EXATO com base+path:
            # /api/panel/resellers não prova a base /api (lista
            # vazia chutada provando era o risco da v11).
            from_map = any(
                r == base + path or r.startswith(base + path + "/")
                for r in self._routes)
            if method == "GET" and not self._shape_ok(
                    path, data, allow_empty=from_map or base == self.base):
                attempts[-1] += "(formato)"
                continue
            if base != self.base:
                self.base = base
                if self.on_base:
                    self.on_base(base)
                self._diag(f"Rota de sessão provada: {base or '/'} "
                           f"(leitura {path} OK)")
            return data
        self._diag("Rotas de sessão tentadas: " + ", ".join(attempts))
        raise DeliveryError(
            "api-auth",
            "Sessão do painel não abriu as rotas internas ("
            + ", ".join(attempts[:8]) + ") — logar de novo no app; "
            "nada foi criado nem duplicado")

    # --- operações ---
    def _list(self, path: str, key: str) -> list[dict]:
        return self._rows(self.call("GET", path), key) or []

    def _list_any(self, resource: str,
                  allow_empty: bool = False) -> list[dict]:
        """Lista por qualquer nome que o painel use de verdade.

        Ordem: rota do mapa do bundle (qualquer sinônimo do
        recurso), nome principal, aliases. Só leitura com formato
        validado na base provada; escrita continua só nela. Lista
        vazia de servidores/pacotes não prova nada (painel tem
        servidor e pacote): segue pro próximo nome. Se nenhum
        abrir, erro com todas as tentativas — nada duplicado.
        """
        self._cache_load()
        cached_path = self._route_cache.get(resource)
        if cached_path:
            try:
                rows = self._list(cached_path, resource)
                if rows or allow_empty:
                    self._diag(
                        f"Cache Sigma v39: rota {resource} "
                        f"{self.base}{cached_path} ({len(rows)})")
                    return rows
            except DeliveryError as exc:
                if exc.step in ("sessao-expirada", "api-rate",
                                "cloudflare"):
                    raise
            self._cache_invalidate_route(resource)
        synonyms = set(self._ALIASES.get(resource, (resource,)))
        candidates: list[str] = []
        configured = self._sigma_route(resource, "/" + resource)
        if configured not in candidates:
            candidates.append(configured)
        for route in self.discover_routes():
            clean = route.replace("{id}", "").rstrip("/")
            last_seg = clean.rsplit("/", 1)[-1].lower()
            if last_seg in synonyms \
                    and "reseller-api" not in clean:
                # Rota do mapa já traz a base; tira a base provada
                # pra call() remontar sem duplicar prefixo.
                path = clean
                if self.base and path.startswith(self.base + "/"):
                    path = path[len(self.base):]
                elif path.startswith("/api/") and self.base == "/api":
                    path = path[4:]
                if path not in candidates:
                    candidates.append(path)
        for alias in self._ALIASES.get(resource, (resource,)):
            if "/" + alias not in candidates:
                candidates.append("/" + alias)
        last = None
        for path in candidates:
            try:
                rows = self._list(path, resource)
            except DeliveryError as exc:
                last = exc
                if exc.step in ("sessao-expirada", "api-rate"):
                    raise
                continue
            if not rows and not allow_empty:
                self._diag(f"Rota {self.base}{path} devolveu lista "
                           f"vazia de {resource} — tentando o "
                           "próximo nome")
                continue
            if path != "/" + resource:
                self._diag(f"Rota reserva de {resource} entregou a "
                           f"leitura: {self.base}{path} "
                           "(principal recusou)")
            self._route_cache[resource] = path
            self._cache_save()
            return rows
        raise last or DeliveryError(
            "api-auth", f"Nenhuma rota de {resource} abriu")

    def _row_role_value(self, row: dict):
        label = None
        for key in self._LABEL_KEYS:
            if isinstance(row.get(key), str) and row.get(key):
                label = row[key]
                break
        if label:
            pairs = self._role_values_from(row, label)
            if pairs:
                return pairs[0][0]
        return row.get("role") or label or "Revenda"

    def reset_reseller_password(self, row_or_id, password: str,
                                defaults: dict | None = None):
        """Revenda existente sem senha salva: redefine e entrega.

        Provado no aparelho (v11): PATCH /api/resellers/{id} valida o
        formulário inteiro e responde 422 "username field is
        required" se só mandar a senha. Então manda username +
        confirmação da senha desde o início e, se o painel pedir
        outro campo (role, credits, email...), completa com o valor
        JÁ EXISTENTE da revenda e reenvia na mesma tentativa — sem
        descobrir campo a campo a cada APK novo. Créditos só entram
        se o painel exigir; se exigir mínimo 10, manda 10 e o motor
        ajusta o saldo pro pacote logo depois, conferindo na lista.
        """
        row = row_or_id if isinstance(row_or_id, dict) else {}
        rid = row_id(row) if row else row_or_id
        defaults = defaults or {}
        username = str(row.get("username")
                       or defaults.get("username") or "")
        if not username:
            raise DeliveryError(
                "revenda-dados",
                "Revenda existente sem username — NÃO entreguei")
        payload = {
            "username": username,
            "password": password,
            "password_confirmation": password,
            "force_password_change": True,
            "force_change_password": True,
            "must_change_password": True,
        }

        def fill(field: str):
            """Valor existente pro campo que o painel exigiu."""
            if row.get(field) not in (None, ""):
                return row[field]
            if defaults.get(field) not in (None, ""):
                return defaults[field]
            known = {
                # v31/v32: o valor interno que a API guarda
                # manda; "Revenda" é só o rótulo da tela —
                # mandar o rótulo tomou 400 na criação
                # (2026-12-14 20:25 e 20:40). Aprende de
                # qualquer campo irmão do rótulo na linha.
                "role": self._row_role_value(row),
                "credits": row_credits(row) if row_credits(row)
                           is not None else 0,
                "name": username,
                "status": "ACTIVE",
                "whatsapp": "", "telegram": "", "note": "",
                "membership_active": "NO",
                "disable_after_days_without_recharge": 0,
                "password_confirmation": password,
            }
            return known.get(field)

        last = None
        for method in ("PATCH", "PUT"):
            body = dict(payload)
            for _round in range(8):
                try:
                    return self.call(method, f"/resellers/{rid}", body)
                except DeliveryError as exc:
                    last = exc
                    if exc.step in ("sessao-expirada", "api-rate"):
                        raise
                    if exc.status in (404, 405):
                        break  # método errado: tenta o próximo
                    if exc.status != 422 or not fields_from_422(exc):
                        break
                    added = False
                    for field in fields_from_422(exc):
                        field = str(field).split(".")[0]
                        if field == "credits" and \
                                isinstance(body.get("credits"), (int, float)) \
                                and body["credits"] < 10:
                            # Formulário exige mínimo 10: manda 10,
                            # motor remove o excedente e confere saldo.
                            body["credits"] = 10
                            added = True
                            continue
                        if field in body:
                            continue
                        value = fill(field)
                        if value is None:
                            continue
                        body[field] = value
                        added = True
                    if not added:
                        break
                    self._diag(
                        "Painel pediu campo(s) "
                        + ", ".join(sorted(fields_from_422(exc)))
                        + f" no {method} da revenda — reenviando com "
                          "os valores existentes")
            # 422 sem campo novo pra completar: PUT repetiria o erro.
            if last is not None and last.status == 422:
                break
        raise last

    def list_resellers(self) -> list[dict]:
        rows = self._list(self._sigma_route("resellers", "/resellers"), "resellers")
        # v31: guarda a última lista lida — é dela que a criação
        # aprende o valor real da permissão, sem chamada extra
        # (o motor já lista antes de criar, anti-duplicado).
        self._last_resellers = rows
        return rows

    def find_reseller(self, username: str) -> dict | None:
        for row in self.list_resellers():
            if norm(str(row.get("username") or "")) == norm(username):
                return row
        return None

    # --- v32: aprender o valor interno da permissão ---
    # Erro real repetido (2026-12-14 20:25 v30, 20:40 v31):
    # POST /api/resellers -> 400 "Você não tem permissão para
    # criar um revenda com essa permissão" e NENHUM valor
    # aprendido no log. A v31 só aprendia de linhas com
    # role_label — a lista real aparentemente não traz esse
    # campo, então ela caiu no rótulo "Revenda" de novo, calada.
    # Agora: (1) o log registra os campos de permissão vistos
    # na lista (sanitizado, sem dado pessoal); (2) o valor se
    # aprende de QUALQUER campo da linha (role, permission,
    # type, group, level, profile, *_id, objeto aninhado);
    # (3) sem valor na lista, busca no detalhe de revenda
    # existente, nas opções do formulário no bundle da SPA e
    # nas rotas de opções do mapa. Só valor que o próprio
    # painel mostra entra na fila de tentativas — nunca chute.
    _PERM_KEY = re.compile(
        r"role|permission|permiss|type|group|level|profile|"
        r"access|master|parent|owner|country|can_create|"
        r"is_master|reseller_type", re.I)
    _LABEL_KEYS = ("label", "name", "title", "text", "nome",
                   "role_label", "permission_label", "role_name",
                   "permission_name", "type_label", "type_name",
                   "group_label", "group_name")
    _VALUE_KEYS = ("role", "permission", "type", "group",
                   "level", "profile", "access", "value",
                   "code", "key", "role_id", "permission_id",
                   "type_id", "group_id", "level_id",
                   "profile_id", "id")

    @staticmethod
    def _nodes(obj, depth=0):
        """Todo dict dentro da estrutura (linha, aninhados)."""
        if depth > 4:
            return
        if isinstance(obj, dict):
            yield obj
            for value in obj.values():
                yield from SigmaClient._nodes(value, depth + 1)
        elif isinstance(obj, list):
            for item in obj[:80]:
                yield from SigmaClient._nodes(item, depth + 1)

    @staticmethod
    def _safe_perm_value(key: str, value) -> str | None:
        """Valor seguro pra log: escalar curto, sem dado
        pessoal. Id de pai/master vira <id> (só presença)."""
        low = str(key).lower()
        if any(w in low for w in ("parent", "master_reseller",
                                  "owner")) and \
                value not in (None, "", 0):
            return "<id>"
        if isinstance(value, bool):
            return str(value)
        if isinstance(value, (int, float)):
            return str(value)
        if isinstance(value, str) and 0 < len(value) <= 40 \
                and "@" not in value and re.fullmatch(
                    r"[A-Za-zÀ-ÿ0-9 _.\-/]+", value):
            return value
        return None

    def _perm_summary(self, rows, source: str) -> str:
        """Campos de permissão vistos, sanitizados: é a prova
        do que a lista/detalhe realmente traz (v31 não logava
        nada e o erro se repetiu sem pista)."""
        seen: dict[str, list[str]] = {}
        for node in self._nodes(rows):
            for key, value in node.items():
                if not self._PERM_KEY.search(str(key)):
                    continue
                if isinstance(value, dict):
                    for k2, v2 in value.items():
                        safe = self._safe_perm_value(k2, v2)
                        if safe is not None:
                            seen.setdefault(
                                f"{key}.{k2}", [])
                            if safe not in seen[f"{key}.{k2}"] \
                                    and len(seen[f"{key}.{k2}"]) < 6:
                                seen[f"{key}.{k2}"].append(safe)
                    continue
                safe = self._safe_perm_value(key, value)
                if safe is not None:
                    seen.setdefault(str(key), [])
                    if safe not in seen[str(key)] \
                            and len(seen[str(key)]) < 6:
                        seen[str(key)].append(safe)
        parts = [f"{k}={'/'.join(v)}"
                 for k, v in sorted(seen.items())]
        return (f"Campos de permissão em {source}: "
                + (", ".join(parts)[:520] if parts
                   else "nenhum campo de permissão visto"))

    def _role_values_from(self, data, target_label: str):
        """[(valor, campo_origem)] pareados com o rótulo alvo:
        {role_id:7, role_name:"Revenda"},
        {permission:{id:7,name:"Revenda"}},
        {value:5,label:"Revenda"}, {"Revenda":"RESELLER"}.
        Réplica v32 pegou os falsos: id da LINHA (irmão de
        role_label) e o nome do campo (role="Revenda") NÃO são
        valor interno — só irmão de chave-rótulo conta, e id
        puro só em objeto-opção (name/label + id/value)."""
        found: list[tuple] = []
        target = norm(target_label)
        field_names = {"label", "name", "title", "text",
                       "value", "code", "key", "id", "role",
                       "permission", "type", "group", "level",
                       "profile", "access"}
        for node in self._nodes(data):
            for key, value in node.items():
                if norm(str(key)) == target and isinstance(
                        value, (str, int)) and \
                        norm(str(value)) != target:
                    pair = (value, "role")
                    if pair not in found:
                        found.append(pair)
                if isinstance(value, str) \
                        and norm(value) == target \
                        and re.fullmatch(r"[A-Za-z0-9_\-]{2,40}",
                                         str(key)) \
                        and norm(str(key)) not in field_names \
                        and not str(key).lower().endswith(
                            ("_label", "_name", "_id")):
                    pair = (str(key), "role")
                    if pair not in found:
                        found.append(pair)
            label_keys = [k for k in self._LABEL_KEYS
                          if isinstance(node.get(k), str)
                          and norm(node[k]) == target]
            if not label_keys:
                continue
            option_like = any(k in ("label", "name", "title",
                                    "text")
                              for k in label_keys)
            for key in self._VALUE_KEYS:
                if key in label_keys or key not in node:
                    continue
                if key == "id" and not option_like:
                    continue  # id da linha, não da permissão
                value = node[key]
                if isinstance(value, (str, int)) \
                        and value not in (None, "") \
                        and norm(str(value)) != target:
                    pair = (value, key)
                    if pair not in found:
                        found.append(pair)
        return found

    def _role_from_details(self, rows, target_label: str):
        """Detalhe de revenda existente (GET conhecido) pode
        trazer o formulário inteiro com o valor interno."""
        tried = 0
        for row in rows or []:
            if tried >= 3 or not isinstance(row, dict):
                continue
            rid = row_id(row)
            if rid is None:
                continue
            tried += 1
            try:
                data = self.call("GET", f"/resellers/{rid}")
            except Exception as exc:
                self._diag("Detalhe de revenda não abriu pra "
                           f"aprender a permissão ({type(exc).__name__})")
                continue
            self._diag(self._perm_summary(
                data, "detalhe de revenda existente"))
            found = self._role_values_from(data, target_label)
            if found:
                return found
        return []

    @staticmethod
    def _role_from_bundle_text(text: str, target_label: str):
        """Opções do formulário no bundle: {value:X,label:
        "Revenda"} em qualquer ordem/chave. Só par no mesmo
        objeto (janela curta) conta — valor solto não entra."""
        found: list[tuple] = []
        if not text:
            return found
        label_re = re.compile(
            r"""(?:label|name|title|text|children)\s*:\s*"""
            r"""["'`]""" + re.escape(target_label) + r"""["'`]""")
        value_re = re.compile(
            r"""(?:value|id|code|key|role|permission|type)"""
            r"""\s*:\s*(?:["'`]([^"'`]{1,40})["'`]|(\d{1,6}))""")
        for match in label_re.finditer(text):
            # "Revenda" dentro de "Revenda Master" não é o alvo.
            tail = text[match.end():match.end() + 8]
            if target_label == "Revenda" and \
                    tail.startswith(" Master"):
                continue
            window = text[max(0, match.start() - 260):
                          match.end() + 260]
            scored = []
            for vm in value_re.finditer(window):
                value = vm.group(1) or vm.group(2)
                if not value or norm(str(value)) == \
                        norm(target_label):
                    continue
                if " " in str(value) or "/" in str(value):
                    continue
                dist = abs(vm.start() - 260)
                bonus = 0 if re.search(
                    r"reseller|permission|role", window, re.I) \
                    else 500
                scored.append((dist + bonus, value))
            for _score, value in sorted(scored):
                pair = (int(value) if str(value).isdigit()
                        else value, "role")
                if pair not in found:
                    found.append(pair)
                break  # só o par mais próximo do rótulo
        # Mapa enum: {"Revenda":"RESELLER"} / reverso.
        for pattern in (
                r"""["'`]""" + re.escape(target_label) +
                r"""["'`]\s*:\s*["'`]([A-Za-z0-9_\-]{2,40})["'`]""",
                r"""["'`]([A-Za-z0-9_\-]{2,40})["'`]\s*:\s*"""
                r"""["'`]""" + re.escape(target_label) + r"""["'`]"""):
            for match in re.finditer(pattern, text):
                pair = (match.group(1), "role")
                if norm(match.group(1)) != norm(target_label) \
                        and pair not in found:
                    found.append(pair)
        return found[:8]

    def _role_from_bundle(self, target_label: str):
        if not self._bundle_texts:
            try:
                self.discover_routes()
            except Exception:
                pass
        found: list[tuple] = []
        for text in self._bundle_texts:
            for pair in self._role_from_bundle_text(
                    text, target_label):
                if pair not in found:
                    found.append(pair)
        if found:
            self._diag(
                f"Permissão {target_label} no formulário do "
                f"painel = {found[0][0]!r} (opções do bundle)")
        return found

    def _role_from_option_routes(self, target_label: str):
        """Rotas de opções que o próprio bundle cita (só GET,
        só rota do mapa): /roles, /permissions, /options..."""
        try:
            routes = self.discover_routes()
        except Exception:
            routes = []
        wanted = {"role", "roles", "permission", "permissions",
                  "option", "options", "form"}
        tried = 0
        for route in routes:
            clean = route.replace("{id}", "").rstrip("/")
            segments = {seg.lower() for seg in clean.split("/")
                        if seg}
            if not segments & wanted or tried >= 6:
                continue
            path = clean
            if self.base and path.startswith(self.base + "/"):
                path = path[len(self.base):]
            elif path.startswith("/api/") and self.base == "/api":
                path = path[4:]
            tried += 1
            try:
                data = self.call("GET", path)
            except Exception as exc:
                self._diag(f"Rota de opções {path} não abriu "
                           f"({type(exc).__name__})")
                continue
            self._diag(self._perm_summary(
                data, f"rota de opções {path}"))
            found = self._role_values_from(data, target_label)
            if found:
                return found
        return []

    def _role_attempts(self, target_label: str):
        """Permissão em ordem segura.

        v43: para Revenda, a ordem remota validada manda e o
        padrão embutido começa com o provado em entrega real
        (``reseller`` minúsculo), depois ``Reseller``/``Revenda``.
        Valores aprendidos da lista/detalhe/bundle/opções entram
        depois como reservas, sem apagar nenhuma representação.
        Master mantém o aprendizado pelo próprio rótulo.
        """
        cfg = self._cfg()
        configured: list[dict] = []
        if target_label == "Revenda":
            configured = [{"role": role}
                          for role in cfg["role_candidates"]]
        elif target_label == "Revenda Master":
            configured = [{"role": role} for role in
                          cfg["master_role_candidates"]]
        cached = self._role_cache.get(target_label)
        learned: list[dict] = [dict(a) for a in cached] if cached else []
        if not learned and cfg["flags"].get(
                "role_bundle_search", True):
            rows = getattr(self, "_last_resellers", None)
            if rows is None:
                try:
                    rows = self.list_resellers()
                except Exception as exc:
                    self._diag("Não deu pra aprender a permissão da "
                               f"lista ({type(exc).__name__})")
                    rows = []
            self._diag(self._perm_summary(
                rows, "lista de revendas"))
            pairs = self._role_values_from(rows, target_label)
            source = "lista de revendas"
            if not pairs:
                pairs = self._role_from_details(rows, target_label)
                source = "detalhe de revenda existente"
            if not pairs:
                pairs = self._role_from_bundle(target_label)
                source = "opções do formulário (bundle)"
            if not pairs:
                pairs = self._role_from_option_routes(target_label)
                source = "rota de opções do painel"
            for value, key in pairs:
                update = {"role": value}
                if key not in ("role", "value", "code", "key", "id"):
                    update[key] = value
                if update not in learned:
                    learned.append(update)
            if learned:
                self._diag(
                    f"Permissão {target_label} aprendida = "
                    f"{learned[0]['role']!r} (de {source})")
                self._role_cache[target_label] = [
                    dict(a) for a in learned]
                self._cache_save()
        attempts: list[dict] = []
        for update in configured + learned + [
                {"role": target_label}]:
            if update not in attempts:
                attempts.append(dict(update))
        if target_label == "Revenda":
            self._diag(
                "Permissão Revenda ordem v43: "
                + " > ".join(str(a["role"]) for a in attempts[:6]))
        return attempts

    def _role_candidates(self, target_label: str) -> list:
        return [a["role"] for a in
                self._role_attempts(target_label)]

    def _parent_and_country(self, payload: dict) -> None:
        """Formulário traz Revenda Master já preenchido e País:
        se as linhas existentes concordam (maioria) num campo
        de pai/master e num país, manda igual — valor do
        próprio painel, nunca inventado. Log só o nome do
        campo, sem o id."""
        rows = getattr(self, "_last_resellers", None) or []
        if not rows:
            return
        for key in ("master_reseller_id", "parent_reseller_id",
                    "parent_id", "master_id", "owner_id"):
            values = [r.get(key) for r in rows
                      if isinstance(r, dict)
                      and r.get(key) not in (None, "", 0)]
            if len(values) >= max(1, len(rows) // 2):
                top = max(set(values), key=values.count)
                if values.count(top) >= len(values) * 0.6 \
                        and key not in payload:
                    payload[key] = top
                    self._diag(
                        f"Campo {key} preenchido como no "
                        "formulário (valor das revendas "
                        "existentes)")
                break
        countries = [r.get("country") for r in rows
                     if isinstance(r, dict)
                     and isinstance(r.get("country"), str)
                     and r.get("country")]
        if countries and "country" not in payload:
            top = max(set(countries), key=countries.count)
            if countries.count(top) >= len(countries) * 0.6:
                payload["country"] = top

    def create_reseller(self, body: dict) -> dict:
        """Cria revenda com o formulário COMPLETO de uma vez (v30).

        Erro real (2026-12-14 19:44): POST /api/resellers -> 422
        "É obrigatória a indicação de um valor para o campo
        status" — só mensagem, sem dicionário `errors`. A v29
        mandou status, mas (a) a adaptação exigia `errors` e não
        dispararia pro próximo campo, e (b) nem chegou a tentar:
        herdou a pausa de tentativas do erro da v28 (corrigido
        no motor: versão nova zera a pausa). Agora todos os
        campos conhecidos do formulário vão desde o início
        (status, confirmação, forçar troca, permissão, créditos,
        nome/e-mail/WhatsApp/telegram, servidores em branco,
        mensalista desmarcado no pré-pago, observação) e qualquer
        422 de campo conhecido — com `errors` ou só mensagem —
        completa/troca a representação e reenvia na mesma
        tentativa (422 = nada criado, seguro reenviar). Campo
        sem valor conhecido para e loga — nunca chuta.
        """
        payload = dict(body)
        payload.setdefault("status", "ACTIVE")
        if payload.get("password"):
            payload.setdefault("password_confirmation",
                               payload["password"])
        payload.setdefault("force_password_change", True)
        payload.setdefault("force_change_password", True)
        payload.setdefault("must_change_password", True)
        payload.setdefault("role", "Revenda")
        # v31/v32: troca o rótulo pelo valor real aprendido do
        # painel (lista/detalhe/bundle/opções — v31 só olhava
        # role_label e caiu no rótulo de novo, 400 repetido);
        # se recusar (400 de permissão / 422 de role), tenta a
        # próxima representação conhecida na MESMA tentativa
        # (400/422 = nada criado, seguro reenviar).
        role_attempts = self._role_attempts(
            str(payload.get("role") or "Revenda"))
        payload.update(role_attempts[0])
        self._parent_and_country(payload)
        payload.setdefault("credits", 10)
        payload.setdefault("name", payload.get("username") or "")
        payload.setdefault("email", "")
        payload.setdefault("whatsapp", "")
        payload.setdefault("telegram", "")
        payload.setdefault("note", "")
        # Servidores: não mexer (pré-pago) / em branco
        # (mensalista) — vai vazio, igual ao formulário.
        payload.setdefault("servers", [])
        # Mensalista desmarcado no pré-pago; no pós o motor já
        # manda YES + os campos membership_*.
        payload.setdefault("membership_active", "NO")
        payload.setdefault("disable_after_days_without_recharge", 0)

        def fill(field: str):
            known = {
                "status": "ACTIVE",
                "role": payload.get("role") or "Revenda",
                "credits": payload.get("credits") or 10,
                "name": payload.get("username") or "",
                "email": payload.get("email") or "",
                "whatsapp": payload.get("whatsapp") or "",
                "telegram": "", "note": payload.get("note") or "",
                "servers": [], "server": [], "server_ids": [],
                "membership_active": payload.get(
                    "membership_active") or "NO",
                "disable_after_days_without_recharge": 0,
                "password_confirmation": payload.get("password"),
                "force_password_change": True,
                "force_change_password": True,
                "must_change_password": True,
            }
            return known.get(field)

        # Representação alternativa se o campo já foi e o painel
        # recusou mesmo assim (ex.: espera booleano, não "NO").
        alternates = {
            "servers": ["", []],
            "server": ["", []],
            "server_ids": ["", []],
            "membership_active": [False, True, "NO", "YES"],
            "status": [1, "ACTIVE", True],
            "force_password_change": [1, True],
            "force_change_password": [1, True],
            "must_change_password": [1, True],
        }

        role_index = [0]

        def next_role() -> bool:
            """Próxima representação conhecida da permissão."""
            current = payload.get("role")
            while role_index[0] + 1 < len(role_attempts):
                role_index[0] += 1
                update = role_attempts[role_index[0]]
                if update.get("role") == current and \
                        len(update) == 1:
                    continue
                payload.update(update)
                self._diag(
                    "Painel recusou a permissão "
                    f"{current!r} — tentando "
                    f"{update.get('role')!r} "
                    "(representação conhecida do painel)")
                return True
            return False

        last = None
        for _round in range(12):
            # v37: payload da criação no log (sem senha/e-mail) —
            # se o painel recusar, dá pra diagnosticar de
            # primeira o que foi enviado (username/créditos/role).
            self._diag(
                "Criando revenda "
                f"{payload.get('username')} com "
                f"{payload.get('credits')} créditos, role="
                f"{payload.get('role')!r}, campos="
                + ",".join(sorted(payload)))
            try:
                return self.call("POST", self._sigma_route("resellers", "/resellers"), payload)
            except DeliveryError as exc:
                last = exc
                if exc.step in ("sessao-expirada", "api-rate",
                                "cloudflare"):
                    raise
                # v31: 400 de permissão (erro real 2026-12-14
                # 20:25) — nada criado; troca a representação
                # do role pela próxima conhecida e reenvia.
                if exc.status == 400 and "permiss" in norm(str(exc)):
                    if next_role():
                        continue
                    raise
                # v33: criação vai com créditos exatos do
                # pacote; se a API também exige o mínimo 10 do
                # formulário, sobe pra 10 e o motor remove o
                # excedente depois (saldo conferido).
                if exc.status in (400, 422) and \
                        isinstance(payload.get("credits"),
                                   (int, float)) and \
                        payload["credits"] < 10 and \
                        ("credit" in norm(str(exc))
                         or "menos de 10" in norm(str(exc))):
                    payload["credits"] = 10
                    self._diag(
                        "Painel exige mínimo 10 créditos na "
                        "criação — criando com 10 e removendo o "
                        "excedente depois")
                    continue
                if exc.status != 422:
                    raise
                fields = fields_from_422(exc)
                if any(f in ("role", "permission") for f in fields) \
                        and next_role():
                    continue
                if not fields:
                    raise
                added = False
                for field in fields:
                    if field == "credits" and isinstance(
                            payload.get("credits"), (int, float)) \
                            and payload["credits"] < 10:
                        # Formulário exige mínimo 10: manda 10,
                        # motor remove o excedente e confere saldo.
                        payload["credits"] = 10
                        added = True
                        continue
                    if field not in payload:
                        value = fill(field)
                        if value is None:
                            continue
                        payload[field] = value
                        added = True
                        continue
                    # Já foi e recusou: tenta a outra
                    # representação conhecida, uma por rodada.
                    for alt in alternates.get(field, []):
                        if alt != payload[field] and not (
                                isinstance(alt, bool)
                                and isinstance(payload[field], bool)
                                and alt == payload[field]):
                            payload[field] = alt
                            added = True
                            break
                self._diag(
                    "Painel pediu campo(s) "
                    + ", ".join(sorted(fields))
                    + " na criação da revenda"
                    + (" — reenviando com os valores conhecidos"
                       if added else " — sem valor conhecido, parei"))
                if not added:
                    raise
        raise last

    # --- v33: rota de créditos aprendida do painel ---
    # Erro real (2026-12-14 20:55, v32 no aparelho): permissão
    # destravou (role=reseller), revenda criada com 10 créditos,
    # mas POST /api/resellers/{id}/credits/remove -> 404 "The
    # route ... could not be found" e o pre1 ficou na fila sem
    # e-mails. Essa rota foi INVENTADA nas primeiras versões e
    # nunca tinha sido provada (criação nova nunca tinha passado
    # até a v32). O modal real é um só — "Adicionar créditos"
    # com tipo Remover, prévia Saldo Atual/Após Remoção (código
    # da automação de tela antiga) — e o mapa do bundle cita
    # /credits. Agora a rota se aprende do que o próprio painel
    # mostra: literais de caminho com "credit" no bundle (com
    # método/corpo do contexto e proximidade dos rótulos do
    # modal), rotas do mapa e chunks preguiçosos de revenda.
    # Rota do sentido oposto, histórico/relatório e as duas
    # inventadas que deram 404 real nunca entram. 404/405/422/
    # 400 = nada aplicado, seguro tentar a próxima conhecida;
    # 2xx só vale com saldo conferido na lista (igual ao alvo);
    # saldo mexeu pra outro valor = para na hora, nunca empilha
    # ajuste em cima de ajuste.
    _CREDIT_ADD = ("add", "adicionar", "deposit", "recharge",
                   "recarregar", "topup", "top-up", "increase",
                   "increment", "plus")
    _CREDIT_REMOVE = ("remove", "remover", "retirar", "debit",
                      "subtract", "decrease", "decrement",
                      "withdraw", "minus", "deduct")
    # v34 (log real 2026-12-14 21:18, v33): as candidatas
    # genéricas /Credits, /credits, /creditos e
    # /resellers/credit-transactions deram 404, e a fila caiu
    # em POST /credit-purchase -> 500 "painel sendo
    # atualizado" — compra de créditos pra si e billing NÃO
    # são o modal de ajustar a sub-revenda. Compra/billing/
    # pedido/pagamento nunca entram, mesmo perto de rótulo;
    # candidata só vale com contexto real do modal
    # (Saldo Atual/Após Remoção/Adicionar créditos perto),
    # caminho de revenda, ou corpo com id+tipo do modal.
    _CREDIT_DEAD = ("/resellers/{id}/credits/remove",
                    "/resellers/{id}/credits/add",
                    "/resellers/credit-transactions",
                    "/subresellers/credit-transactions",
                    # Genéricas: 404 real na v33 (21:18).
                    "/credits", "/Credits", "/creditos",
                    "/credit", "/credito")
    _CREDIT_EXCLUDED = {
        "purchase", "purchases", "buy", "billing", "order",
        "orders", "checkout", "payment", "payments", "invoice",
        "invoices", "domain", "domains", "subscription",
        "subscriptions", "shop", "store", "gateway", "pix",
        "history", "historico", "transactions", "transaction",
        "transacoes", "transacao", "report", "relatorio",
        "logs", "extract", "extrato", "list", "comprar",
        "compra", "compras", "pagamento", "pagamentos",
        "pedido", "pedidos", "fatura", "faturas"}
    # v36: no chunk do componente os textos vêm por chave
    # i18n (t("CreditsConsumed")), sem frase PT perto da
    # chamada — chave do modal também é contexto do modal.
    _CREDIT_LABEL = re.compile(
        r"adicionar\s+cr|remover\s+cr|retirar\s+cr|"
        r"saldo\s+atual|ap[oó]s\s+(?:remo|adi)|"
        r"add\s+credits|remove\s+credits|"
        r"CreditsConsumed|CrditsConsomms|RemoveCredits|"
        r"AddCredits|CurrentBalance|AfterRemoval|"
        r"AfterAddition|CreditsBalance", re.I)

    @classmethod
    def _credit_action_of(cls, path: str) -> str | None:
        low = norm(path)
        if any(w in low for w in cls._CREDIT_REMOVE):
            return "remove"
        if any(w in low for w in cls._CREDIT_ADD):
            return "add"
        return None

    @classmethod
    def _normalize_credit_path(cls, raw: str,
                               allow_balance: bool = False
                               ) -> str | None:
        path = (raw or "").strip().split("?")[0].split("#")[0]
        path = re.sub(r"\$\{[^}]*\}", "{id}", path)
        # v35: variável de base no começo da chamada dinâmica
        # (`${baseUrl}/resellers/${id}/credits`) vira {id} na
        # troca acima — é base, não id: fora do caminho final.
        if path.startswith("{id}/") or path.startswith("/{id}/"):
            rest = "/" + path.split("/", 2)[-1] \
                if path.startswith("/{id}/") else path[5:]
            if "reseller" in norm(rest) or \
                    "credit" in norm(rest):
                path = rest if rest.startswith("/") \
                    else "/" + rest
        path = re.sub(r":(?:id|reseller\w*|user\w*)", "{id}", path)
        path = re.sub(r"\{(?:reseller\w*|user\w*|uuid)\}",
                      "{id}", path)
        path = re.sub(
            r"^https://(?:[a-z0-9-]+\.)*"
            r"(?:starcontrole\.top|xprosoftware\.com\.br)",
            "", path)
        if "://" in path or " " in path or "\\" in path:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_./{}@\-]+", path):
            return None
        if not path.startswith("/"):
            path = "/" + path
        path = re.sub(r"/+", "/", path).rstrip("/") or "/"
        low = norm(path)
        if "credit" not in low and "credito" not in low and \
                not (allow_balance and any(
                    w in low for w in
                    ("balance", "wallet", "saldo", "adjust",
                     "transaction", "transacao"))):
            return None
        if "reseller-api" in low or "membership" in low:
            return None
        # Partes do caminho separadas por / - _ : pega
        # credit-purchase, credit-transactions, billing/... —
        # compra/billing/histórico nunca é ajuste de saldo.
        parts = {p for p in re.split(r"[/\-_]+", low.strip("{}"))
                 if p}
        blocked = parts & cls._CREDIT_EXCLUDED
        # v36: transação COM id da revenda pode ser o modal
        # (POST /resellers/{id}/credit-transactions) — a morta
        # provada foi sem id (/resellers/credit-transactions
        # 404 v33, segue em _CREDIT_DEAD). Histórico/relatório
        # e compra/billing continuam fora sempre; 404/405/422
        # = nada aplicado e saldo é conferido depois.
        if blocked and blocked <= {"transaction",
                                   "transactions",
                                   "transacao", "transacoes"} \
                and "{id}" in path:
            blocked = set()
        if blocked:
            return None
        if path in cls._CREDIT_DEAD:
            return None  # 404 real 2026-12-14: rota inventada
        if path.endswith((".js", ".css", ".png", ".svg")):
            return None
        return path

    @staticmethod
    def _safe_rejected_path(raw: str) -> str:
        """Caminho pro log dos rejeitados: só a rota, sem
        query, sem id comprido, sem dado pessoal."""
        path = re.sub(r"\$\{[^}]*\}", "{id}", raw or "")
        path = path.split("?")[0].split("#")[0].strip()
        path = re.sub(r"/[A-Za-z0-9]{10,}(?=/|$)", "/{id}", path)
        path = re.sub(r"[^A-Za-z0-9_./{}\-]", "", path)
        return path[:80]

    @classmethod
    def _credit_expressions(cls, text: str):
        """Chamadas de caminho no bundle, inclusive dinâmicas.

        v35 (log real 2026-12-14 21:32, v34): 67 rótulos do
        modal no bundle e NENHUMA candidata — o filtro só via
        literal solto com "credit". Chamada montada na hora
        (template com variável de base, concatenação
        "/resellers/" + id + "/credits", base + caminho)
        caía fora ou virava genérica rejeitada. Aqui a
        expressão inteira é resolvida pro caminho final:
        literal fica, variável de id vira {id}, variável de
        base no começo some. Só caminho que o painel mostra.
        """
        exprs = []  # (start, end, caminho_resolvido, dinamica)
        lit = r"""["'`]([^"'`\\\n]{1,140})["'`]"""
        var = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*"
        chain = re.compile(
            rf"(?:{lit}|{var})(?:\s*\+\s*(?:{lit}|{var}))+")
        spans = []
        for m in chain.finditer(text):
            parts = re.findall(
                rf"""["'`]([^"'`\\\n]*)["'`]|({var})""",
                m.group(0))
            joined = ""
            for i, (literal, name) in enumerate(parts):
                if literal:
                    joined += literal
                elif i == 0 and re.search(
                        r"base|api|url|host|origin", name, re.I):
                    continue  # variável de base: fora
                else:
                    joined += "{id}"
            low = norm(joined)
            if "/" in joined and any(w in low for w in (
                    "credit", "credito", "balance", "wallet",
                    "saldo", "reseller", "adjust",
                    "transaction")):
                exprs.append((m.start(), m.end(), joined, True))
                spans.append((m.start(), m.end()))
        for m in re.finditer(lit, text):
            if any(a <= m.start() < b for a, b in spans):
                continue  # já resolvida na concatenação
            raw = m.group(1)
            low = norm(raw)
            if any(w in low for w in (
                    "credit", "credito", "balance", "wallet",
                    "saldo", "adjust", "transaction")) or \
                    ("reseller" in low and "/" in raw):
                exprs.append((m.start(), m.end(), raw,
                              "${" in raw))
        exprs.sort()
        return exprs

    @classmethod
    def _credit_candidates_from_text(cls, text: str,
                                     action: str,
                                     rejected: list | None = None
                                     ) -> list[dict]:
        found: dict[tuple, dict] = {}
        if not text:
            return []
        labels = [m.start() for m in
                  cls._CREDIT_LABEL.finditer(text)]

        def reject(raw, reason, near_modal):
            if rejected is not None and near_modal:
                item = (cls._safe_rejected_path(raw), reason)
                if item[0] and item not in rejected:
                    rejected.append(item)

        for start, end, raw, dynamic in \
                cls._credit_expressions(text):
            before = text[max(0, start - 240):start]
            after = text[end:end + 520]
            modal_dist = min((abs(start - p) for p in labels),
                             default=None)
            near_modal = modal_dist is not None and \
                modal_dist < 3000
            method = None
            mm = list(re.finditer(
                r"\.(post|put|patch)\s*\(\s*$", before, re.I))
            if mm:
                method = mm[-1].group(1).upper()
            else:
                mm = list(re.finditer(
                    r"""method\s*:\s*["'](POST|PUT|PATCH)["']""",
                    before + after[:200], re.I))
                if mm:
                    method = mm[-1].group(1).upper()
            amount_keys = []
            for key in ("credits", "credit", "amount",
                        "credits_amount", "credit_amount",
                        "quantity", "qty", "value", "delta"):
                if re.search(rf"\b{key}\s*:", after):
                    amount_keys.append(key)
            type_key = type_value = None
            tm = re.search(
                r"""\b(type|action|operation|mode|"""
                r"""transaction_type|credit_type)\s*:\s*"""
                r"""["'`]([A-Za-z_\-]{2,24})["'`]""", after)
            if tm:
                type_key, type_value = tm.group(1), tm.group(2)
            id_key = None
            im = re.search(
                r"\b(reseller_id|resellerId|subreseller_id|"
                r"sub_reseller_id|user_id|userId)\s*:",
                after)
            if im:
                id_key = im.group(1)
            # Caminho sem "credit" só entra se for de revenda
            # com balance/wallet/saldo/adjust E contexto de
            # chamada do modal (método ou corpo do modal) —
            # senão é só rota de tela citada no bundle.
            low_raw = norm(raw)
            has_credit = "credit" in low_raw or \
                "credito" in low_raw
            # v36: caminho de saldo/transação sem "credit" e
            # sem "reseller" (ex.: /wallet/adjust com
            # reseller_id+type no corpo) também é o modal se
            # estiver perto do rótulo com método/corpo dele.
            balance_path = any(w in low_raw for w in (
                "balance", "wallet", "saldo", "adjust",
                "transaction", "transacao"))
            if not has_credit and not (
                    near_modal and (method or amount_keys
                                    or type_key or id_key)
                    and ("reseller" in low_raw
                         or balance_path)):
                reject(raw, "sem-credit-no-caminho", near_modal)
                continue
            if "/" not in raw and norm(raw) not in (
                    "credits", "credit", "creditos", "credito"):
                reject(raw, "sem-barra", near_modal)
                continue
            path = cls._normalize_credit_path(
                raw, allow_balance=not has_credit)
            if not path:
                parts = {q for q in re.split(
                    r"[/\-_]+", low_raw.strip("{}")) if q}
                if parts & cls._CREDIT_EXCLUDED:
                    reason = "compra/billing/historico"
                elif cls._safe_rejected_path(raw) in \
                        cls._CREDIT_DEAD or \
                        "/" + norm(raw).strip("/") in \
                        cls._CREDIT_DEAD:
                    reason = "rota-morta-404"
                else:
                    reason = "caminho-invalido"
                reject(raw, reason, near_modal)
                continue
            path_action = cls._credit_action_of(path)
            if path_action and path_action != action:
                reject(path, "sentido-oposto", near_modal)
                continue  # sentido oposto nunca entra
            modal = near_modal
            score = 60
            low = norm(path)
            if "reseller" in low:
                score += 25
            if path_action == action:
                score += 15
            if method:
                score += 8
            if amount_keys:
                score += 6
            if type_key:
                score += 6
            if modal:
                score += 30 if modal_dist < 800 else 18
            if dynamic:
                score += 4
            if "reseller" in low and "{id}" in path:
                score += 12
            cand = {"method": method or "POST", "path": path,
                    "amount_keys": amount_keys,
                    "type_key": type_key,
                    "type_value": type_value, "id_key": id_key,
                    "source": "bundle", "score": score,
                    # v35: modal perto vale mesmo sem método
                    # colado no literal (chamada dinâmica /
                    # função do serviço) — genérica morta e
                    # compra já saíram acima.
                    "modal": modal and bool(
                        method or dynamic or amount_keys
                        or type_key or id_key),
                    "dynamic": dynamic,
                    "neutral": path_action is None}
            key = (cand["method"], path)
            if key not in found or \
                    score > found[key]["score"]:
                found[key] = cand
        return list(found.values())

    # v41: rota provada no aparelho em 2026-12-22 (compra real
    # de revenda pre1): POST /resellers/{id}/remove-credits
    # tirou o excedente e o saldo conferiu 10→5. É a PRIMEIRA
    # candidata; PATCH de edição e busca no bundle continuam
    # como reservas, sem apagar nenhuma rota antiga.
    _CREDIT_PROVEN_ROUTE = {
        "remove": ("POST", "/resellers/{id}/remove-credits"),
    }

    def _credit_candidates(self, action: str,
                           target: int | None = None,
                           username: str | None = None,
                           discover: bool = True
                           ) -> list[dict]:
        self._cache_load()
        if discover and not self._bundle_texts:
            try:
                self.discover_routes()
            except Exception:
                pass
        by_key: dict[tuple, dict] = {}
        cfg = self._cfg()
        configured = cfg.get(
            "credit_remove_routes" if action == "remove"
            else "credit_add_routes") or []
        for i, route in enumerate(configured):
            method, path = route[0], route[1]
            cand = {
                "method": method, "path": path,
                "amount_keys": [], "type_key": None,
                "type_value": None, "id_key": None,
                "source": "config-remota-v43",
                "score": 2000 - i,
                "neutral": self._credit_action_of(path) is None}
            if method == "PATCH" and path == "/resellers/{id}":
                cand.update({
                    "kind": "edit", "variant": "patch-credits",
                    "amount_keys": ["credits"],
                    "body": ({"username": username or "",
                              "credits": target}
                             if target is not None else None),
                    "neutral": False})
            by_key[(method, path)] = cand
        proven = self._CREDIT_PROVEN_ROUTE.get(action)
        if proven and proven not in by_key:
            by_key[proven] = {
                "method": proven[0], "path": proven[1],
                "amount_keys": [], "type_key": None,
                "type_value": None, "id_key": None,
                "source": "provada-v41", "score": 1000,
                "neutral": False}
        ok = self._credit_route_ok.get(action)
        if ok and ok not in by_key:
            by_key[ok] = {"method": ok[0], "path": ok[1],
                          "amount_keys": [], "type_key": None,
                          "type_value": None, "id_key": None,
                          "source": "provada", "score": 999,
                          "neutral": self._credit_action_of(
                              ok[1]) is None}
        rejected: list = []
        bundle_texts = self._bundle_texts if cfg["flags"].get(
            "credit_bundle_search", True) else []
        for text in bundle_texts:
            for cand in self._credit_candidates_from_text(
                    text, action, rejected):
                # v34/v35: sem contexto do modal, sem caminho
                # de revenda e sem corpo id+tipo, é rota
                # genérica da tela (404 real /credits) ou de
                # compra — não tenta, mas REGISTRA o rejeitado
                # com motivo pro log (v34 não registrava).
                if not cand.get("modal") and \
                        "reseller" not in norm(cand["path"]) and \
                        not (cand.get("id_key") and
                             cand.get("type_key")):
                    item = (self._safe_rejected_path(
                                cand["path"]),
                            "sem-contexto-do-modal")
                    if item not in rejected:
                        rejected.append(item)
                    continue
                key = (cand["method"], cand["path"])
                if key not in by_key or cand["score"] > \
                        by_key[key]["score"]:
                    by_key[key] = cand
        for route in (self._routes if cfg["flags"].get(
                "credit_bundle_search", True) else []):
            path = self._normalize_credit_path(route)
            if not path or "reseller" not in norm(path):
                # Mapa sem contexto: só caminho de revenda.
                # /credits do mapa deu 404 real (v33).
                continue
            path_action = self._credit_action_of(path)
            if path_action and path_action != action:
                continue
            key = ("POST", path)
            if key not in by_key:
                by_key[key] = {
                    "method": "POST", "path": path,
                    "amount_keys": [], "type_key": None,
                    "type_value": None, "id_key": None,
                    "source": "mapa", "score": 55,
                    "neutral": path_action is None}
        self._credit_rejected = rejected[:24]
        # Edição da revenda como candidata conhecida (v35/v36):
        # PATCH /resellers/{id} é rota PROVADA no aparelho
        # (v11, reset de senha), mas no log v35 o PATCH
        # {username, credits:5} respondeu 2xx e o saldo NÃO
        # mexeu (10) — credits parcial é ignorado na edição.
        # Variantes conhecidas, nesta ordem, todas com saldo
        # conferido depois e sem tocar em senha/servidores:
        # Doc oficial da API (salva local): ResellerUpdate
        # NÃO tem credits — update não transfere crédito, por
        # desenho. PUT completo fora (risco de mexer em
        # role/status à toa). Sobram, por último e inofensivas
        # (saldo conferido): PATCH campo de saldo que a LINHA
        # mostra e PATCH credits=alvo, caso a SPA difira.
        # Score baixo: modal de verdade tenta antes.
        edit_cands: list[dict] = []
        if target is not None and not self._credit_edit_bad:
            row = {}
            for r in getattr(self, "_last_resellers", []) or []:
                if username and norm(str(
                        r.get("username") or "")) == \
                        norm(username):
                    row = r
                    break
            uname = username or row.get("username") or ""
            balance_keys = [k for k in (
                "credit_balance", "balance", "wallet",
                "saldo") if isinstance(
                    row.get(k), (int, float))]
            for i, bkey in enumerate(
                    balance_keys or ["credit_balance",
                                     "balance"]):
                edit_cands.append({
                    "method": "PATCH",
                    "path": "/resellers/{id}",
                    "amount_keys": [bkey], "type_key": None,
                    "type_value": None, "id_key": None,
                    "source": f"edicao-{bkey}",
                    "score": 35 - i, "kind": "edit",
                    "variant": f"patch-{bkey}",
                    "body": {"username": uname, bkey: target},
                    "neutral": False})
            edit_cands.append({
                "method": "PATCH", "path": "/resellers/{id}",
                "amount_keys": ["credits"], "type_key": None,
                "type_value": None, "id_key": None,
                "source": "edicao-provada", "score": 32,
                "kind": "edit", "variant": "patch-credits",
                "body": {"username": uname,
                         "credits": target},
                "neutral": False})
        # Base provada sai do caminho: call() remonta com ela.
        out = []
        for cand in list(by_key.values()) + edit_cands:
            cand = dict(cand)
            if self.base and cand["path"].startswith(
                    self.base + "/"):
                cand["path"] = cand["path"][len(self.base):]
            elif cand["path"].startswith("/api/") and \
                    self.base == "/api":
                cand["path"] = cand["path"][4:]
            out.append(cand)
        out.sort(key=lambda c: -c["score"])
        return out[:self._cfg()["limits"]["credit_max_candidates"]]

    def _fetch_credit_chunks(self) -> int:
        """Chunk preguiçoso da tela de revendas pode não ter
        sido baixado na descoberta (fila de 24): baixa os que o
        bundle cita com nome de revenda/crédito, só GET."""
        names: list[str] = []
        for text in self._bundle_texts:
            for name in self._chunk_names(text):
                if name not in names and \
                        name not in self._fetched_chunks:
                    names.append(name)
        names.sort(key=self._chunk_priority)
        # v35/v36: rótulo do modal no bundle NÃO prova que o
        # chunk do modal já veio — os 67 rótulos do log v34
        # podem ser o dicionário de tradução, longe da
        # chamada. v35 baixou só 4 (extrator só via
        # assets/NOME.js e teto curto). Agora: qualquer
        # formato de nome, revenda/crédito primeiro, depois
        # os genéricos (só GET de arquivo estático, teto).
        fetched = 0
        attempts = 0
        kept: list[str] = []
        for name in names:
            if fetched >= self._cfg()["limits"]["bundle_chunk_limit"] or attempts >= 64:
                break
            self._fetched_chunks.add(name)
            attempts += 1
            try:
                resp = self._http(
                    "GET", urljoin(f"{self._panel()}/", name), timeout=30)
            except Exception:
                continue
            if getattr(resp, "status_code", 200) >= 400:
                continue
            text = getattr(resp, "text", "") or ""
            low = norm(text)
            if text and any(w in low for w in (
                    "credit", "credito", "balance", "saldo",
                    "reseller")) and \
                    sum(len(t) for t in self._bundle_texts) \
                    < 24_000_000:
                self._bundle_texts.append(text)
                fetched += 1
                kept.append(name.rsplit("/", 1)[-1][:48])
        if fetched:
            self._diag(f"Chunks baixados pra achar a rota do "
                       f"modal: {fetched} (tentados {attempts})")
            for i in range(0, len(kept), 3):
                self._diag("Chunk lido: "
                           + ", ".join(kept[i:i + 3]))
        return fetched

    @staticmethod
    def _credit_bodies(cand: dict, rid: Any, amount: int,
                       action: str, target: int | None = None,
                       username: str | None = None
                       ) -> list[dict]:
        if cand.get("kind") == "edit":
            # Edição: campo de saldo é o valor FINAL, não o
            # delta. Corpo montado na candidata (PUT completo
            # ou campo de saldo da linha); username junto
            # desde o início (valida o formulário, v11).
            if cand.get("body"):
                return [dict(cand["body"])]
            if target is None:
                return []
            body = {"credits": target}
            if username:
                body = {"username": username, **body}
            return [body]
        amount_keys = cand.get("amount_keys") or ["credits"]
        id_in_path = "{id}" in cand["path"]
        id_keys = [cand["id_key"]] if cand.get("id_key") else \
            ["reseller_id", "id", "user_id"]
        type_values = {
            "remove": ["remove", "REMOVE", "remover", "debit",
                       "DEBIT", "subtract", "decrease",
                       "REMOVE_CREDITS", "remove_credits",
                       "out", "OUT"],
            "add": ["add", "ADD", "adicionar", "deposit",
                    "credit", "CREDIT", "recharge", "increase",
                    "ADD_CREDITS", "add_credits", "in", "IN"],
        }[action]
        bodies: list[dict] = []

        def push(body: dict) -> None:
            if body not in bodies and len(bodies) < 16:
                bodies.append(body)

        for amount_key in amount_keys[:2]:
            base = {amount_key: amount}
            if not id_in_path:
                base[id_keys[0]] = rid
            if cand.get("type_key") and cand.get("type_value"):
                # Valor que o bundle mostra manda, se for do
                # sentido certo (ou neutro no contexto).
                # Contábil: type=credit soma, type=debit tira —
                # valor do sentido oposto nunca vai (v36).
                value = str(cand["type_value"])
                opposite = {"credit", "deposit", "add"} \
                    if action == "remove" else \
                    {"debit", "withdraw", "remove"}
                if norm(value) not in opposite and (
                        norm(value) in type_values or
                        SigmaClient._credit_action_of(
                            "/" + value) in (None, action)):
                    push({**base, cand["type_key"]: value})
            if cand.get("neutral"):
                type_keys = [cand["type_key"]] if \
                    cand.get("type_key") else \
                    ["type", "action", "operation"]
                for type_key in type_keys:
                    for value in type_values:
                        push({**base, type_key: value})
            else:
                push(dict(base))
            if not id_in_path:
                for id_key in id_keys[1:]:
                    alt = dict(base)
                    alt.pop(id_keys[0], None)
                    alt[id_key] = rid
                    if cand.get("neutral"):
                        push({**alt, "type": type_values[0]})
                    else:
                        push(alt)
        # Último corpo conhecido: delta assinado (API de ajuste
        # sem tipo, ex.: {delta:-5}). Só depois dos tipos; saldo
        # conferido decide, valor errado para sem empilhar.
        signed = -amount if action == "remove" else amount
        delta_body = {"delta": signed}
        if not id_in_path:
            delta_body[id_keys[0]] = rid
        push(delta_body)
        return bodies

    def _adjust_credits(self, action: str, rid: Any,
                        amount: int, username: str | None = None,
                        current: int | None = None,
                        target: int | None = None):
        if amount <= 0:
            raise DeliveryError("saldo-revenda",
                                "Ajuste de créditos inválido")
        # v36: campos de saldo que a linha realmente traz
        # (sanitizado) — é o que decide o campo da edição.
        for r in getattr(self, "_last_resellers", []) or []:
            if username and norm(str(r.get("username")
                                     or "")) == norm(username):
                saldo_campos = {
                    k: r[k] for k in r
                    if any(w in norm(str(k)) for w in (
                        "credit", "balance", "wallet",
                        "saldo"))
                    and isinstance(r[k], (int, float, str))}
                self._diag(
                    "Campos de saldo na linha: "
                    + (", ".join(f"{k}={v}" for k, v in
                                 sorted(saldo_campos.items()))
                       or "nenhum"))
                break
        tried: set[tuple] = set()
        last = None
        for phase in range(2):
            # v41: fase 1 sem baixar bundle — rota provada
            # primeiro, PATCH de edição de reserva. Bundle só
            # entra na fase 2, se as conhecidas falharem.
            candidates = [c for c in self._credit_candidates(
                              action, target=target,
                              username=username,
                              discover=phase > 0)
                          if (c["method"], c["path"],
                              c.get("variant")) not in tried]
            # v36 log sem corte: linha longa trunca em 220 no
            # envio e comia candidatas/rejeitados (log v35).
            # Uma candidata/rejeitado por linha curta.
            labels = sum(len(self._CREDIT_LABEL.findall(t))
                         for t in self._bundle_texts)
            self._diag(
                f"Créditos fase {phase + 1}: "
                f"{len(candidates)} candidata(s), "
                f"rótulos do modal: {labels}")
            for cand in candidates:
                self._diag(
                    f"Candidata: {cand['method']} "
                    f"{cand['path']} [{cand['source']}]")
            if tuple(self._credit_rejected) != \
                    self._credit_rejected_logged:
                self._credit_rejected_logged = tuple(
                    self._credit_rejected)
                for path, reason in self._credit_rejected[:16]:
                    self._diag(f"Rejeitado: {path} ({reason})")
            if not candidates:
                if phase == 0:
                    # Fase 2 descobre o bundle e caça a rota.
                    self._fetch_credit_chunks()
                    continue
                break
            for cand in candidates:
                tried.add((cand["method"], cand["path"],
                           cand.get("variant")))
                path = cand["path"].replace("{id}", str(rid))
                methods = [cand["method"]]
                bodies = self._credit_bodies(
                    cand, rid, amount, action, target=target,
                    username=username)
                body_index = 0
                while methods and body_index < len(bodies):
                    method = methods[0]
                    body = bodies[body_index]
                    body_index += 1
                    try:
                        result = self.call(method, path, body)
                    except DeliveryError as exc:
                        last = exc
                        if exc.step in ("sessao-expirada",
                                        "api-rate", "cloudflare"):
                            raise
                        if exc.status == 404:
                            self._diag(
                                f"Rota de crédito {method} "
                                f"{cand['path']} -> 404 "
                                "(não existe) — próxima "
                                "conhecida")
                            methods = []
                            break
                        if exc.status == 405:
                            methods.pop(0)
                            for alt in ("PUT", "PATCH", "POST"):
                                if alt != method and \
                                        alt not in methods:
                                    methods.append(alt)
                            body_index -= 1  # mesmo corpo
                            continue
                        if is_panel_updating(exc):
                            # Painel em manutenção (500 real
                            # v33): para tudo, pausa de 10
                            # min no motor. Tentar outra rota
                            # agora só martela o painel.
                            raise DeliveryError(
                                "painel-atualizando",
                                "Painel sendo atualizado — "
                                "tentar de novo em 10 minutos",
                                status=500)
                        if exc.status == 500:
                            # 500 de rota: confere o saldo
                            # antes de qualquer outra tentativa
                            # — pode ter aplicado e quebrado na
                            # resposta. Alvo = pronto; igual =
                            # nada aplicado, próxima conhecida;
                            # outro valor = para sem empilhar.
                            if username and target is not None \
                                    and current is not None:
                                fresh = self.find_reseller(
                                    username)
                                saldo = row_credits(fresh or {})
                                if saldo == target:
                                    self._credit_route_persist(
                                        action, method,
                                        cand["path"])
                                    self._diag(
                                        "Créditos ajustados via "
                                        f"{method} {cand['path']} "
                                        "(500 na resposta) — "
                                        f"saldo conferido: {saldo}")
                                    return {"ok": True}
                                if saldo != current:
                                    if cand.get("kind") == "edit":
                                        self._credit_edit_bad = True
                                    raise DeliveryError(
                                        "saldo-revenda",
                                        f"Saldo mexeu pra {saldo} "
                                        f"(esperado {target}) via "
                                        f"{method} {cand['path']} "
                                        "— parei sem empilhar "
                                        "ajuste, NÃO entreguei")
                            self._diag(
                                f"Rota de crédito {method} "
                                f"{cand['path']} -> 500 sem "
                                "mexer no saldo — próxima "
                                "conhecida")
                            methods = []
                            break
                        if exc.status in (400, 422):
                            # Nada aplicado: adapta campo que
                            # o painel nomeou e tenta o próximo
                            # corpo conhecido da mesma rota.
                            if cand.get("kind") == "edit":
                                fields = fields_from_422(exc)
                                if "credits" in fields:
                                    # Edição recusou o alvo (ex.:
                                    # mínimo do formulário maior
                                    # que o pacote): subir pra 10
                                    # mexeria o saldo errado —
                                    # para esta candidata.
                                    self._diag(
                                        "Edição da revenda recusou "
                                        f"credits={target} — "
                                        "próxima conhecida")
                                    methods = []
                                    break
                                row = (self.find_reseller(username)
                                       if username else None) or {}
                                novo = dict(body)
                                for field in fields:
                                    field = str(field).split(".")[0]
                                    if field in novo or \
                                            "password" in field:
                                        continue  # senha nunca aqui
                                    if field == "role":
                                        novo[field] = \
                                            self._row_role_value(row)
                                    elif row.get(field) not in \
                                            (None, ""):
                                        novo[field] = row[field]
                                    elif field == "status":
                                        novo[field] = "ACTIVE"
                                    elif field == "name":
                                        novo[field] = username or ""
                                    elif field in (
                                            "whatsapp", "telegram",
                                            "note", "email"):
                                        novo[field] = ""
                                    elif field == \
                                            "membership_active":
                                        novo[field] = "NO"
                                if novo != body and \
                                        novo not in bodies:
                                    bodies.insert(body_index, novo)
                                    self._diag(
                                        "Painel pediu campo(s) "
                                        + ", ".join(sorted(fields))
                                        + " na edição da revenda — "
                                          "reenviando com valores "
                                          "existentes")
                                    continue
                                methods = []
                                break
                            for field in fields_from_422(exc):
                                field = str(field).split(".")[0]
                                if field in ("credits", "amount",
                                             "quantity", "qty",
                                             "value") and \
                                        field not in body:
                                    novo = {field: amount}
                                    novo.update(
                                        {k: v for k, v in
                                         body.items()
                                         if k not in (
                                             "credits", "amount",
                                             "quantity", "qty",
                                             "value")})
                                    if novo not in bodies:
                                        bodies.insert(
                                            body_index, novo)
                                if field in ("reseller_id", "id",
                                             "user_id") and \
                                        field not in body:
                                    novo = {**body, field: rid}
                                    if novo not in bodies:
                                        bodies.insert(
                                            body_index, novo)
                            continue
                        raise
                    # 2xx só vale com saldo conferido na lista.
                    if not username or target is None or \
                            current is None:
                        return result
                    fresh = self.find_reseller(username)
                    saldo = row_credits(fresh or {})
                    if saldo == target:
                        self._credit_route_persist(
                            action, method, cand["path"])
                        self._diag(
                            f"Créditos ajustados via {method} "
                            f"{cand['path']} ({cand['source']}) "
                            f"— saldo conferido: {saldo}")
                        return result
                    if saldo == current:
                        self._diag(
                            f"Rota {method} {cand['path']} "
                            "respondeu mas não mexeu no saldo "
                            f"({saldo}) — tentando próximo "
                            "corpo/rota conhecida")
                        continue
                    if cand.get("kind") == "edit":
                        self._credit_edit_bad = True
                    raise DeliveryError(
                        "saldo-revenda",
                        f"Saldo mexeu pra {saldo} (esperado "
                        f"{target}) via {method} "
                        f"{cand['path']} — parei sem empilhar "
                        "ajuste, NÃO entreguei")
            if phase == 0:
                # Conhecidas falharam: fase 2 com bundle/chunks.
                self._fetch_credit_chunks()
                continue
            break
        if last is not None and last.status not in (404, 405):
            raise last
        raise DeliveryError(
            "saldo-revenda",
            "Rota de créditos do painel não abriu em nenhuma "
            "candidata do bundle/mapa — NÃO chutei rota "
            "destrutiva, saldo intacto, NÃO entreguei")

    def remove_credits(self, rid: Any, credits: int,
                       username: str | None = None,
                       current: int | None = None,
                       target: int | None = None):
        return self._adjust_credits(
            "remove", rid, credits, username, current, target)

    def add_credits(self, rid: Any, credits: int,
                    username: str | None = None,
                    current: int | None = None,
                    target: int | None = None):
        return self._adjust_credits(
            "add", rid, credits, username, current, target)

    @staticmethod
    def _nested_rows(server: dict, key: str) -> list[dict]:
        """Aninhado em formato variado: lista, {data:[...]} ou
        mapa id->linha. Só linhas dict entram."""
        node = server.get(key)
        if isinstance(node, dict):
            for inner in ("data", "items", "results", key):
                if isinstance(node.get(inner), list):
                    node = node[inner]
                    break
            else:
                node = list(node.values())
        if isinstance(node, list):
            return [r for r in node if isinstance(r, dict)]
        return []

    def list_packages(self, server: dict | None = None,
                      require=None) -> list[dict]:
        """Pacotes: rota própria, aninhados no servidor, com
        server_id e rota /Trial do mapa — só leitura validada.

        v23 no aparelho: rotas recusaram e os pacotes vieram
        aninhados no servidor (65), mas nenhum casou com a regra
        de nome antiga. v24 loga nome/duração/tipo dos aninhados
        e UNE as fontes quando nenhuma traz o pacote forte
        (require): reserva fraca de uma fonte não se perde porque
        outra fonte abriu sem o pacote pedido."""
        last = None
        collected: list[dict] = []

        def merge(rows):
            seen = {str(row_id(r)) for r in collected
                    if row_id(r) is not None}
            for row in rows or []:
                if isinstance(row, dict) and (
                        row_id(row) is None
                        or str(row_id(row)) not in seen):
                    collected.append(row)
                    if row_id(row) is not None:
                        seen.add(str(row_id(row)))

        def strong(rows) -> bool:
            return require is None or any(require(r) for r in rows)

        try:
            rows = self._list_any("packages")
            if strong(rows):
                return rows
            merge(rows)
            self._diag("Rota de pacotes abriu mas sem o pacote "
                       "forte — tentando aninhados/server_id/trial")
            last = DeliveryError(
                "lista", "Pacote com duração casada não achei")
        except DeliveryError as exc:
            if exc.step in ("sessao-expirada", "api-rate",
                            "cloudflare"):
                raise
            last = exc
        if isinstance(server, dict):
            for key in ("packages", "plans", "bouquets", "combos",
                        "products", "pacotes", "planos", "trial",
                        "trials"):
                rows = self._nested_rows(server, key)
                if rows:
                    self._diag(f"Pacotes vieram aninhados no "
                               f"servidor ({key}: {len(rows)})")
                    for line in packages_diag_lines(
                            rows, "Pacotes aninhados"):
                        self._diag(line)
                    if strong(rows):
                        return rows
                    merge(rows)
                    break
            sid = row_id(server)
            if sid is not None and (not collected
                                    or not strong(collected)):
                for alias in ("packages", "plans", "bouquets"):
                    try:
                        rows = self._list(
                            f"/{alias}?server_id={sid}", "packages")
                    except DeliveryError as exc:
                        if exc.step in ("sessao-expirada",
                                        "api-rate", "cloudflare"):
                            raise
                        last = exc
                        continue
                    if rows:
                        self._diag(
                            f"Rota reserva de packages entregou a "
                            f"leitura: {self.base}/{alias}"
                            f"?server_id={sid}")
                        if strong(rows):
                            return rows
                        merge(rows)
                        break
        if not collected or not strong(collected):
            # Última reserva de leitura: /Trial do mapa real v23.
            try:
                rows = self._list_any("trial")
                if rows:
                    self._diag("Rota reserva de trial entregou a "
                               f"leitura ({len(rows)} pacote(s))")
                    merge(rows)
            except DeliveryError as exc:
                if exc.step in ("sessao-expirada", "api-rate",
                                "cloudflare"):
                    raise
                last = last or exc
        if collected:
            return collected
        raise last or DeliveryError(
            "lista", "Pacote com duração casada não achei")

    def list_servers(self) -> list[dict]:
        return self._list_any("servers")

    def list_customers(self) -> list[dict]:
        return self._list_any("customers", allow_empty=True)

    # Campo que o painel exige -> onde o valor já está no corpo.
    _CUSTOMER_FIELD_ALIASES = {
        "server": "server_id", "server_id": "server",
        "package": "package_id", "package_id": "package",
        "plan_id": "package_id", "plan": "package_id",
        "bouquet_id": "package_id", "combo_id": "package_id",
        "max_connections": "connections",
        "screens": "connections", "telas": "connections",
        "phone": "whatsapp", "whatsapp_number": "whatsapp",
        "customer_name": "name", "username": "name",
        "trial": "trial_hours", "trial_duration": "trial_hours",
        "duration_hours": "trial_hours", "hours": "trial_hours",
    }

    def _create_customer_at(self, path: str, body: dict) -> dict:
        """POST de criação adaptando ao 422 do painel.

        422 = nada foi criado: seguro completar/renomear o campo
        que o painel exigiu (valor já conhecido) e reenviar, igual
        ao reset de revenda provado na v11/v12. Campo exigido sem
        valor conhecido para e loga o nome — nunca chuta.
        """
        payload = dict(body)
        converted: set = set()
        for _round in range(5):
            try:
                return self.call("POST", path, payload)
            except DeliveryError as exc:
                if exc.status != 422 or not fields_from_422(exc):
                    raise
                changed = False
                for field in fields_from_422(exc):
                    field = str(field).split(".")[0]
                    source = self._CUSTOMER_FIELD_ALIASES.get(field)
                    if field not in payload and source in payload:
                        payload[field] = payload[source]
                        changed = True
                    elif field in payload and field not in converted:
                        # Tipo errado (ex.: connections "3" x 3):
                        # alterna uma vez só, sem loop.
                        value = payload[field]
                        if isinstance(value, bool):
                            continue
                        if isinstance(value, int):
                            payload[field] = str(value)
                        elif isinstance(value, str) and \
                                value.isdigit():
                            payload[field] = int(value)
                        else:
                            continue
                        converted.add(field)
                        changed = True
                self._diag(
                    "Painel pediu campo(s) "
                    + ", ".join(sorted(fields_from_422(exc)))
                    + f" na criação do cliente ({self.base}{path})"
                    + (" — reenviando adaptado" if changed
                       else " — sem valor conhecido, parei"))
                if not changed:
                    raise
        raise DeliveryError(
            "criar-cliente",
            "Criação do cliente não fechou após adaptar campos")

    def _details_candidates(self, cid) -> list[str]:
        """Rotas de detalhes: v41 — /customers/{id} primeiro,
        provada no aparelho (log 2026-12-22: respondeu com a
        linha completa; details/detail/playlist/message só
        gastavam ~3,2s sondando 404/formato). As antigas
        continuam de reserva se a provada falhar/vier vazia.
        Só leitura, teto de 10."""
        self._cache_load()
        cfg = self._cfg()
        out: list[str] = [
            route.replace("{id}", str(cid))
            for route in cfg["details_routes"]]
        if self._details_route and \
                self._details_route != "/customers/{id}":
            out.append(self._details_route.replace(
                "{id}", str(cid)))
        try:
            discovered = self.discover_routes()
        except Exception:
            discovered = []
        for route in discovered:
            if "{id}" not in route:
                continue
            low = route.lower()
            if "customer" not in low and "cliente" not in low:
                continue
            path = route.replace("{id}", str(cid))
            if self.base and path.startswith(self.base + "/"):
                path = path[len(self.base):]
            elif path.startswith("/api/") and self.base == "/api":
                path = path[4:]
            if path not in out:
                out.append(path)
        # v43: ordem remota validada manda; descobertas entram
        # depois como reservas, sem apagar rota antiga.
        for path in (f"/customers/{cid}/details",
                     f"/customers/{cid}/detail",
                     f"/customers/{cid}/playlist",
                     f"/customers/{cid}/message",
                     f"/customers/{cid}",
                     f"/customer/{cid}"):
            if path not in out:
                out.append(path)
        return out[:self._cfg()["limits"]["details_max_routes"]]

    def customer_details(self, row: dict) -> dict:
        """Detalhes do cliente: caça o bloco verbatim do painel
        (caixa certinha, com senha/código de cada aplicativo
        parceiro — ordem do Willian 2026-12-14 18:48).

        Leitura só. Para na primeira rota que trouxer o bloco
        verbatim ou aplicativos estruturados com código; senão
        fica com a linha mais completa que abrir. O log registra
        rota + chaves devolvidas (nunca valores/senhas), pra
        próxima prova no aparelho dizer exatamente onde o bloco
        mora se ele não vier."""
        cid = row_id(row)
        if cid is None:
            return row
        if verbatim_block(row) or partner_apps_from(row):
            return row
        best = row
        candidates = self._details_candidates(cid)
        tried: set = set()
        index = 0
        while index < len(candidates):
            path = candidates[index]
            index += 1
            if path in tried:
                continue
            tried.add(path)
            try:
                data = self.call("GET", path)
            except DeliveryError as exc:
                if exc.step in ("sessao-expirada", "api-rate",
                                "cloudflare"):
                    raise
                self._diag(f"Detalhes {self.base}{path}: "
                           f"{exc.step} — próxima rota")
                if self._details_route and len(candidates) == 1:
                    self._details_route = ""
                    data_cache = self._cache_read()
                    data_cache.pop("details_route", None)
                    self._cache_write(data_cache)
                    candidates.extend(
                        p for p in self._details_candidates(cid)
                        if p not in tried)
                continue
            node = data.get("data") if isinstance(data, dict) \
                else None
            if not isinstance(node, dict):
                node = data if isinstance(data, dict) else {}
            if not node:
                continue
            merged = dict(best)
            merged.update(node)
            if not merged.get("username"):
                merged["username"] = row.get("username")
            keys = ",".join(sorted(str(k) for k in node)[:24])
            block = verbatim_block(merged)
            apps = partner_apps_from(merged)
            self._diag(
                f"Detalhes {self.base}{path}: chaves=[{keys}] "
                f"bloco_verbatim={'sim ' + str(len(block)) if block else 'nao'} "
                f"apps_com_codigo={len(apps)}")
            if len(merged) >= len(best):
                best = merged
            if block or apps:
                template = path.replace(str(cid), "{id}", 1)
                if template != self._details_route:
                    self._details_route = template
                    self._cache_save()
                return merged
            if self._cfg()["flags"].get(
                    "details_fast_path", True) and \
                    path == f"/customers/{cid}" and \
                    len(node) >= 8 and merged.get("username"):
                # v41: linha completa da rota provada basta —
                # entrega montada já provada no aparelho; sondar
                # details/playlist/message só gastava ~3,2s.
                # Linha fina (<8 chaves) continua nas reservas.
                if self._details_route != "/customers/{id}":
                    self._details_route = "/customers/{id}"
                    self._cache_save()
                self._diag(
                    "Detalhes pela rota provada "
                    f"{self.base}{path} — sem sondar reservas")
                return merged
        return best

    def set_customer_connections(self, row: dict,
                                 target: int) -> dict:
        """Alterar Conexões (lista paga = 3; trial fica 1 por
        ordem do Willian). PATCH/PUT adaptando ao 422 com os
        valores existentes, igual ao reset de revenda provado."""
        cid = row_id(row)
        if cid is None:
            raise DeliveryError(
                "conexoes", "Cliente sem id — NÃO entreguei")
        payload = {"connections": target,
                   "max_connections": target}
        last = None
        for method in ("PATCH", "PUT"):
            body = dict(payload)
            for _round in range(8):
                try:
                    data = self.call(method, f"/customers/{cid}",
                                     body)
                    node = data.get("data") \
                        if isinstance(data, dict) else None
                    return node if isinstance(node, dict) else row
                except DeliveryError as exc:
                    last = exc
                    if exc.step in ("sessao-expirada", "api-rate",
                                    "cloudflare"):
                        raise
                    if exc.status in (404, 405):
                        break
                    if exc.status != 422 or not fields_from_422(exc):
                        break
                    added = False
                    for field in fields_from_422(exc):
                        field = str(field).split(".")[0]
                        if field in body:
                            continue
                        value = row.get(field)
                        if value in (None, "", [], {}):
                            value = {
                                "name": row.get("name") or "",
                                "email": row.get("email") or "",
                                "whatsapp": row.get("whatsapp")
                                or "",
                                "status": "ACTIVE",
                            }.get(field)
                        if value is None:
                            continue
                        body[field] = value
                        added = True
                    if not added:
                        break
                    self._diag(
                        "Painel pediu campo(s) "
                        + ", ".join(sorted(fields_from_422(exc)))
                        + f" no {method} de conexões — reenviando "
                          "com os valores existentes")
            if last is not None and last.status == 422:
                break
        raise last or DeliveryError(
            "conexoes", "Alterar conexões não fechou")

    def create_customer(self, body: dict) -> dict:
        # Escrita só na base provada (call prova antes). Se o nome
        # principal não existir (403/404/405 = nada foi criado),
        # tenta a rota de clientes do mapa do bundle (sinônimos).
        self._cache_load()
        cached = self._route_cache.get("customers")
        configured = self._sigma_route("customers", "/customers")
        first = cached if cached and "?" not in cached \
            else configured
        try:
            return self._create_customer_at(first, body)
        except DeliveryError as exc:
            if exc.status not in (403, 404, 405):
                raise
            if first != configured:
                self._cache_invalidate_route("customers")
                return self._create_customer_at(configured, body)
            synonyms = set(self._ALIASES["customers"])
            for route in self.discover_routes():
                clean = route.replace("{id}", "").rstrip("/")
                if clean.rsplit("/", 1)[-1].lower() not in synonyms \
                        or "reseller-api" in clean:
                    continue
                path = clean
                if self.base and path.startswith(self.base + "/"):
                    path = path[len(self.base):]
                if path == configured:
                    continue
                self._diag(f"Rota reserva de clientes: "
                           f"{self.base}{path} (principal recusou)")
                result = self._create_customer_at(path, body)
                self._diag(f"Cliente criado pela rota reserva "
                           f"{self.base}{path}")
                return result
            raise
