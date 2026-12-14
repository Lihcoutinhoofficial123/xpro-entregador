"""Transporte das chamadas ao painel Sigma (v22).

Log real do aparelho (2026-12-14, v21): login novo salvo e TODAS
as variantes (bearer+cookie/cookie/cookie+xsrf/bearer) voltaram
403 com corpo "Just a moment..." — é o desafio da Cloudflare
barrando o HTTP cru do Python (requests/OpenSSL), mesmo no IP
residencial e com a sessão boa. De manhã (v12) passava; a
proteção apertou depois das tentativas repetidas.

Correção do jeito correto, sem burlar nada: a chamada sai de
DENTRO da WebView logada — fetch na página do painel, mesmo
contexto de navegador que já passou na verificação ao logar.
O cookie de liberação (cf_clearance) capturado no login também
é preservado e semeado na WebView do serviço (processo
separado, perfil próprio) e reusado no HTTP cru de reserva.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Callable

import requests

from .session import parse_cookie_header

# Cabeçalhos que o fetch do navegador não deixa setar (ele manda
# os dele, do contexto real da página). Tentar setar só gera
# ruído; Cookie/UA/Origin/Referer da WebView são os verdadeiros.
_FORBIDDEN = {"cookie", "origin", "referer", "user-agent", "host",
              "content-length", "connection"}


def clean_headers(headers: dict | None) -> dict:
    return {k: v for k, v in (headers or {}).items()
            if k.lower() not in _FORBIDDEN and v != ""}


def is_cloudflare_challenge(status: int, text: str,
                            headers: dict | None = None) -> bool:
    """403/503 de desafio da Cloudflare (não é sessão recusada).

    Distinguir importa: desafio NÃO se resolve tentando outra
    variante/base — repetir só aperta a proteção (foi o que
    aconteceu entre a v12 e a v21). Para na hora e avisa.
    """
    if status not in (403, 503):
        return False
    body = (text or "")[:4000].lower()
    if "just a moment" in body or "cf-chl" in body \
            or "challenge-platform" in body \
            or "checking your browser" in body \
            or "attention required" in body and "cloudflare" in body:
        return True
    server = str((headers or {}).get("Server")
                 or (headers or {}).get("server") or "").lower()
    return "cloudflare" in server and "<html" in body \
        and "unauthenticated" not in body


@dataclass
class PanelResponse:
    status_code: int
    text: str = ""
    headers: dict = field(default_factory=dict)
    url: str = ""
    # document.cookie depois da chamada (XSRF fresco etc.).
    # Cookie HttpOnly (sessão/cf_clearance) não aparece aqui —
    # quem guarda é o CookieManager da WebView.
    cookie: str = ""

    def json(self):
        return json.loads(self.text)


class TransportUnavailable(requests.RequestException):
    """Ponte WebView indisponível (fora do Android, classe não
    achada...). Quem chama pode cair pro HTTP cru de reserva."""


def _java_fetch(context, request_json: str) -> str:
    """Chama PanelFetch.fetch no Java.

    No processo do serviço, autoclass da classe própria já deu
    ClassNotFoundException (v19, notificação) — por isso a
    reserva via classloader do contexto + reflexão.
    """
    from jnius import autoclass
    try:
        bridge = autoclass("com.xpro.xproentregador.PanelFetch")
        return str(bridge.fetch(context, request_json))
    except Exception:
        loader = context.getClassLoader()
        cls = loader.loadClass("com.xpro.xproentregador.PanelFetch")
        class_cls = autoclass("java.lang.Class")
        method = cls.getMethod(
            "fetch",
            class_cls.forName("android.content.Context"),
            class_cls.forName("java.lang.String"))
        return str(method.invoke(None, [context, request_json]))


class WebViewTransport:
    """Callable (method,url,body,headers,cookies) -> PanelResponse.

    A WebView vive no Java (PanelFetch), uma por processo, com
    perfil próprio no serviço. Cada chamada semeia os cookies
    capturados no login (sessão + cf_clearance) antes do fetch.
    """

    name = "webview"

    def __init__(self, panel: str,
                 context_getter: Callable[[], object],
                 bridge_caller: Callable | None = None,
                 on_diag: Callable[[str], None] | None = None):
        self.panel = panel.rstrip("/")
        self.context_getter = context_getter
        self.bridge_caller = bridge_caller or _java_fetch
        self.on_diag = on_diag
        self._diag_done = False

    def __call__(self, method: str, url: str, body=None,
                 headers: dict | None = None,
                 cookies: dict | None = None,
                 timeout: float = 30) -> PanelResponse:
        try:
            context = self.context_getter()
        except Exception as exc:
            raise TransportUnavailable(f"sem contexto Android: {exc}")
        if context is None:
            raise TransportUnavailable("sem contexto Android")
        request = {
            "panel": self.panel,
            "method": method.upper(),
            "url": url,
            "body": "" if body is None else json.dumps(body),
            "headers": clean_headers(headers),
            "cookies": cookies or {},
            "timeout_ms": int(timeout * 1000),
        }
        try:
            raw = self.bridge_caller(context, json.dumps(request))
            data = json.loads(raw)
        except TransportUnavailable:
            raise
        except Exception as exc:
            raise TransportUnavailable(
                f"ponte WebView falhou: {exc}") from exc
        if not isinstance(data, dict):
            raise TransportUnavailable("ponte WebView sem resposta")
        if data.get("error"):
            raise TransportUnavailable(
                f"ponte WebView: {data['error']}")
        if not self._diag_done:
            self._diag_done = True
            if self.on_diag:
                self.on_diag(
                    "Chamadas do painel pela WebView logada "
                    "(fetch na página, mesmo contexto do login)")
        return PanelResponse(
            status_code=int(data.get("status") or 0),
            text=str(data.get("text") or ""),
            headers=data.get("headers") or {},
            url=str(data.get("url") or url),
            cookie=str(data.get("cookie") or ""))


def merge_response_cookies(current: dict, cookie_header: str) -> dict:
    """Cookie novo da resposta entra sem apagar HttpOnly salvo."""
    merged = dict(current or {})
    merged.update(parse_cookie_header(cookie_header or ""))
    return merged
