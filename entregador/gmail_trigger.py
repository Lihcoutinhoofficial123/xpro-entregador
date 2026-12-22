"""Gatilho Gmail v41 — lógica pura e sinal por arquivo.

Modelo dual do Willian: notificação do Gmail só ACORDA a vigia
para conferir a fila da lojinha; a fila continua mandando, com
anti-duplicação. O listener Java não lê título/texto/extras,
não guarda credencial e só aceita o pacote do Gmail. Ele grava
um carimbo em arquivo no filesDir; serviço e fallback da tela
conferem esse arquivo no sono interrompível.

Ritmo seguro:
- listener não liberado/não provado/desconectado: fila a cada 5s;
- listener provado por notificação real do Gmail acordando a
  fila: fallback espaçado de 30s + despertar imediato;
- erro/offline: backoff continua mandando (background.py).
"""
from __future__ import annotations

from pathlib import Path

GMAIL_PACKAGE = "com.google.android.gm"
LISTENER_COMPONENT = (
    "com.xpro.xproentregador/"
    "com.xpro.xproentregador.GmailWakeListener")
DEBOUNCE_SECONDS = 15
FAST_POLL = 5
FALLBACK_POLL = 30
WAKE_FILE = "queue_wake_at"
STATE_FILE = "gmail_listener_state"


def should_wake(package: str, last_wake_at: float,
                now: float,
                debounce_seconds: int = DEBOUNCE_SECONDS) -> bool:
    """Só Gmail acorda; rajada dentro do debounce = um despertar."""
    if package != GMAIL_PACKAGE:
        return False
    if last_wake_at and now - last_wake_at < debounce_seconds:
        return False
    return True


def listener_enabled(setting: str | None) -> bool:
    """Settings.Secure.enabled_notification_listeners é lista
    separada por ':' de componentes achatados (pkg/classe)."""
    if not setting:
        return False
    for item in str(setting).split(":"):
        item = item.strip()
        if item == LISTENER_COMPONENT:
            return True
        # Forma curta pkg/.Classe também é válida no Android.
        if item == ("com.xpro.xproentregador/"
                    ".GmailWakeListener"):
            return True
    return False


def signal_dirs(base: str | Path | None) -> list[Path]:
    """Onde o Java (filesDir) e o Python (user_data_dir/db)
    podem estar: confere base, pai e os caminhos do pacote."""
    out: list[Path] = []
    if base:
        p = Path(base)
        for cand in (p, p.parent):
            if cand not in out:
                out.append(cand)
    for cand in (
            Path("/data/data/com.xpro.xproentregador/files"),
            Path("/data/user/0/com.xpro.xproentregador/files")):
        if cand not in out:
            out.append(cand)
    return out


def read_signal(base: str | Path | None,
                filename: str) -> str:
    """Lê o sinal mais recente entre os diretórios candidatos.
    Arquivo ausente/ilegível = "" (sem gatilho, polling manda)."""
    best = ""
    best_mtime = -1.0
    for directory in signal_dirs(base):
        try:
            path = directory / filename
            if not path.is_file():
                continue
            mtime = path.stat().st_mtime
            if mtime >= best_mtime:
                best = path.read_text(
                    encoding="utf-8", errors="ignore").strip()
                best_mtime = mtime
        except Exception:
            continue
    return best


def parse_listener_state(raw: str) -> tuple[str, int]:
    """'connected <millis>' / 'disconnected <millis>' do Java."""
    parts = str(raw or "").strip().split()
    if not parts or parts[0] not in ("connected", "disconnected"):
        return "", 0
    try:
        return parts[0], int(float(parts[1])) if len(parts) > 1 else 0
    except (TypeError, ValueError):
        return parts[0], 0


def gmail_proven(proven_flag: str, listener_raw: str) -> bool:
    """Fallback de 30s só com prova E listener conectado agora.

    Sem arquivo de estado (ex.: listener liberado mas ainda não
    religou após atualizar), não prova: fica nos 5s seguros.
    Desconectado depois da prova derruba pra 5s na hora.
    """
    if proven_flag != "1":
        return False
    state, _at = parse_listener_state(listener_raw)
    return state == "connected"
