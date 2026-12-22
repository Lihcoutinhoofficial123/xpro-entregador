"""Serviço foreground do Entregador — vigia permanente (v14).

Processo separado da tela (python-for-android): fechar o app dos
recentes NÃO mata a vigia. Notificação persistente, wakelock parcial
e heartbeat no SQLite pra tela saber que o serviço está vivo.

Quem manda é a flag service_enabled no estado: ligou na tela, roda;
desligou, o serviço encerra sozinho. Login/verificação humana
continua sendo na tela — aqui só marca needs_human e espera.
"""
import os
import sys
import threading
print("XPRO service.py importando", flush=True)
import time
from pathlib import Path

from entregador.background import crash_wait, poll_delay, should_run
from entregador.engine import Engine
from entregador.gmail_trigger import (STATE_FILE, WAKE_FILE,
                                      gmail_proven, read_signal)
from entregador.lojinha import Lojinha
from entregador.remote_config import cached_config
from entregador.rules import PANEL
from entregador.sigma import SigmaClient
from entregador.state import State
from entregador.transport import WebViewTransport


def find_db() -> Path | None:
    arg = os.environ.get("PYTHON_SERVICE_ARGUMENT", "").strip()
    if arg and Path(arg).parent.exists():
        return Path(arg)
    for base in ("/data/data/com.xpro.xproentregador/files",
                 "/data/user/0/com.xpro.xproentregador/files"):
        hits = sorted(Path(base).rglob("entregador.db")) \
            if Path(base).exists() else []
        if hits:
            return hits[0]
    return None


def acquire_wakelock():
    try:
        from jnius import autoclass
        service = autoclass("org.kivy.android.PythonService").mService
        pm = service.getSystemService(
            autoclass("android.content.Context").POWER_SERVICE)
        lock = pm.newWakeLock(1, "xpro:entregador")  # PARTIAL_WAKE_LOCK
        lock.setReferenceCounted(False)
        lock.acquire(24 * 3600 * 1000)  # teto: nunca vaza pra sempre
        return lock
    except Exception:
        return None


def update_notification(state: State, last: dict) -> None:
    """Notificação persistente reflete erro/sucesso (ordem dele):
    falhou a entrega, a barra mostra o motivo simples.

    Montada direto via jnius: autoclass da classe Java própria dá
    ClassNotFoundException no processo do serviço (provado no
    emulador), mesmo ela sendo a superclasse do serviço.
    """
    data = state.get_json("notif_estado", {}) or {}
    texto = str(data.get("texto") or
                "Vigiando a fila — entrega automática")
    if last.get("texto") == texto and not last.get("force"):
        return
    last["force"] = False
    last["texto"] = texto
    try:
        from jnius import autoclass, cast
        service = autoclass("org.kivy.android.PythonService").mService
        context = service.getApplicationContext()
        manager = service.getSystemService(
            autoclass("android.content.Context").NOTIFICATION_SERVICE)
        builder = autoclass("android.app.Notification$Builder")(
            context, "xpro_entregador_vigia")
        title = "⚠️ XPRO Entregador" if data.get("erro") \
            else "XPRO Entregador"
        builder.setContentTitle(cast(
            "java.lang.CharSequence",
            autoclass("java.lang.String")(title)))
        builder.setContentText(cast(
            "java.lang.CharSequence",
            autoclass("java.lang.String")(texto)))
        builder.setSmallIcon(context.getApplicationInfo().icon)
        builder.setOngoing(True)
        builder.setAutoCancel(False)
        notif = builder.build()
        # FLAG_NO_CLEAR | FLAG_ONGOING_EVENT: deslizar na barra
        # não pode matar o vigia (relato do Willian 2026-12-14).
        notif.flags |= 0x20 | 0x02
        manager.notify(service.getServiceId(), notif)
        print(f"XPRO notificacao atualizada: {texto}", flush=True)
    except Exception as exc:
        print(f"XPRO notificacao falhou: {exc!r}", flush=True)


def make_engine(state: State, gen: str) -> Engine:
    email = state.get("email").strip()
    sessao = state.load_session_full(email)
    cookies, token = sessao["cookies"], sessao["token"]

    def context():
        from jnius import autoclass
        return autoclass("org.kivy.android.PythonService").mService

    # v22: chamadas pela WebView logada (fetch na página), com
    # os cookies do login semeados — o HTTP cru tomou 403
    # "Just a moment..." da Cloudflare em todas as variantes.
    sigma = SigmaClient(
        email=email, password=state.get("password"), token=token,
        tokens=sessao["tokens"], user_agent=sessao["user_agent"],
        transport=WebViewTransport(
            cached_config(state)["endpoints"]["sigma_panel_url"], context, on_diag=lambda m: state.log(m)),
        base=state.get("sigma_base"),
        on_session=lambda c, t: state.save_session(email, c, t),
        on_diag=lambda m: state.log(m),
        on_base=lambda b: state.set("sigma_base", b))
    sigma.import_cookies(cookies)
    return Engine(
        state, sigma, Lojinha(state.get("secret").strip()),
        on_human=lambda: state.set("needs_human", "1"),
        should_continue=lambda: (
            state.get("service_enabled") == "1"
            and state.get("service_gen") == gen))


def _safe(fn, default=None):
    """Banco ocupado/erro transitório nunca mata o serviço."""
    try:
        return fn()
    except Exception:
        return default


def main():
    # Sem auto-restart apertado: sticky já religa; restart imediato
    # após crash vira o diálogo "falha contínua" do Android.
    try:
        from jnius import autoclass
        autoclass("org.kivy.android.PythonService") \
            .mService.setAutoRestartService(False)
    except Exception:
        pass
    db = find_db()
    print(f"XPRO service main db={db}", flush=True)
    if db is None:
        print("XPRO service sem banco — encerrando", flush=True)
        return
    state = State(db)
    # Geração do ligamento: desligar/religar troca a geração e este
    # processo encerra — nenhuma tentativa depois do desligar, nem
    # processo zumbi de ligamento anterior (cobrança 2026-12-14).
    gen = state.get("service_gen")
    print(f"XPRO service gen={gen} enabled="
          f"{state.get('service_enabled')}", flush=True)

    def alive() -> bool:
        return (_safe(lambda: state.get("service_enabled"), "0") == "1"
                and _safe(lambda: state.get("service_gen"), "") == gen)

    wake_seen = [_safe(lambda: state.get("queue_wake_at"), "")]
    # v41: sinal do listener Gmail (arquivo no filesDir). O valor
    # inicial é o que já existia ao ligar — só despertar NOVO
    # conta como prova e acorda a fila.
    gmail_wake_seen = [read_signal(db.parent, WAKE_FILE)]

    def gmail_is_proven() -> bool:
        return gmail_proven(
            _safe(lambda: state.get("gmail_trigger_proven"), "0"),
            read_signal(db.parent, STATE_FILE))

    def sleep_interruptible(seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end and alive():
            # Login novo fechado no painel acorda a fila de imediato,
            # sem esperar o ciclo (queue_wake_at mudou).
            wake = _safe(lambda: state.get("queue_wake_at"), "")
            if wake and wake != wake_seen[0]:
                wake_seen[0] = wake
                return
            # v41: notificação do Gmail acordou — confere a fila
            # na hora e marca a prova (fallback pode espaçar).
            gmail_wake = read_signal(db.parent, WAKE_FILE)
            if gmail_wake and gmail_wake != gmail_wake_seen[0]:
                gmail_wake_seen[0] = gmail_wake
                if _safe(lambda: state.get(
                        "gmail_trigger_proven"), "0") != "1":
                    _safe(lambda: state.set(
                        "gmail_trigger_proven", "1"))
                    _safe(lambda: state.set(
                        "gmail_trigger_proven_at",
                        str(int(time.time()))))
                    _safe(lambda: state.log(
                        "Gatilho Gmail provado — notificação "
                        "acordou a fila; fallback espaça pra 30s"))
                return
            time.sleep(min(1.0, end - time.time()))

    # Batimento a cada 5s em thread própria, desde o início: a prova
    # da tela compara duas leituras em 12s. Só bate ligado.
    notif_last: dict = {}

    def _notification_missing() -> bool:
        """Android 14+ deixa dispensar notificação de FGS: se
        sumiu da barra, força recolocar — serviço continua."""
        try:
            from jnius import autoclass
            service = autoclass(
                "org.kivy.android.PythonService").mService
            manager = service.getSystemService(
                autoclass("android.content.Context")
                .NOTIFICATION_SERVICE)
            sid = service.getServiceId()
            return all(sbn.getId() != sid for sbn in
                       manager.getActiveNotifications())
        except Exception:
            return False

    def _heartbeat():
        while alive():
            _safe(lambda: state.set("service_heartbeat",
                                    str(int(time.time()))))
            if _notification_missing():
                notif_last["force"] = True
                print("XPRO notificacao dispensada - "
                      "recolocando, vigia segue", flush=True)
            _safe(lambda: update_notification(state, notif_last))
            time.sleep(5)
    threading.Thread(target=_heartbeat, daemon=True).start()
    _safe(lambda: state.log(
        "Serviço em segundo plano ligado — vigiando sempre"))
    # Quedas repetidas: espera em vez de loop de falha. Ligamento
    # manual pela tela limpa o histórico (não é queda, é o Willian).
    now = time.time()
    starts = [t for t in (state.get_json("service_starts", []) or [])
              if isinstance(t, (int, float))]
    wait = crash_wait(starts, now)
    _safe(lambda: state.set_json(
        "service_starts", (starts + [now])[-10:]))
    if wait and alive():
        _safe(lambda: state.log(
            "Serviço caiu algumas vezes — esperando pra tentar de "
            "novo, sem travar o aparelho"))
        sleep_interruptible(wait)
    lock = acquire_wakelock()
    errors = 0
    engine = None
    engine_session_at = ""
    try:
        while alive():
            _safe(lambda: state.set("service_heartbeat",
                                    str(int(time.time()))))
            try:
                panel_at = float(state.get("panel_open_at") or 0)
            except ValueError:
                panel_at = 0
            if not should_run(
                    _safe(lambda: state.get("service_enabled"), "0"),
                    _safe(lambda: state.get("panel_open"), "0"),
                    panel_at, time.time()):
                sleep_interruptible(5)
                continue
            try:
                # Sessão trocada no painel (relogin): engine velho
                # carrega o token recusado — remonta com o novo.
                session_at = _safe(
                    lambda: state.get("sigma_session_at"), "")
                if engine is not None and \
                        session_at != engine_session_at:
                    engine = None
                    _safe(lambda: state.log(
                        "Login novo detectado — sessão recarregada, "
                        "tentando a fila de imediato"))
                if engine is None:
                    engine = make_engine(state, gen)
                    engine_session_at = session_at
                # Fila primeiro, login sob demanda dentro da entrega:
                # consultar a fila nunca fica refém de login travado,
                # e ligar já consulta de imediato (sem espera inicial).
                engine.run_once()
                # O próprio engine pode ter salvo sessão no login:
                # isso não é relogin do Willian, não remonta à toa.
                engine_session_at = _safe(
                    lambda: state.get("sigma_session_at"),
                    engine_session_at)
                _safe(lambda: state.set("needs_human", "0"))
                errors = 0
                # v41: listener desconectou depois da prova =
                # prova cai e o ritmo volta pros 5s na hora.
                proven = gmail_is_proven()
                if not proven and _safe(lambda: state.get(
                        "gmail_trigger_proven"), "0") == "1":
                    _safe(lambda: state.set(
                        "gmail_trigger_proven", "0"))
                    _safe(lambda: state.log(
                        "Gatilho Gmail desconectado — fila volta "
                        "a conferir a cada 5s"))
                # v40/v41: 5s sem prova, 30s com Gmail provado;
                # sono interrompível ao desligar/trocar geração/
                # login novo/notificação do Gmail.
                sleep_interruptible(poll_delay(
                        0, proven, cached_config(state)))
            except Exception as exc:
                errors += 1
                _safe(lambda: state.log(
                    f"Erro na vigia (2º plano): {exc}"))
                if engine is not None:
                    engine.sigma.logged_in = False
                    engine = None
                sleep_interruptible(poll_delay(
                    errors, config=cached_config(state)))
    except Exception as exc:
        # Última rede: registra e sai limpo, sem crash em loop.
        _safe(lambda: state.log(
            f"Serviço parou por erro interno: {exc}"))
    finally:
        _safe(lambda: state.log(
            "Serviço em segundo plano desligado — vigia parada"))
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass


if __name__ == "__main__":
    main()
