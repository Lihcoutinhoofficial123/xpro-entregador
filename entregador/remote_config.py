"""Configuração remota segura do entregador (v44).

A lojinha publica só ajustes operacionais sem segredo. O app
valida cada campo, guarda a última config boa no SQLite e volta
ao padrão embutido se rede/JSON/valores falharem. Código novo
continua exigindo APK; role, ordem de rotas conhecidas, tempos
e flags passam a ser ajustáveis sem atualizar o aplicativo.
"""
from __future__ import annotations

import copy
import re
import time
from urllib.parse import urlparse
from typing import Any

CONFIG_KEY = "remote_config_v43"
CONFIG_AT_KEY = "remote_config_v43_at"
APPLIED_VERSION_KEY = "remote_config_applied_version"
APPLIED_RESET_KEY = "remote_config_applied_reset_pauses"

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "min_app_version": "44.0.0",
    "reset_pauses": "",
    "endpoints": {
        "lojinha_base": "https://xpro-lojinha.lihwilliannn.workers.dev",
        "lojinha_fallback_bases": [
            "https://loja.xprosoftware.com.br",
            "https://xpro-lojinha.lihwilliannn.workers.dev",
        ],
        "sigma_panel_url": "https://starcontrole.top",
        "sigma_fallback_panel_urls": ["https://starcontrole.top"],
        "sigma_base_paths": ["/api", "", "/api/panel", "/panel"],
    },
    "routes": {
        "lojinha": {
            "config": "/api/entregador/config",
            "pending": "/api/pending",
            "fulfill": "/api/fulfill/{id}",
            "order": "/api/order/{id}",
            "log": "/api/entregador/log",
        },
        "sigma": {
            "probe": "/resellers",
            "resellers": "/resellers",
            "customers": "/customers",
            "servers": "/servers",
            "packages": "/packages",
            "trial": "/trial",
        },
    },
    "role_candidates": ["reseller", "Reseller", "Revenda"],
    "master_role_candidates": ["master", "Master", "Revenda Master"],
    # PATCH de edição continua reserva gerada pelo Sigma depois
    # do bundle; só sobe se a config remota mandar explicitamente.
    "credit_remove_routes": [
        ["POST", "/resellers/{id}/remove-credits"],
    ],
    "credit_add_routes": [
        ["POST", "/resellers/{id}/add-credits"],
    ],
    "details_routes": [
        "/customers/{id}",
        "/customers/{id}/details",
        "/customers/{id}/detail",
        "/customers/{id}/playlist",
        "/customers/{id}/message",
        "/customer/{id}",
    ],
    "timings": {
        "poll_fast_seconds": 5,
        "gmail_fallback_seconds": 30,
        "gmail_debounce_seconds": 15,
        "backoff_seconds": [15, 30, 60, 120, 300],
        "attempt_waits_seconds": [60, 300],
        "long_pause_seconds": 1800,
        "panel_updating_pause_seconds": 600,
        "human_pause_seconds": 1800,
        "http_timeout_seconds": 30,
        "config_refresh_seconds": 300,
    },
    "limits": {
        "max_attempts": 3,
        "queue_batch_limit": 20,
        "details_max_routes": 10,
        "credit_max_candidates": 12,
        "bundle_chunk_limit": 32,
        "log_tail_lines": 500,
    },
    "flags": {
        "gmail_trigger": True,
        "details_fast_path": True,
        "credit_bundle_search": True,
        "role_bundle_search": True,
        "trial_enabled": True,
        "app_enabled": True,
        "mensal_enabled": True,
        "revenda_enabled": True,
        "auto_log": True,
        "email_buyer": True,
    },
    "texts": {
        "watching": "Vigiando a fila — entrega automática",
        "delivered": "Entregue {product} de {name}",
        "panel_login": "Painel pede login — abra o Entregador",
        "panel_updating": "Painel sendo atualizado — nova tentativa em 10 min",
        "paused": "Pedido {product} de {name} em pausa após erro",
        "disabled_product": "Produto {product} pausado na configuração remota",
    },
}

_ROLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,39}$")
_PATH_RE = re.compile(r"^/[A-Za-z0-9_/{}/.\-]+$")
_METHODS = {"POST", "PATCH", "PUT"}


def _int(value: Any, default: int, low: int, high: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if low <= number <= high else default


def _int_list(value: Any, default: list[int], low: int,
              high: int, max_items: int) -> list[int]:
    if not isinstance(value, list) or not value:
        return list(default)
    out: list[int] = []
    for item in value[:max_items]:
        number = _int(item, -1, low, high)
        if number < 0:
            return list(default)
        if out and number < out[-1]:
            return list(default)
        out.append(number)
    return out or list(default)


def _roles(value: Any, defaults: list[str] | None = None) -> list[str]:
    out: list[str] = []
    if isinstance(value, list):
        for item in value[:8]:
            if isinstance(item, str):
                role = item.strip()
                if _ROLE_RE.fullmatch(role) and role not in out:
                    out.append(role)
    # Reservas provadas nunca somem por config ruim/remota.
    for role in (defaults or DEFAULT_CONFIG["role_candidates"]):
        if role not in out:
            out.append(role)
    return out[:8]


def _routes(value: Any, defaults: list,
            required_word: str) -> list[list[str]]:
    out: list[list[str]] = []
    if isinstance(value, list):
        for item in value[:12]:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            method, path = str(item[0]).upper(), str(item[1]).strip()
            if method not in _METHODS:
                continue
            if not _PATH_RE.fullmatch(path) or ".." in path:
                continue
            if required_word not in path.lower():
                continue
            pair = [method, path]
            if pair not in out:
                out.append(pair)
    for pair in defaults:
        if pair not in out:
            out.append(list(pair))
    return out[:12]


def _details_routes(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, list):
        for item in value[:12]:
            if not isinstance(item, str):
                continue
            path = item.strip()
            if not _PATH_RE.fullmatch(path) or ".." in path:
                continue
            if "{id}" not in path or "customer" not in path.lower():
                continue
            if path not in out:
                out.append(path)
    for path in DEFAULT_CONFIG["details_routes"]:
        if path not in out:
            out.append(path)
    return out[:12]


_ALLOWED_LOJINHA_HOSTS = {
    "loja.xprosoftware.com.br",
    "xpro-lojinha.lihwilliannn.workers.dev",
}
_ALLOWED_SIGMA_SUFFIXES = (".starcontrole.top", ".xprosoftware.com.br")
_ALLOWED_SIGMA_HOSTS = {"starcontrole.top"}


def _https_url(value: Any, default: str, kind: str) -> str:
    if not isinstance(value, str):
        return default
    raw = value.strip().rstrip("/")
    try:
        parsed = urlparse(raw)
    except Exception:
        return default
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return default
    if parsed.port not in (None, 443) or parsed.query or parsed.fragment:
        return default
    if parsed.path not in ("", "/"):
        return default
    if kind == "lojinha" and host not in _ALLOWED_LOJINHA_HOSTS:
        return default
    if kind == "sigma" and host not in _ALLOWED_SIGMA_HOSTS \
            and not host.endswith(_ALLOWED_SIGMA_SUFFIXES):
        return default
    return f"https://{host}"


def _url_list(value: Any, defaults: list[str], kind: str) -> list[str]:
    out: list[str] = []
    if isinstance(value, list):
        for item in value[:6]:
            url = _https_url(item, "", kind)
            if url and url not in out:
                out.append(url)
    for url in defaults:
        if url not in out:
            out.append(url)
    return out[:6]


def _base_paths(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, list):
        for item in value[:8]:
            if not isinstance(item, str):
                continue
            path = item.strip().rstrip("/")
            if path == "":
                if "" not in out:
                    out.append("")
                continue
            if _PATH_RE.fullmatch(path) and ".." not in path \
                    and "{id}" not in path and path not in out:
                out.append(path)
    for path in DEFAULT_CONFIG["endpoints"]["sigma_base_paths"]:
        if path not in out:
            out.append(path)
    return out[:8]


def _route_map(value: Any, defaults: dict) -> dict[str, str]:
    out = dict(defaults)
    if isinstance(value, dict):
        for key, default in defaults.items():
            item = value.get(key)
            if isinstance(item, str):
                path = item.strip()
                if _PATH_RE.fullmatch(path) and ".." not in path:
                    out[key] = path
    return out


def _text(value: Any, default: str) -> str:
    if not isinstance(value, str):
        return default
    text = " ".join(value.strip().split())[:160]
    if not text or any(ord(c) < 32 for c in text):
        return default
    return text


def _version_text(value: Any, default: str) -> str:
    if isinstance(value, str) and re.fullmatch(
            r"\d+\.\d+\.\d+", value.strip()):
        return value.strip()
    return default


def validate_config(raw: Any) -> dict[str, Any]:
    """Mescla só campos conhecidos e seguros sobre o padrão."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg
    # Aceita envelope {"config": {...}} sem confiar em extras.
    if isinstance(raw.get("config"), dict):
        raw = raw["config"]
    cfg["version"] = _int(raw.get("version"), 1, 1, 9999)
    cfg["min_app_version"] = _version_text(
        raw.get("min_app_version"), cfg["min_app_version"])
    reset = raw.get("reset_pauses")
    if isinstance(reset, str) and re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", reset.strip()):
        cfg["reset_pauses"] = reset.strip()
    endpoints = raw.get("endpoints")
    if isinstance(endpoints, dict):
        base = DEFAULT_CONFIG["endpoints"]
        cfg["endpoints"] = {
            "lojinha_base": _https_url(
                endpoints.get("lojinha_base"),
                base["lojinha_base"], "lojinha"),
            "lojinha_fallback_bases": _url_list(
                endpoints.get("lojinha_fallback_bases"),
                base["lojinha_fallback_bases"], "lojinha"),
            "sigma_panel_url": _https_url(
                endpoints.get("sigma_panel_url"),
                base["sigma_panel_url"], "sigma"),
            "sigma_fallback_panel_urls": _url_list(
                endpoints.get("sigma_fallback_panel_urls"),
                base["sigma_fallback_panel_urls"], "sigma"),
            "sigma_base_paths": _base_paths(
                endpoints.get("sigma_base_paths")),
        }
    routes = raw.get("routes")
    if isinstance(routes, dict):
        cfg["routes"] = {
            "lojinha": _route_map(
                routes.get("lojinha"),
                DEFAULT_CONFIG["routes"]["lojinha"]),
            "sigma": _route_map(
                routes.get("sigma"),
                DEFAULT_CONFIG["routes"]["sigma"]),
        }
    cfg["role_candidates"] = _roles(raw.get("role_candidates"))
    cfg["master_role_candidates"] = _roles(
        raw.get("master_role_candidates"),
        DEFAULT_CONFIG["master_role_candidates"])
    cfg["credit_remove_routes"] = _routes(
        raw.get("credit_remove_routes"),
        DEFAULT_CONFIG["credit_remove_routes"], "reseller")
    cfg["credit_add_routes"] = _routes(
        raw.get("credit_add_routes"),
        DEFAULT_CONFIG["credit_add_routes"], "reseller")
    cfg["details_routes"] = _details_routes(
        raw.get("details_routes"))
    timings = raw.get("timings")
    if isinstance(timings, dict):
        base = DEFAULT_CONFIG["timings"]
        cfg["timings"] = {
            "poll_fast_seconds": _int(
                timings.get("poll_fast_seconds"),
                base["poll_fast_seconds"], 2, 60),
            "gmail_fallback_seconds": _int(
                timings.get("gmail_fallback_seconds"),
                base["gmail_fallback_seconds"], 5, 300),
            "gmail_debounce_seconds": _int(
                timings.get("gmail_debounce_seconds"),
                base["gmail_debounce_seconds"], 0, 120),
            "backoff_seconds": _int_list(
                timings.get("backoff_seconds"),
                base["backoff_seconds"], 5, 900, 8),
            "attempt_waits_seconds": _int_list(
                timings.get("attempt_waits_seconds"),
                base["attempt_waits_seconds"], 5, 3600, 4),
            "long_pause_seconds": _int(
                timings.get("long_pause_seconds"),
                base["long_pause_seconds"], 5, 86400),
            "panel_updating_pause_seconds": _int(
                timings.get("panel_updating_pause_seconds"),
                base["panel_updating_pause_seconds"], 60, 86400),
            "human_pause_seconds": _int(
                timings.get("human_pause_seconds"),
                base["human_pause_seconds"], 5, 86400),
            "http_timeout_seconds": _int(
                timings.get("http_timeout_seconds"),
                base["http_timeout_seconds"], 5, 120),
            "config_refresh_seconds": _int(
                timings.get("config_refresh_seconds"),
                base["config_refresh_seconds"], 15, 86400),
        }
    limits = raw.get("limits")
    if isinstance(limits, dict):
        base = DEFAULT_CONFIG["limits"]
        cfg["limits"] = {
            "max_attempts": _int(
                limits.get("max_attempts"),
                base["max_attempts"], 1, 10),
            "queue_batch_limit": _int(
                limits.get("queue_batch_limit"),
                base["queue_batch_limit"], 1, 100),
            "details_max_routes": _int(
                limits.get("details_max_routes"),
                base["details_max_routes"], 1, 20),
            "credit_max_candidates": _int(
                limits.get("credit_max_candidates"),
                base["credit_max_candidates"], 1, 24),
            "bundle_chunk_limit": _int(
                limits.get("bundle_chunk_limit"),
                base["bundle_chunk_limit"], 0, 64),
            "log_tail_lines": _int(
                limits.get("log_tail_lines"),
                base["log_tail_lines"], 20, 1000),
        }
    texts = raw.get("texts")
    if isinstance(texts, dict):
        cfg["texts"] = {
            key: _text(texts.get(key), default)
            for key, default in DEFAULT_CONFIG["texts"].items()
        }
    flags = raw.get("flags")
    if isinstance(flags, dict):
        for key in cfg["flags"]:
            if isinstance(flags.get(key), bool):
                cfg["flags"][key] = flags[key]
    return cfg


def apply_pause_reset(state, cfg: dict[str, Any]) -> int:
    """Zera pausas uma vez por versão/config ou nonce novo.

    Config remota maior ou ``reset_pauses`` diferente do último
    aplicado destrava pedidos presos por erro já corrigido, sem
    apagar marcadores de criação/entrega (anti-duplicação intacta).
    Retorna quantos pedidos tiveram pausa zerada.
    """
    try:
        version = int(cfg.get("version") or 1)
        applied_version = int(state.get(APPLIED_VERSION_KEY) or 0)
    except Exception:
        version, applied_version = 1, 0
    reset = str(cfg.get("reset_pauses") or "")
    applied_reset = ""
    try:
        applied_reset = state.get(APPLIED_RESET_KEY) or ""
    except Exception:
        pass
    should_reset = version > applied_version or (
        bool(reset) and reset != applied_reset)
    zeradas = 0
    if should_reset:
        try:
            zeradas = int(state.reset_attempts() or 0)
        except Exception:
            zeradas = 0
        if zeradas:
            try:
                state.set_json("notif_estado", {})
                state.set("queue_wake_at", str(int(time.time() * 1000)))
                state.log(
                    "Config remota nova/reset_pauses — pausa de "
                    f"{zeradas} pedido(s) zerada, tentando de novo já")
            except Exception:
                pass
    try:
        if version > applied_version:
            state.set(APPLIED_VERSION_KEY, str(version))
        if reset and reset != applied_reset:
            state.set(APPLIED_RESET_KEY, reset)
    except Exception:
        pass
    return zeradas


def cached_config(state) -> dict[str, Any]:
    try:
        return validate_config(state.get_json(CONFIG_KEY, None))
    except Exception:
        return validate_config(None)


def write_gmail_signal_files(state, cfg: dict[str, Any]) -> None:
    """Espelha debounce/flag validados pro listener Java.

    O Java só lê dois arquivos pequenos no filesDir; qualquer
    falha aqui mantém o padrão embutido de 15s/ligado.
    """
    try:
        from .gmail_trigger import signal_dirs
        base = getattr(state, "path", None)
        dirs = signal_dirs(base.parent if base else None)
        debounce_ms = str(
            cfg["timings"]["gmail_debounce_seconds"] * 1000)
        enabled = "1" if cfg["flags"]["gmail_trigger"] else "0"
        for directory in dirs:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "gmail_debounce_ms").write_text(
                    debounce_ms, encoding="utf-8")
                (directory / "gmail_trigger_enabled").write_text(
                    enabled, encoding="utf-8")
            except Exception:
                continue
    except Exception:
        pass


def refresh_config(state, lojinha, now: float | None = None,
                   force: bool = False) -> dict[str, Any]:
    """Busca config pública; falha mantém cache/padrão embutido."""
    now = time.time() if now is None else now
    current = cached_config(state)
    try:
        fetched_at = float(state.get(CONFIG_AT_KEY) or 0)
    except Exception:
        fetched_at = 0
    refresh = current["timings"]["config_refresh_seconds"]
    if not force and fetched_at and now - fetched_at < refresh:
        apply_pause_reset(state, current)
        apply_pause_reset(state, current)
        write_gmail_signal_files(state, current)
        return current
    try:
        raw = lojinha.remote_config()
        cfg = validate_config(raw)
        state.set_json(CONFIG_KEY, cfg)
        state.set(CONFIG_AT_KEY, str(now))
        apply_pause_reset(state, cfg)
        write_gmail_signal_files(state, cfg)
        return cfg
    except Exception:
        # Não grava carimbo em falha: próxima rodada tenta de novo,
        # mas a entrega segue com cache/padrão sem travar.
        apply_pause_reset(state, current)
        write_gmail_signal_files(state, current)
        return current
