"""Regras puras da tela (v16) — correções do print real de 2026-12-14.

1. Campo vazio NUNCA apaga valor salvo (e-mail/senha/pareamento).
2. Bateria: ações de intent com o nome REAL do Android (sem o
   prefixo ACTION_ na string) e cadeia de fallbacks.
3. Log: "enviado" só com confirmação do servidor; falha vira
   mensagem simples, nunca erro técnico cru na tela.
"""
from __future__ import annotations

# Nomes reais das ações (Settings.ACTION_*): o VALOR da constante é
# "android.settings.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS" — a v15
# montou "...ACTION_REQUEST_..." e o aparelho respondeu
# ActivityNotFoundException.
BATTERY_INTENTS = (
    # (ação, leva o package: na URI?)
    ("android.settings.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS", True),
    ("android.settings.IGNORE_BATTERY_OPTIMIZATION_SETTINGS", False),
    ("android.settings.APPLICATION_DETAILS_SETTINGS", True),
)

BATTERY_MANUAL = ("Não abriu sozinho. Vá em Configurações > Apps > "
                  "XPRO Entregador > Bateria e escolha Sem restrições.")
BATTERY_ASK = "Toque em Permitir pra bateria não matar o Entregador"
BATTERY_OK = "Bateria liberada — sem otimização matando o Entregador"
BATTERY_SETTINGS = ("Na lista, ache o XPRO Entregador e escolha "
                    "Sem restrições")


def merge_fields(saved: dict, typed: dict) -> dict:
    """O que gravar: digitado manda, mas vazio não apaga o salvo."""
    out = {}
    for key in ("email", "password", "secret"):
        value = (typed.get(key) or "").strip() \
            if key != "password" else (typed.get(key) or "")
        out[key] = value if value else (saved.get(key) or "")
    return out


def log_secret(typed: str, saved: str) -> str:
    """Código pra enviar o log: o digitado, senão o salvo."""
    return (typed or "").strip() or (saved or "").strip()


def format_log_tail(lines: list[str], header: str = "",
                    max_chars: int = 12000) -> str:
    """Log pra enviar: CABEÇALHO de estado + linhas MAIS NOVAS.

    O coletor da lojinha corta em 16000 caracteres a partir do
    INÍCIO (slice(0,16000)): mandar 200 linhas fazia o corte comer
    justamente o fim — as linhas novas da v18 nunca apareciam, só
    o histórico velho da v17 (hash idêntico em 4 envios). Aqui vai
    o rabo, com repetições consecutivas resumidas (xN) e linha
    longa truncada, cabendo folgado no limite do coletor.
    """
    compact: list[str] = []
    for raw in lines:
        line = str(raw).strip()
        if len(line) > 220:
            line = line[:217] + "…"
        if compact and compact[-1].split(" (x")[0] == line:
            base, _, count = compact[-1].partition(" (x")
            n = int(count.rstrip(")")) + 1 if count else 2
            compact[-1] = f"{base} (x{n})"
        else:
            compact.append(line)
    head = (header.strip() + "\n") if header.strip() else ""
    budget = max_chars - len(head)
    tail: list[str] = []
    used = 0
    for line in reversed(compact):
        if used + len(line) + 1 > budget:
            break
        tail.append(line)
        used += len(line) + 1
    tail.reverse()
    return head + "\n".join(tail)


def log_failure_message(exc: Exception) -> str:
    """Motivo simples pra tela, sem erro técnico cru."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status in (401, 403):
        return ("Log não enviado: código de pareamento recusado. "
                "Confira o código e tente de novo.")
    if status:
        return f"Log não enviado: a lojinha respondeu {status}. " \
               "Tente de novo daqui a pouco."
    return ("Log não enviado: sem conexão com a lojinha. "
            "Confira a internet e tente de novo.")
