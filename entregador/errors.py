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


def is_panel_updating(exc: Exception) -> bool:
    """500 real (2026-12-14 21:18, v33): "Este painel está
    sendo atualizado. Tente novamente em 10 minutos." Não é
    erro do pedido nem rota errada: é o painel em manutenção.
    Repetir em 1 min só martela; a pausa certa é 10 min."""
    if getattr(exc, "step", "") == "painel-atualizando":
        return True
    text = str(exc).lower()
    return getattr(exc, "status", None) == 500 and (
        "sendo atualizado" in text or "being updated" in text
        or "panel is updating" in text)


class HumanVerificationRequired(DeliveryError):
    """422 do painel: primeiro login exige verificação humana.

    Não é senha errada e repetir o POST não resolve: o usuário conclui
    no painel dentro do app e a sessão resultante é salva.
    """

    def __init__(self, message: str = "Verificação humana necessária"):
        super().__init__("login-human", message)
