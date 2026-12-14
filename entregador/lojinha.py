"""Parte 5a — lojinha: fila, fulfill conferido, envio de log."""
from __future__ import annotations

import requests

from .errors import DeliveryError
from .rules import LOJINHA


class Lojinha:
    def __init__(self, secret: str, http=None):
        self.secret = secret
        self.http = http or requests.Session()

    def _headers(self) -> dict:
        return {"X-Fulfill-Secret": self.secret}

    def pending(self) -> list[dict]:
        resp = self.http.get(f"{LOJINHA}/api/pending",
                             headers=self._headers(), timeout=30)
        resp.raise_for_status()
        return resp.json().get("pending") or []

    def fulfill(self, order_id: str, body: dict) -> None:
        """Entrega e CONFERE FULFILLED — sucesso só com prova."""
        resp = self.http.post(f"{LOJINHA}/api/fulfill/{order_id}",
                              json=body, headers=self._headers(),
                              timeout=30)
        resp.raise_for_status()
        try:
            check = self.http.get(f"{LOJINHA}/api/order/{order_id}",
                                  timeout=30).json()
        except ValueError:
            check = {}
        if check.get("status") != "FULFILLED":
            raise DeliveryError("fulfill", "Pedido não virou FULFILLED")

    def send_log(self, version: str, status: str, log_text: str) -> int:
        """Só confirma com 2xx do servidor — 401 não é "enviado"."""
        resp = self.http.post(f"{LOJINHA}/api/entregador/log",
                              json={"version": version, "status": status,
                                    "log": log_text},
                              headers=self._headers(), timeout=30)
        resp.raise_for_status()
        return resp.status_code
