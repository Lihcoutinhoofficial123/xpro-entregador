"""Parte 3 — detecção de sessão do painel + máquina de estados.

Erros reais que esta parte mata, um por um:
- v5: logado no Dashboard e o painel nunca fechava (detecção exigia
  cookie "session" E rota de identidade chutada).
- v7: Dashboard + token, mas acusou "outra conta" e o fechar manual
  repetiu "sessão salva" em loop. Causa provável: e-mail lido de rota
  não confiável (dashboard pode trazer o e-mail do Master/contato).
  Regra nova: só rota de identidade (/api/user, /api/me) com e-mail
  explícito do usuário pode acusar conta errada; sinal forte do
  painel (URL/texto/token) em 2 polls aceita a sessão.
- Fechar é idempotente: segundo fechar não loga nem salva de novo.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum

from .rules import norm

_LOGGED_PATHS = ("dashboard", "clientes", "revendas", "home",
                 "painel", "teste-rapido", "acoes")
_LOGIN_PATHS = ("login", "entrar", "auth", "register", "cadastro",
                "forgot", "recuperar", "sign-in")


def url_logged_in(url: str) -> bool:
    path = re.sub(r"^https?://[^/]+", "", url or "").lower()
    # SPA usa hash: /#/dashboard conta; raiz pura é ambígua.
    path = path.split("?")[0].replace("#", "/").strip("/")
    if not path:
        return False
    if any(p in path for p in _LOGIN_PATHS):
        return False
    return any(p in path for p in _LOGGED_PATHS)


def text_logged_in(text: str) -> bool:
    t = norm(text or "")
    if "verificacao humana" in t or "faca login" in t:
        return False
    markers = sum(m in t for m in (
        "dashboard", "clientes", "revendas", "teste rapido",
        "contato do seu master"))
    return markers >= 2


def cookies_logged_in(cookies: dict) -> bool:
    for name in (cookies or {}):
        n = name.lower()
        if "xsrf" in n or "csrf" in n:
            continue  # csrf existe antes do login também
        if any(k in n for k in ("session", "token", "auth",
                                "remember", "login")):
            return True
    return False


def _token_in(data) -> str:
    if isinstance(data, dict):
        for key in ("access_token", "token", "api_token", "jwt"):
            if isinstance(data.get(key), str) and len(data[key]) > 20:
                return data[key]
        for value in data.values():
            found = _token_in(value)
            if found:
                return found
    return ""


def _tokens_in(data, out):
    if isinstance(data, dict):
        for key in ("access_token", "auth_token", "token",
                    "api_token", "jwt"):
            v = data.get(key)
            if isinstance(v, str) and len(v) >= 20 and v not in out:
                out.append(v)
        for value in data.values():
            _tokens_in(value, out)
    elif isinstance(data, list):
        for value in data:
            _tokens_in(value, out)


def token_candidates(storage: dict) -> list[str]:
    """TODOS os tokens que a SPA guarda, em ordem de confiança.

    v21: capturar só o primeiro era chute — após sair/entrar o
    storage pode ter chave velha, JSON de auth e token novo ao
    mesmo tempo, e o primeiro da lista pode ser o recusado (403
    em todas as rotas mesmo relogando, 2026-12-14). Quem decide
    qual vale é a leitura de prova (/resellers), não a ordem.
    """
    scored = []
    for key, value in (storage or {}).items():
        k = str(key).lower()
        if not any(m in k for m in ("token", "auth", "jwt", "access")):
            continue
        if any(m in k for m in ("turnstile", "captcha", "csrf",
                                "xsrf", "refresh")):
            continue
        v = str(value or "").strip().strip('"')
        if v.lower().startswith("bearer "):
            v = v[7:].strip()
        found: list[str] = []
        if v.startswith(("{", "[")):
            try:
                _tokens_in(json.loads(v), found)
            except ValueError:
                found = []
        elif len(v) >= 20 and " " not in v and "<" not in v:
            found = [v]
        # Chave explícita de token vale mais que JSON genérico.
        rank = 0 if any(m in k for m in ("access_token", "auth_token",
                                         "token", "jwt")) else 1
        for tok in found:
            if tok not in [t for _, t in scored]:
                scored.append((rank, tok))
    scored.sort(key=lambda item: item[0])
    return [tok for _, tok in scored][:6]


def token_from_storage(storage: dict) -> str:
    """Token principal que a SPA guarda (compatibilidade)."""
    candidates = token_candidates(storage)
    return candidates[0] if candidates else ""


def parse_cookie_header(raw: str) -> dict:
    """'a=1; b=2' -> dict (CookieManager e document.cookie)."""
    cookies = {}
    for part in (raw or "").split(";"):
        if "=" in part:
            name, value = part.strip().split("=", 1)
            if name:
                cookies[name] = value
    return cookies


@dataclass
class Identity:
    """Resultado de perguntar 'quem está logado?' ao servidor."""
    ok: bool = False            # alguma rota respondeu 200
    email: str | None = None    # e-mail encontrado, se houver
    trusted: bool = False       # veio de rota de identidade de verdade

    def wrong_account(self, login_email: str) -> bool:
        return bool(self.ok and self.trusted and self.email
                    and self.email != (login_email or "").strip().lower())


class PanelState(Enum):
    CLOSED = "closed"
    OPEN = "open"          # painel aberto, aguardando login
    ACCEPTED = "accepted"  # sessão aceita e salva (terminal)
    WRONG = "wrong"        # conta errada de verdade (avisa 1x)


def _relevant_cookies(cookies: dict) -> dict:
    """Cookies de sessão (csrf muda sozinho, não conta como login)."""
    return {k: v for k, v in (cookies or {}).items()
            if "xsrf" not in k.lower() and "csrf" not in k.lower()}


@dataclass
class PanelSession:
    """Máquina de estados do painel dentro do app.

    Transições idempotentes: evento repetido não repete efeito
    (nem log, nem salvar sessão, nem reabrir).

    Relogin (v20): abrir o painel com sessão já salva NUNCA fecha
    sozinho. Causa do relato 2026-12-14 14:16 ("já abri, tá logado,
    aí ele fecha sozinho"): a WebView guardava token/cookies e a
    tela de Dashboard da sessão VELHA — recusada pelo servidor
    (403 em todas as rotas) — e 2 polls de sinal forte aceitavam e
    fechavam em ~4s, sem relogar de verdade. No relogin o painel
    fica aberto até o Willian fechar; login novo é o que difere da
    sessão velha (token/cookies trocados).
    """
    login_email: str = ""
    state: PanelState = PanelState.CLOSED
    strong_polls: int = 0
    last: dict = field(default_factory=dict)
    relogin: bool = False
    old_token: str = ""
    old_cookies: dict = field(default_factory=dict)
    _wrong_warned: bool = False

    def open(self, relogin: bool = False, old_token: str = "",
             old_cookies: dict | None = None) -> bool:
        if self.state is PanelState.OPEN:
            return False
        self.state = PanelState.OPEN
        self.strong_polls = 0
        self._wrong_warned = False
        self.last = {}
        self.relogin = relogin
        self.old_token = old_token or ""
        self.old_cookies = _relevant_cookies(old_cookies or {})
        return True

    def session_changed(self, cookies: dict, token: str) -> bool:
        """Login novo de verdade: token/cookies diferentes dos velhos."""
        if token and token != self.old_token:
            return True
        new = _relevant_cookies(cookies or {})
        return bool(new) and new != self.old_cookies

    @property
    def new_login(self) -> bool:
        if self.session_changed(self.last.get("cookies") or {},
                                self.last.get("token") or ""):
            return True
        return any(t and t != self.old_token
                   for t in self.last.get("tokens") or [])

    def poll(self, url: str, text: str, cookies: dict, token: str,
             identity: Identity, tokens: list | None = None,
             user_agent: str = "") -> str:
        """Devolve ação: 'wait' | 'accept' | 'wrong' (wrong só 1x)."""
        if self.state not in (PanelState.OPEN, PanelState.WRONG):
            return "wait"
        self.last = {"url": url, "text": text,
                     "cookies": cookies or {}, "token": token or "",
                     "tokens": list(tokens or []),
                     "user_agent": user_agent or ""}
        strong = url_logged_in(url) or text_logged_in(text) or bool(token)
        self.strong_polls = self.strong_polls + 1 if strong else 0
        if identity.wrong_account(self.login_email):
            if self._wrong_warned:
                return "wait"
            self._wrong_warned = True
            if not self.relogin:
                self.state = PanelState.WRONG
            # No relogin continua OPEN: ele troca de conta e o
            # próximo poll já captura a sessão certa (last atualizado).
            return "wrong"
        if self.relogin:
            # Sinal forte aqui pode ser só o resto da sessão velha
            # na WebView. Quem fecha é o Willian, no botão/voltar.
            return "wait"
        if identity.ok or self.strong_polls >= 2:
            self.state = PanelState.ACCEPTED
            return "accept"
        return "wait"

    def manual_close(self) -> str:
        """Botão 'já loguei'/voltar: fecha capturando o que houver.

        'saved' | 'empty' | 'noop' (já fechado — não repete nada).
        """
        if self.state in (PanelState.CLOSED, PanelState.ACCEPTED):
            return "noop"
        had = bool(cookies_logged_in(self.last.get("cookies") or {})
                   or self.last.get("token")
                   or url_logged_in(self.last.get("url") or "")
                   or text_logged_in(self.last.get("text") or ""))
        if self.relogin and had and not self.new_login:
            # Fechou sem relogar: o que há é a sessão velha recusada.
            # Não salva por cima nem conta como login novo — mas
            # fecha a tela (quem manda é ele).
            self.state = PanelState.CLOSED
            return "unchanged"
        if self.relogin and had and not (
                self.last.get("token")
                or url_logged_in(self.last.get("url") or "")
                or text_logged_in(self.last.get("text") or "")):
            # Cookie novo sozinho pode ser sessão anônima de quem
            # saiu e não entrou de novo: não substitui a salva.
            had = False
        self.state = PanelState.ACCEPTED if had else PanelState.CLOSED
        return "saved" if had else "empty"

    def force_close(self) -> None:
        self.state = PanelState.CLOSED
        self.strong_polls = 0
        self.relogin = False
