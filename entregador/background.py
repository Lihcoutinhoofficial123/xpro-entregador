"""Segundo plano — lógica pura da vigia permanente (v14).

O loop de verdade roda no serviço foreground (service.py, processo
separado); aqui fica só a decisão testável: intervalo, backoff de
rede e quando a vigia deve estar de pé.
"""
from __future__ import annotations

CHECK_INTERVAL = 5           # v40: fila a cada 5s, só com vigia ligada
GMAIL_FALLBACK = 30          # v41: só com gatilho Gmail provado
BACKOFF_STEPS = (15, 30, 60, 120, 300)  # erro/offline: teto 5 min
HEARTBEAT_STALE = 120        # sem batimento há 2 min = serviço caído


def backoff_delay(consecutive_errors: int,
                  config: dict | None = None) -> int:
    """Espera após erro de rede/DNS: cresce e trava no teto."""
    timings = (config or {}).get("timings") or {}
    steps = tuple(timings.get("backoff_seconds") or BACKOFF_STEPS)
    if consecutive_errors <= 0:
        return int(timings.get("poll_fast_seconds")
                   or CHECK_INTERVAL)
    idx = min(consecutive_errors - 1, len(steps) - 1)
    return int(steps[idx])


def poll_delay(consecutive_errors: int = 0,
               gmail_proven: bool = False,
               config: dict | None = None) -> int:
    """Intervalo único da fila (serviço e fallback da tela).

    Normal: 5s para o pedido não esperar até 30s só para ser
    visto. v41: com gatilho Gmail provado (notificação real
    acordando a fila + listener conectado), o fallback espaça
    pra 30s e o Gmail acorda na hora — sem prova/desconectado
    volta pros 5s sozinho. Erro/offline: backoff 15s→5min manda
    nos dois modos, sem busy loop e sem martelar a Cloudflare.
    Desligado/painel aberto nem chega aqui: os loops param/
    esperam antes de consultar a fila.
    """
    if consecutive_errors > 0:
        return backoff_delay(consecutive_errors, config)
    timings = (config or {}).get("timings") or {}
    flags = (config or {}).get("flags") or {}
    if gmail_proven and flags.get("gmail_trigger", True):
        return int(timings.get("gmail_fallback_seconds")
                   or GMAIL_FALLBACK)
    return int(timings.get("poll_fast_seconds")
               or CHECK_INTERVAL)


def service_alive(heartbeat_at: float, now: float) -> bool:
    return heartbeat_at > 0 and (now - heartbeat_at) <= HEARTBEAT_STALE


HEARTBEAT_FRESH = 30  # batimento a cada 5s: 30s sem = nao prova vivo


def ui_sync_state(enabled: str, heartbeat_at: float,
                  notification_active: bool, now: float) -> str:
    """Estado que a TELA deve mostrar ao abrir/voltar (v26).

    Defeito relatado: vigia ligada e notificação na barra, mas ao
    reabrir o app a tela dizia DESLIGADO — a UI nascia sempre
    desligada sem consultar o serviço. Quem manda é a flag
    service_enabled + prova de vida (heartbeat/notificação):

    - "desligado": flag desligada (mesmo com heartbeat/notificação
      residuais de um ligamento anterior).
    - "ligado": flag ligada e serviço provado vivo — tela mostra
      ligado e o botão vira DESLIGAR, sem ligar de novo duplicado.
    - "retomar": flag ligada mas sem prova de vida (serviço morto
      de verdade/fechado sem querer) — tela religa o serviço e
      confere a prova, em vez de fingir ligado ou desligado.
    """
    if enabled != "1":
        return "desligado"
    age = now - heartbeat_at if heartbeat_at > 0 else None
    if age is not None and age <= HEARTBEAT_FRESH:
        return "ligado"
    if age is not None and age <= HEARTBEAT_STALE \
            and notification_active:
        return "ligado"
    return "retomar"


CRASH_WINDOW = 600       # janela pra contar quedas do serviço
CRASH_LIMIT = 3          # quedas na janela = espera longa, sem loop


def crash_wait(starts: list[float], now: float) -> int:
    """Segundos pra esperar antes de rodar após quedas repetidas.

    Serviço que morre e volta na hora vira o diálogo do Android
    "aplicativo apresentando falha contínua" (print v15). Com 3+
    inícios em 10 min, espera 5 min em vez de martelar.
    """
    recent = [t for t in starts if now - t <= CRASH_WINDOW]
    return 300 if len(recent) >= CRASH_LIMIT else 0


PANEL_OPEN_MAX = 600     # painel "aberto" há +10 min = estado velho


def should_run(enabled: str, panel_open: str,
               panel_open_at: float = 0, now: float = 0) -> bool:
    """Vigia roda se o Willian ligou e o painel não está aberto na tela
    (painel aberto = login/verificação humana em andamento).

    Estado velho não trava pra sempre (v18): panel_open gravado por
    versão anterior, sem carimbo de hora ou com carimbo vencido, é
    ignorado — senão atualizar o app com o painel aberto matava a
    vigia em silêncio, com heartbeat e notificação normais.
    """
    if enabled != "1":
        return False
    if panel_open != "1":
        return True
    if not panel_open_at or not now:
        return True
    return (now - panel_open_at) > PANEL_OPEN_MAX


# --- limite duro de tentativas por pedido (ordem 2026-12-14) ---
# Martelar o Sigma em erro pode bloquear o painel do Willian.
# 3 tentativas com espera crescente, depois pausa longa e aviso.
MAX_ATTEMPTS = 3
ATTEMPT_WAITS = (60, 300)        # após 1ª e 2ª falha
LONG_PAUSE = 1800                # após a 3ª: 30 min sem tentar


def attempt_wait(failures: int,
                 config: dict | None = None) -> int:
    """Espera antes da próxima tentativa do MESMO pedido."""
    timings = (config or {}).get("timings") or {}
    waits = tuple(timings.get("attempt_waits_seconds")
                  or ATTEMPT_WAITS)
    long_pause = int(timings.get("long_pause_seconds")
                     or LONG_PAUSE)
    if failures <= 0:
        return 0
    max_attempts = int((config or {}).get("limits", {}).get(
        "max_attempts") or MAX_ATTEMPTS)
    if failures >= max_attempts:
        return long_pause
    return int(waits[min(failures - 1, len(waits) - 1)])


def service_proof(heartbeat_before: float, heartbeat_after: float,
                  notification_active: bool, now: float) -> tuple[bool, str]:
    """Prova real de segundo plano (v17).

    A v15/v16 diziam "ligado" com um batimento só — mas o processo do
    serviço escrevia o batimento e morria em seguida (startForeground
    sem tipo no Android 14+), e a checagem passava. Prova de verdade:
    batimento AVANÇANDO entre duas leituras + notificação ativa do app.
    Retorna (provado, motivo simples pro log/tela).
    """
    if heartbeat_after <= 0:
        return False, "serviço não deu sinal de vida"
    if heartbeat_after <= heartbeat_before:
        return False, "serviço parou logo depois de ligar"
    if not service_alive(heartbeat_after, now):
        return False, "serviço sem batimento recente"
    if not notification_active:
        return False, "notificação do segundo plano não apareceu"
    return True, "segundo plano provado: serviço vivo e notificação ativa"
