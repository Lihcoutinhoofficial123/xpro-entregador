"""Parte 5a — lojinha: fila, fulfill conferido, envio de log."""
from __future__ import annotations

import requests

from .errors import DeliveryError
from .remote_config import validate_config
from .rules import LOJINHA


class Lojinha:
    def __init__(self, secret: str, http=None, config=None):
        self.secret = secret
        self.http = http or requests.Session()
        self.config = validate_config(config)
        self.base = self.config["endpoints"]["lojinha_base"] \
            if config else LOJINHA

    def apply_config(self, config) -> None:
        self.config = validate_config(config)
        self.base = self.config["endpoints"]["lojinha_base"]

    def _route(self, name: str, order_id: str = "") -> str:
        path = self.config["routes"]["lojinha"][name]
        return path.replace("{id}", str(order_id))

    def _timeout(self) -> int:
        return self.config["timings"]["http_timeout_seconds"]

    def _headers(self) -> dict:
        return {"X-Fulfill-Secret": self.secret}

    def remote_config(self) -> dict:
        """Config pública sem segredo; bases reserva allowlist."""
        bases = [self.base]
        for base in self.config["endpoints"][
                "lojinha_fallback_bases"]:
            if base not in bases:
                bases.append(base)
        last = None
        for base in bases:
            try:
                resp = self.http.get(
                    f"{base}{self._route('config')}",
                    timeout=min(15, self._timeout()))
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict):
                    self.base = base
                    return data
            except Exception as exc:  # tenta base reserva
                last = exc
        if last:
            raise last
        return {}

    def pending(self) -> list[dict]:
        resp = self.http.get(
            f"{self.base}{self._route('pending')}",
            headers=self._headers(), timeout=self._timeout())
        resp.raise_for_status()
        return resp.json().get("pending") or []

    def fulfill(self, order_id: str, body: dict) -> None:
        """Entrega e CONFERE FULFILLED — sucesso só com prova."""
        resp = self.http.post(
            f"{self.base}{self._route('fulfill', order_id)}",
            json=body, headers=self._headers(),
            timeout=self._timeout())
        resp.raise_for_status()
        try:
            check = self.http.get(
                f"{self.base}{self._route('order', order_id)}",
                timeout=self._timeout()).json()
        except ValueError:
            check = {}
        if check.get("status") != "FULFILLED":
            raise DeliveryError("fulfill", "Pedido não virou FULFILLED")

    def send_log(self, version: str, status: str, log_text: str) -> int:
        """Só confirma com 2xx do servidor — 401 não é "enviado"."""
        resp = self.http.post(
            f"{self.base}{self._route('log')}",
            json={"version": version, "status": status,
                  "log": log_text},
            headers=self._headers(), timeout=self._timeout())
        resp.raise_for_status()
        return resp.status_code
