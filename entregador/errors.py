"""Parte 1a — erros tipados. Nada de exceção genérica vazando pra tela."""
from __future__ import annotations


class DeliveryError(Exception):
    """Falha conhecida de uma etapa; `step` diz onde parou."""

    def __init__(self, step: str, message: str, status: int | None = None,
                 errors: dict | None = None):
        super().__init__(message)
        self.step = step
        self.status = status
        # Erros de validação do painel por campo (422), sem valores:
        # permite completar o formulário na mesma tentativa.
        self.errors = errors or {}


class HumanVerificationRequired(DeliveryError):
    """422 do painel: primeiro login exige verificação humana.

    Não é senha errada e repetir o POST não resolve: o usuário conclui
    no painel dentro do app e a sessão resultante é salva.
    """

    def __init__(self, message: str = "Verificação humana necessária"):
        super().__init__("login-human", message)
