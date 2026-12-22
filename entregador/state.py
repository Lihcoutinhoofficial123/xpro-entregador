"""Parte 2 — estado persistente em SQLite no aparelho.

Usuário/senha por pedido, sessão do painel e log sobrevivem a
atualização do app e a fechar/abrir. Foi a perda desse vínculo
(localStorage da WebView) que fez o robô antigo tentar recriar
revenda que já existia. Thread-safe: UI, fila e log usam junto.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path


class State:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.db = sqlite3.connect(str(path), check_same_thread=False,
                                  timeout=10)
        self._lock = threading.RLock()
        # Tela e serviço (processos separados) usam o mesmo banco:
        # WAL + espera por trava evita "database is locked" matando
        # o serviço em loop (falha contínua no Android 16).
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA busy_timeout=10000")
            self.db.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            pass
        with self._lock:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, "
                "at INTEGER, msg TEXT)")
            self.db.commit()

    def get(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self.db.execute(
                "SELECT v FROM kv WHERE k=?", (key,)).fetchone()
            return row[0] if row else default

    def set(self, key: str, value: str) -> None:
        with self._lock:
            self.db.execute(
                "INSERT INTO kv(k,v) VALUES(?,?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))
            self.db.commit()

    def get_json(self, key: str, default=None):
        raw = self.get(key)
        if not raw:
            return default
        try:
            return json.loads(raw)
        except ValueError:
            return default

    def set_json(self, key: str, value) -> None:
        self.set(key, json.dumps(value, ensure_ascii=False))

    # --- sessão do painel, sempre amarrada ao e-mail do login ---
    def save_session(self, email: str, cookies: dict, token: str,
                     tokens: list | None = None,
                     user_agent: str = "") -> None:
        self.set("sigma_email", (email or "").strip().lower())
        # Captura vazia NÃO apaga cookie salvo (v21: o log mostrava
        # cookies=- com login novo — CookieManager lido sem flush/
        # só na raiz; apagar o que havia deixava só o token e o
        # painel recusava tudo com 403). Cookie novo substitui.
        if cookies:
            cookies = dict(cookies)
            # cf_clearance é o cookie de liberação da Cloudflare
            # capturado na WebView logada (v22): se a captura nova
            # não o trouxer (path/domínio), o salvo continua —
            # apagar ele devolve o 403 "Just a moment...".
            old = self.get_json("sigma_cookies", {}) or {}
            if old.get("cf_clearance") \
                    and not cookies.get("cf_clearance"):
                cookies["cf_clearance"] = old["cf_clearance"]
            self.set_json("sigma_cookies", cookies)
        elif not self.get_json("sigma_cookies", {}):
            self.set_json("sigma_cookies", {})
        if token:
            self.set("sigma_token", token)
        if tokens:
            self.set_json("sigma_tokens", list(tokens)[:6])
        if user_agent:
            self.set("sigma_ua", user_agent)
        # Carimbo: o serviço (outro processo, engine já montado com a
        # sessão velha) percebe a troca e remonta o cliente Sigma —
        # sem isso ele seguiria tentando com o token recusado (403).
        self.set("sigma_session_at", str(int(time.time() * 1000)))

    def reset_attempts(self) -> int:
        """Zera o contador/pausa de tentativas de TODOS os pedidos.

        Login novo muda o cenário: a pausa de 30 min era pela sessão
        recusada, não pelo pedido. Devolve quantos foram zerados.
        """
        with self._lock:
            cur = self.db.execute(
                "DELETE FROM kv WHERE k LIKE 'tentativas:%'")
            self.db.commit()
            return cur.rowcount

    def session_renewed(self) -> None:
        """Login novo fechado no painel: fila tenta de imediato.

        Zera tentativas/pausas, limpa o erro da notificação e acorda
        a vigia (queue_wake_at) em vez de esperar o ciclo de 30s.
        """
        self.reset_attempts()
        self.set("needs_human", "0")
        self.set_json("notif_estado", {})
        self.set("queue_wake_at", str(int(time.time() * 1000)))

    def load_session(self, email: str) -> tuple[dict, str]:
        """(cookies, token) só se forem da conta digitada; senão vazio."""
        full = self.load_session_full(email)
        return full["cookies"], full["token"]

    def load_session_full(self, email: str) -> dict:
        """Sessão completa capturada da SPA: cookies, token(s), UA."""
        if self.get("sigma_email") != (email or "").strip().lower():
            return {"cookies": {}, "token": "", "tokens": [],
                    "user_agent": ""}
        token = self.get("sigma_token")
        tokens = [t for t in (self.get_json("sigma_tokens", []) or [])
                  if isinstance(t, str) and t]
        if token and token not in tokens:
            tokens.insert(0, token)
        return {"cookies": self.get_json("sigma_cookies", {}) or {},
                "token": token, "tokens": tokens,
                "user_agent": self.get("sigma_ua")}

    def has_session(self, email: str) -> bool:
        cookies, token = self.load_session(email)
        return bool(cookies or token)

    def clear_session(self) -> None:
        self.set("sigma_cookies", "{}")
        self.set("sigma_token", "")
        self.set("sigma_tokens", "[]")
        self.set("sigma_ua", "")

    # --- log (teto 500 linhas, apagar é só o log) ---
    def log(self, msg: str) -> None:
        with self._lock:
            self.db.execute("INSERT INTO log(at,msg) VALUES(?,?)",
                            (int(time.time()), msg))
            self.db.execute(
                "DELETE FROM log WHERE id NOT IN "
                "(SELECT id FROM log ORDER BY id DESC LIMIT 500)")
            self.db.commit()

    def logs(self, limit: int = 100) -> list[str]:
        with self._lock:
            rows = self.db.execute(
                "SELECT msg FROM log ORDER BY id DESC LIMIT ?", (limit,))
            return [r[0] for r in rows][::-1]

    def clear_log(self) -> None:
        with self._lock:
            self.db.execute("DELETE FROM log")
            self.db.commit()
