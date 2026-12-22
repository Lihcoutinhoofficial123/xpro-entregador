"""Parte 6 — tela do app (Kivy) + painel Sigma dentro do app.

Regras de thread (erros reais v3-v7):
- WebView só nasce/vive/morre na thread de UI do Android
  (run_on_ui_thread); a thread do Kivy NÃO tem Looper.
- Widget Kivy só é tocado via Clock; loop não lê widget.
- Botão nativo usa cast CharSequence (pyjnius não aceita str).
- Fechar painel é idempotente (PanelSession): sem loop de log.
"""
import json
import threading
import time
from pathlib import Path

from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.graphics import Color, RoundedRectangle
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.image import Image
from kivy.uix.label import Label
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput

from entregador import __version__
from entregador.background import poll_delay
from entregador.app_rules import (BATTERY_ASK, BATTERY_INTENTS,
                                  BATTERY_MANUAL, BATTERY_OK,
                                  BATTERY_SETTINGS, format_log_tail,
                                  log_failure_message, log_secret,
                                  merge_fields)
from entregador.engine import Engine
from entregador.gmail_trigger import (STATE_FILE, WAKE_FILE,
                                      gmail_proven, listener_enabled,
                                      read_signal)
from entregador.lojinha import Lojinha
from entregador.remote_config import cached_config
from entregador.rules import PANEL
from entregador.session import (PanelSession, parse_cookie_header,
                                token_candidates, token_from_storage)
from entregador.sigma import SigmaClient
from entregador.state import State
from entregador.transport import WebViewTransport

BLACK, CARD, FIELD = (0.02, 0.02, 0.03, 1), (0.08, 0.08, 0.10, 1), \
    (0.13, 0.13, 0.16, 1)
RED, RED_DARK = (0.85, 0.05, 0.10, 1), (0.55, 0.03, 0.06, 1)
WHITE, SILVER, GREEN = (1, 1, 1, 1), (0.78, 0.80, 0.85, 1), \
    (0.15, 0.85, 0.35, 1)
GREY = (0.18, 0.18, 0.22, 1)


def field(hint, text="", password=False):
    return TextInput(hint_text=hint, text=text, password=password,
                     multiline=False, size_hint_y=None, height=54,
                     font_size=16, background_color=FIELD,
                     foreground_color=WHITE, hint_text_color=SILVER,
                     cursor_color=RED, padding=[16, 16, 16, 16])


def _empty_identity():
    from entregador.session import Identity
    return Identity()


def button(text, bg=RED, height=54):
    return Button(text=text, size_hint_y=None, height=height,
                  font_size=16, bold=True, color=WHITE,
                  background_normal="", background_color=bg)


class EntregadorApp(App):
    def build(self):
        self.state = State(Path(self.user_data_dir) / "entregador.db")
        self.running = False
        self.panel = PanelSession()
        self._webview = self._wrapper = self._poll = None
        # Referências FORTES e separadas: o botão fechar e o voltar
        # NUNCA podem sair da memória enquanto o painel está aberto.
        # Bug v9: tudo ia numa lista só, truncada a cada poll (2s);
        # em ~10s o listener do botão era coletado e o clique morria.
        self._click_listener = self._back_listener = None
        self._close_btn = None
        self._js_callbacks = []
        self._loop_gen = 0
        self._run_lock = threading.Lock()
        self._opening = False
        self._auto_tried = False
        self._clear_armed = False
        self._checking = False
        Window.bind(on_keyboard=self._on_keyboard)

        root = BoxLayout(orientation="vertical", padding=18, spacing=12)
        with root.canvas.before:
            Color(*BLACK)
            self._bg = RoundedRectangle(radius=[0])
        root.bind(pos=lambda *_: setattr(self._bg, "pos", root.pos),
                  size=lambda *_: setattr(self._bg, "size", root.size))

        header = BoxLayout(size_hint_y=None, height=92, spacing=14)
        logo = Path(__file__).with_name("icon.png")
        if logo.exists():
            header.add_widget(Image(source=str(logo),
                                    size_hint=(None, 1), width=92))
        titles = BoxLayout(orientation="vertical")
        for text, size, color in (
                ("[b]XPRO[/b] Entregador", 28, WHITE),
                (f"Entrega automática · Python v{__version__} (do zero)",
                 14, SILVER)):
            label = Label(text=text, markup=True, font_size=size,
                          color=color, halign="left", valign="middle")
            label.bind(size=label.setter("text_size"))
            titles.add_widget(label)
        header.add_widget(titles)
        root.add_widget(header)

        card = BoxLayout(orientation="vertical", padding=18, spacing=10,
                         size_hint_y=None, height=318)
        with card.canvas.before:
            Color(*CARD)
            card._bg = RoundedRectangle(radius=[18])
        card.bind(pos=lambda *_: setattr(card._bg, "pos", card.pos),
                  size=lambda *_: setattr(card._bg, "size", card.size))
        card.add_widget(Label(text="LOGIN DO PAINEL SIGMA", font_size=13,
                              bold=True, color=RED, size_hint_y=None,
                              height=22, halign="left"))
        self.email = field("E-mail do painel", self.state.get("email"))
        self.password = field("Senha do painel",
                              self.state.get("password"), password=True)
        self.secret = field("Código de pareamento da lojinha",
                            self.state.get("secret"), password=True)
        for w in (self.email, self.password, self.secret):
            card.add_widget(w)
        self.toggle = button("▶  LIGAR ENTREGADOR", height=60)
        self.toggle.bind(on_press=self.on_toggle)
        card.add_widget(self.toggle)
        root.add_widget(card)

        row = BoxLayout(size_hint_y=None, height=34, spacing=8)
        self.dot = Label(text="●", font_size=20, color=RED,
                         size_hint_x=None, width=26)
        self.status = Label(text="Desligado — aguardando você ligar",
                            font_size=15, color=SILVER, halign="left")
        self.status.bind(size=self.status.setter("text_size"))
        row.add_widget(self.dot)
        row.add_widget(self.status)
        root.add_widget(row)

        actions = BoxLayout(size_hint_y=None, height=50, spacing=10)
        for text, bg, fn in (
                ("Abrir painel", RED_DARK,
                 lambda _b: self.open_panel(manual=True)),
                ("Enviar log", GREY, self.on_send_log),
                ("Apagar log", GREY, self.on_clear_log),
                ("Bateria", GREY, self.on_battery)):
            btn = button(text, bg=bg, height=50)
            btn.bind(on_press=fn)
            actions.add_widget(btn)
        root.add_widget(actions)

        # v41: gatilho Gmail — botão/status da permissão especial.
        # Sem liberar, nada quebra: a fila segue a cada 5s.
        self.gmail_btn = button(
            "Acordar pelo Gmail: conferindo…", bg=GREY, height=50)
        self.gmail_btn.bind(on_press=self.on_gmail_trigger)
        root.add_widget(self.gmail_btn)
        Clock.schedule_once(
            lambda _dt: self._refresh_gmail_button(), 0.6)

        root.add_widget(Label(text="ATIVIDADE", font_size=12, bold=True,
                              color=SILVER, size_hint_y=None, height=20,
                              halign="left"))
        self.log_label = Label(text="\n".join(self.state.logs()) or
                               "Nenhuma atividade ainda.", valign="top",
                               halign="left", font_size=14, color=WHITE,
                               size_hint_y=None)
        self.log_label.bind(size=self.log_label.setter("text_size"))
        self.log_label.bind(texture_size=lambda *_: setattr(
            self.log_label, "height",
            max(self.log_label.texture_size[1], 40)))
        scroll = ScrollView()
        scroll.add_widget(self.log_label)
        root.add_widget(scroll)
        root.add_widget(Label(
            text="XPro Software · entrega na tela + e-mail do cliente",
            font_size=12, color=SILVER, size_hint_y=None, height=22))
        # v26: a tela nasce consultando o serviço de verdade — se a
        # vigia já estava ligada (notificação na barra), mostra
        # LIGADO, nunca desligado com o serviço vivo.
        Clock.schedule_once(
            lambda _dt: self._sync_ui_with_service("abertura"), 0.5)
        return root

    # --- utilidades (thread do Kivy) ---
    def _creds(self):
        return (self.email.text.strip(), self.password.text,
                self.secret.text.strip())

    def _save_fields(self):
        # Campo vazio NUNCA apaga o salvo (print v15: tocar Enviar
        # log com a tela vazia apagava login e pareamento).
        email, password, secret = self._creds()
        merged = merge_fields(
            {"email": self.state.get("email"),
             "password": self.state.get("password"),
             "secret": self.state.get("secret")},
            {"email": email, "password": password, "secret": secret})
        for key, value in merged.items():
            self.state.set(key, value)
        # Repovoa a tela com o salvo onde estiver vazia.
        if not self.email.text.strip():
            self.email.text = merged["email"]
        if not self.password.text:
            self.password.text = merged["password"]
        if not self.secret.text.strip():
            self.secret.text = merged["secret"]

    def refresh_log(self):
        self.log_label.text = "\n".join(self.state.logs()) or \
            "Nenhuma atividade ainda."

    def _set_status(self, text, color):
        self.status.text, self.dot.color = text, color

    def _transport(self):
        """v22: chamadas ao painel pela WebView logada (fetch na
        página). O HTTP cru tomou 403 "Just a moment..." da
        Cloudflare em todas as variantes (log v21)."""
        def context():
            from jnius import autoclass
            return autoclass(
                "org.kivy.android.PythonActivity").mActivity
        return WebViewTransport(
            cached_config(self.state)["endpoints"]["sigma_panel_url"], context,
            on_diag=lambda m: self.state.log(m))

    def _engine(self, creds) -> Engine:
        email, password, secret = creds
        sessao = self.state.load_session_full(email)
        cookies, token = sessao['cookies'], sessao['token']
        sigma = SigmaClient(
            email=email, password=password, token=token,
            tokens=sessao["tokens"], user_agent=sessao["user_agent"],
            transport=self._transport(),
            base=self.state.get("sigma_base"),
            on_session=lambda c, t: self.state.save_session(email, c, t),
            on_diag=lambda m: self.state.log(m),
            on_base=lambda b: self.state.set("sigma_base", b))
        sigma.import_cookies(cookies)
        return Engine(
            self.state, sigma, Lojinha(secret),
            should_continue=lambda: self.running,
            on_log=lambda _m: Clock.schedule_once(
                lambda _dt: self.refresh_log()),
            on_human=lambda: Clock.schedule_once(
                lambda _dt: self.open_panel()))

    # --- ligar/desligar ---
    def _apply_running_ui(self):
        self.toggle.text = "■  DESLIGAR" if self.running else \
            "▶  LIGAR ENTREGADOR"
        self.toggle.background_color = RED_DARK if self.running else RED

    def _sync_ui_with_service(self, source):
        """v26: tela reflete o serviço real ao abrir/voltar.

        Serviço vivo + UI nova = LIGADO (botão DESLIGAR, sem ligar
        duplicado). Flag desligada = desligado. Flag ligada sem
        prova de vida = religa o serviço e confere (fechou sem
        querer, volta sozinho)."""
        from entregador.background import ui_sync_state
        enabled = self.state.get("service_enabled")
        heartbeat = self._read_heartbeat()
        notification = self._notification_active() \
            if enabled == "1" else False
        now = time.time()
        state = ui_sync_state(enabled, heartbeat, notification, now)
        age = int(now - heartbeat) if heartbeat > 0 else -1
        if source == "abertura" or state == "retomar" or \
                (state == "ligado") != self.running:
            self.state.log(
                f"Sincronia da tela ({source}): {state} "
                f"heartbeat_ha={age}s "
                f"notificacao={'sim' if notification else 'nao'}")
        if state == "desligado":
            if self.running:
                self.running = False
                self._loop_gen += 1
                self._apply_running_ui()
            self._set_status("Desligado — aguardando você ligar", RED)
            return
        if state == "ligado":
            if not self.running:
                self.running = True
                # Invalida loop de tela antigo: quem vigia é o
                # serviço, nada de vigia duplicada.
                self._loop_gen += 1
                self._apply_running_ui()
            self._set_status("Ligado — vigiando sempre, mesmo fechado",
                             GREEN)
            self.refresh_log()
            return
        # retomar: flag ligada, serviço sem prova de vida.
        if not all((self.state.get("email"),
                    self.state.get("password"),
                    self.state.get("secret"))):
            self.running = False
            self._apply_running_ui()
            self._set_status("Preenche e-mail, senha e pareamento", RED)
            return
        if now - getattr(self, "_resume_attempt_at", 0) < 60 \
                and self.running:
            return  # prova do religamento anterior ainda pendente
        self._resume_attempt_at = now
        self.running = True
        self._loop_gen += 1
        self._apply_running_ui()
        self._set_status("Ligando o segundo plano…", GREEN)
        # Geração nova: processo velho (se existir travado) encerra,
        # só o religado vigia — sem duplicar.
        self.state.set("service_gen", str(int(now * 1000)))
        self._write_boot_flag(True)
        if not self._start_service():
            creds = (self.state.get("email"),
                     self.state.get("password"),
                     self.state.get("secret"))
            threading.Thread(target=self._loop,
                             args=(self._loop_gen, creds),
                             daemon=True).start()
            return
        self._service_started_at = now
        self._heartbeat_first = self._read_heartbeat()
        self._proof_retried = False
        gen = self._loop_gen
        Clock.schedule_once(lambda _dt: self._check_service(gen), 12)
        self.refresh_log()

    def on_toggle(self, _btn):
        self._save_fields()
        if not self.running and not all(self._creds()):
            self._set_status("Preenche e-mail, senha e pareamento", RED)
            return
        self.running = not self.running
        self._apply_running_ui()
        self._loop_gen += 1
        # A flag é quem manda no serviço de 2º plano (e no boot).
        # Geração nova a cada ligar/desligar: processo de ligamento
        # anterior encerra — desligar para de verdade.
        self.state.set("service_gen", str(int(time.time() * 1000)))
        self.state.set("service_enabled", "1" if self.running else "0")
        if self.running:
            # Ligamento manual não é queda: histórico de quedas não
            # pode atrasar a vigia (ele ligou, consulta já).
            self.state.set_json("service_starts", [])
            if self._webview is None:
                self.state.set("panel_open", "0")  # estado velho fora
        else:
            self.state.log("Desligado por você — vigia parada, "
                           "nenhuma tentativa depois daqui")
        self._write_boot_flag(self.running)
        if self.running:
            self._auto_tried = False
            self._set_status("Ligando o segundo plano…", GREEN)
            self._request_notification_permission()
            # Primeira vez (sem sessão salva): painel abre no app pra
            # logar/verificação humana, sem login por API antes (422).
            if not self.state.has_session(self.email.text.strip()):
                self.open_panel(first_login=True)
            if not self._start_service():
                # Fora do Android/serviço falhou: vigia na tela mesmo.
                creds = self._creds()
                threading.Thread(target=self._loop,
                                 args=(self._loop_gen, creds),
                                 daemon=True).start()
            else:
                # Prova em duas amostras: batimento avancando +
                # notificacao ativa. Um batimento so nao prova nada
                # (v15/v16: servico escrevia e morria em seguida).
                self._service_started_at = time.time()
                self._heartbeat_first = self._read_heartbeat()
                self._proof_retried = False
                gen = self._loop_gen
                Clock.schedule_once(
                    lambda _dt: self._check_service(gen), 12)
        else:
            self._stop_service()
            self._set_status("Desligado — aguardando você ligar", RED)
            self._close_panel()

    # --- serviço em segundo plano (v14) ---
    def _db_path(self):
        return str(Path(self.user_data_dir) / "entregador.db")

    def _write_boot_flag(self, enabled):
        try:
            flag = Path(self.user_data_dir) / "entregador_enabled"
            if enabled:
                flag.write_text("1")
            elif flag.exists():
                flag.unlink()
        except Exception:
            pass

    def _start_service(self) -> bool:
        try:
            from jnius import autoclass
            service = autoclass(
                "com.xpro.xproentregador.ServiceEntregador")
            activity = autoclass(
                "org.kivy.android.PythonActivity").mActivity
            service.start(activity, "icon", "XPRO Entregador",
                          "Vigiando a fila — entrega automática",
                          self._db_path())
            return True
        except Exception as exc:
            self.state.log(f"Serviço 2º plano não abriu ({exc}) — "
                           "vigia só com o app aberto")
            return False

    def _read_heartbeat(self) -> float:
        try:
            return float(self.state.get("service_heartbeat") or 0)
        except ValueError:
            return 0

    def _notification_active(self) -> bool:
        """Notificação do vigia postada de verdade? (prova v17)"""
        try:
            from jnius import autoclass
            activity = autoclass(
                "org.kivy.android.PythonActivity").mActivity
            manager = activity.getSystemService(
                autoclass("android.content.Context")
                .NOTIFICATION_SERVICE)
            for sbn in manager.getActiveNotifications():
                if sbn.getPackageName() == activity.getPackageName():
                    return True
            return False
        except Exception as exc:
            self.state.log(f"Conferir notificação falhou: {exc}")
            return False

    def _request_notification_permission(self):
        """Android 13+: sem pedir em tempo de execução, a notificação
        do segundo plano não aparece (declarar no manifesto não basta)."""
        try:
            from jnius import autoclass
            activity = autoclass(
                "org.kivy.android.PythonActivity").mActivity
            if autoclass("android.os.Build$VERSION").SDK_INT < 33:
                return
            perm = "android.permission.POST_NOTIFICATIONS"
            granted = activity.checkSelfPermission(perm) == 0
            self.state.log("Permissão de notificação: "
                           + ("liberada" if granted else "pedindo…"))
            if not granted:
                activity.requestPermissions([perm], 1701)
        except Exception as exc:
            self.state.log(f"Pedir permissão de notificação falhou: {exc}")

    def _check_service(self, gen):
        if not self.running or gen != self._loop_gen:
            return
        from entregador.background import service_proof
        ok, motivo = service_proof(
            getattr(self, "_heartbeat_first", 0),
            self._read_heartbeat(),
            self._notification_active(),
            time.time())
        self.state.log(f"Prova do segundo plano: {motivo}")
        if not ok and not getattr(self, "_proof_retried", False) \
                and self._read_heartbeat() > \
                getattr(self, "_heartbeat_first", 0):
            # Servico vivo, so falta a notificacao: pode ser a caixa
            # de permissao ainda aberta. Confere de novo em 20s antes
            # de desistir (e nao roda vigia duplicada na tela).
            self._proof_retried = True
            self._heartbeat_first = self._read_heartbeat()
            Clock.schedule_once(
                lambda _dt: self._check_service(gen), 20)
            return
        if ok:
            self._set_status("Ligado — vigiando sempre, mesmo fechado",
                             GREEN)
            self.refresh_log()
            return
        self._set_status("Vigiando com o app aberto — segundo plano "
                         "não subiu neste aparelho", RED)
        self.refresh_log()
        creds = self._creds()
        threading.Thread(target=self._loop, args=(gen, creds),
                         daemon=True).start()

    def _stop_service(self):
        try:
            from jnius import autoclass
            service = autoclass(
                "com.xpro.xproentregador.ServiceEntregador")
            activity = autoclass(
                "org.kivy.android.PythonActivity").mActivity
            service.stop(activity)
        except Exception:
            pass  # flag desligada encerra o serviço sozinho

    def on_battery(self, _btn):
        """Pede isenção da otimização de bateria (Motorola mata app).

        Cadeia de fallbacks com os nomes REAIS das ações; se nada
        abrir, orienta o caminho manual — erro técnico nunca cru.
        """
        try:
            from jnius import autoclass
            activity = autoclass(
                "org.kivy.android.PythonActivity").mActivity
            pm = activity.getSystemService(
                autoclass("android.content.Context").POWER_SERVICE)
            pkg = activity.getPackageName()
            if pm.isIgnoringBatteryOptimizations(pkg):
                self._set_status(BATTERY_OK, GREEN)
                return
            messages = (BATTERY_ASK, BATTERY_SETTINGS, BATTERY_SETTINGS)
            for (action, with_pkg), message in zip(BATTERY_INTENTS,
                                                   messages):
                try:
                    intent = autoclass("android.content.Intent")(action)
                    if with_pkg:
                        intent.setData(
                            autoclass("android.net.Uri").parse(
                                f"package:{pkg}"))
                    activity.startActivity(intent)
                    self._set_status(message, RED)
                    return
                except Exception:
                    continue  # próximo fallback da cadeia
            self._set_status(BATTERY_MANUAL, RED)
        except Exception:
            self._set_status(BATTERY_MANUAL, RED)

    # --- gatilho Gmail v41 ---
    def _gmail_enabled(self) -> bool:
        try:
            from jnius import autoclass
            activity = autoclass(
                "org.kivy.android.PythonActivity").mActivity
            setting = autoclass("android.provider.Settings$Secure") \
                .getString(activity.getContentResolver(),
                           "enabled_notification_listeners")
            return listener_enabled(setting)
        except Exception:
            return False

    def _gmail_is_proven(self) -> bool:
        return gmail_proven(
            self.state.get("gmail_trigger_proven"),
            read_signal(self.user_data_dir, STATE_FILE))

    def _refresh_gmail_button(self):
        try:
            if self._gmail_is_proven():
                self.gmail_btn.text = \
                    "Acordar pelo Gmail: liberado e provado ✓"
                self.gmail_btn.background_color = GREEN
            elif self._gmail_enabled():
                self.gmail_btn.text = (
                    "Acordar pelo Gmail: liberado — "
                    "aguardando 1ª notificação")
                self.gmail_btn.background_color = GREY
            else:
                self.gmail_btn.text = \
                    "Acordar pelo Gmail: não liberado (toque aqui)"
                self.gmail_btn.background_color = GREY
        except Exception:
            pass  # status é enfeite: polling manda sem ele

    def on_gmail_trigger(self, _btn):
        """Abre o acesso a notificações do Android. É só gatilho
        por pacote do Gmail: o app não lê e-mail nem conteúdo.
        Se cair em 'configurações restritas' (APK por fora),
        orienta o caminho manual sem travar a vigia."""
        self._save_fields()
        if self._gmail_enabled():
            self._set_status(
                "Gmail já liberado — notificação dele acorda a "
                "fila na hora", GREEN)
            self._refresh_gmail_button()
            return
        try:
            from jnius import autoclass
            activity = autoclass(
                "org.kivy.android.PythonActivity").mActivity
            intent = autoclass("android.content.Intent")(
                "android.settings."
                "ACTION_NOTIFICATION_LISTENER_SETTINGS")
            activity.startActivity(intent)
            self._set_status(
                "Libera o XPRO Entregador aí — é só gatilho do "
                "Gmail, não lê e-mail. Se der 'restrito': "
                "Informações do app → ⋮ → Permitir configurações "
                "restritas, e volta aqui", RED)
            self.state.log(
                "Tela de acesso a notificações aberta pro "
                "gatilho Gmail")
        except Exception as exc:
            self._set_status(
                "Não abriu as configurações — fila segue a cada "
                "5s sem o gatilho", RED)
            self.state.log(
                f"Abrir acesso a notificações falhou: {exc}")

    def on_pause(self):
        # Minimizar/fechar da tela NÃO desliga a vigia (serviço roda).
        return True

    def on_resume(self):
        # v26: voltar pra tela também sincroniza com o serviço.
        self._sync_ui_with_service("volta")
        self._refresh_gmail_button()
        self.refresh_log()
        if self.state.get("needs_human") == "1" and self.running:
            self._set_status("Painel pede login — toque em Abrir painel",
                             RED)

    def _loop(self, gen, creds):
        engine = self._engine(creds)
        session_at = self.state.get("sigma_session_at")
        errors = 0
        engine.log("Entregador ligado")
        while self.running and gen == self._loop_gen:
            if self._webview is not None or self._opening:
                time.sleep(2)  # painel aberto: fila espera
                continue
            if self.state.get("sigma_session_at") != session_at:
                # Relogin no painel: descarta o cliente da sessão
                # velha recusada e tenta a fila com a nova já.
                session_at = self.state.get("sigma_session_at")
                engine = self._engine(creds)
            if not engine.sigma.logged_in:
                engine = self._engine(creds)  # importa sessão nova
                try:
                    if not engine.ensure_login():
                        time.sleep(30)
                        continue
                except Exception as exc:
                    engine.log(f"Login Sigma: {exc}")
                    time.sleep(30)
                    continue
            if gen != self._loop_gen:
                break
            try:
                with self._run_lock:
                    engine.run_once()
                errors = 0
            except Exception as exc:
                errors += 1
                engine.log(f"Erro na vigia: {exc}")
            # v40/v41: fallback da tela usa o mesmo ritmo do
            # serviço: 5s sem prova, 30s com Gmail provado, sono
            # interrompível pela notificação do Gmail; erro/
            # offline cai no backoff, sem martelar.
            delay = poll_delay(errors, self._gmail_is_proven(),
                               cached_config(self.state))
            wake_seen = read_signal(self.user_data_dir, WAKE_FILE)
            end = time.time() + delay
            while time.time() < end and self.running \
                    and gen == self._loop_gen:
                wake = read_signal(self.user_data_dir, WAKE_FILE)
                if wake and wake != wake_seen:
                    if self.state.get(
                            "gmail_trigger_proven") != "1":
                        self.state.set("gmail_trigger_proven", "1")
                        self.state.set(
                            "gmail_trigger_proven_at",
                            str(int(time.time())))
                        engine.log(
                            "Gatilho Gmail provado — notificação "
                            "acordou a fila; fallback espaça "
                            "pra 30s")
                    break
                time.sleep(min(1.0, end - time.time()))
        if gen == self._loop_gen:
            engine.log("Entregador desligado")

    # --- painel dentro do app ---
    @staticmethod
    def _run_on_ui(fn):
        try:
            from android.runnable import run_on_ui_thread
        except ImportError:
            fn()  # fora do Android: sem WebView de verdade
            return
        run_on_ui_thread(fn)()

    def open_panel(self, manual=False, first_login=False):
        if self._webview is not None or self._opening:
            return
        if not manual and self._auto_tried:
            return  # automático 1x por ligamento, sem spam
        self._opening = self._auto_tried = True
        self.state.set("panel_open", "1")  # serviço espera o login
        self.state.set("panel_open_at", str(int(time.time())))
        self._save_fields()
        self.panel.login_email = self.email.text.strip()
        # Relogin (manual ou pedido pela vigia): painel fica aberto
        # até ELE fechar. O resto da sessão velha na WebView
        # (Dashboard/token) fechava sozinho em ~4s sem relogar (v19).
        old_cookies, old_token = self.state.load_session(
            self.email.text.strip())
        self.panel.open(relogin=not first_login, old_token=old_token,
                        old_cookies=old_cookies)
        self._set_status(
            "Primeiro login: logue no painel acima e conclua a "
            "verificação humana" if first_login else
            "Painel aberto pra relogar — fica aberto até você tocar "
            "em JÁ LOGUEI", RED)
        self.state.log("Abrindo painel dentro do app…"
                       + ("" if first_login else
                          " (relogin: só fecha quando você fechar)"))
        self.refresh_log()
        self._run_on_ui(self._create_webview)

    @staticmethod
    def _listener_classes():
        from jnius import PythonJavaClass, java_method

        class Click(PythonJavaClass):
            __javainterfaces__ = ["android/view/View$OnClickListener"]
            __javacontext__ = "app"

            def __init__(self, cb):
                super().__init__()
                self.cb = cb

            @java_method("(Landroid/view/View;)V")
            def onClick(self, view):
                self.cb()

        class Key(PythonJavaClass):
            __javainterfaces__ = ["android/view/View$OnKeyListener"]
            __javacontext__ = "app"

            def __init__(self, cb):
                super().__init__()
                self.cb = cb

            @java_method("(Landroid/view/View;ILandroid/view/KeyEvent;)Z")
            def onKey(self, view, key_code, event):
                if key_code == 4 and event.getAction() == 0:
                    return bool(self.cb())
                return False

        class JsValue(PythonJavaClass):
            __javainterfaces__ = ["android/webkit/ValueCallback"]
            __javacontext__ = "app"

            def __init__(self, cb):
                super().__init__()
                self.cb = cb

            @java_method("(Ljava/lang/Object;)V")
            def onReceiveValue(self, value):
                self.cb(value)

        return Click, Key, JsValue

    def _create_webview(self):
        """Thread de UI do Android. Não tocar widget Kivy aqui."""
        wrapper = webview = None
        try:
            from jnius import autoclass, cast
            activity = autoclass(
                "org.kivy.android.PythonActivity").mActivity
            webview = autoclass("android.webkit.WebView")(activity)
            webview.setWebViewClient(
                autoclass("android.webkit.WebViewClient")())
            settings = webview.getSettings()
            settings.setJavaScriptEnabled(True)
            settings.setDomStorageEnabled(True)
            settings.setDatabaseEnabled(True)
            cookies = autoclass("android.webkit.CookieManager").getInstance()
            cookies.setAcceptCookie(True)
            cookies.setAcceptThirdPartyCookies(webview, True)

            Click, Key, _ = self._listener_classes()
            click = Click(lambda: Clock.schedule_once(
                lambda _dt: self._manual_close()))
            back = Key(lambda: self._panel_back())
            self._click_listener, self._back_listener = click, back
            webview.setOnKeyListener(back)
            webview.setFocusableInTouchMode(True)

            params_cls = autoclass("android.widget.FrameLayout$LayoutParams")
            metrics = activity.getResources().getDisplayMetrics()
            wrapper = autoclass("android.widget.FrameLayout")(activity)
            wrapper.addView(webview, params_cls(-1, -1))
            try:
                btn = autoclass("android.widget.Button")(activity)
                btn.setText(cast("java.lang.CharSequence",
                                 autoclass("java.lang.String")(
                                     "✓  JÁ LOGUEI — FECHAR PAINEL")))
                btn.setTextColor(-1)
                btn.setTextSize(16.0)
                btn.setBackgroundColor(autoclass(
                    "android.graphics.Color").parseColor("#D90D1A"))
                btn.setOnClickListener(click)
                btn.setClickable(True)
                btn.setFocusable(True)
                self._close_btn = btn
                bp = params_cls(-1, int(58 * metrics.density))
                bp.gravity = 80  # BOTTOM
                wrapper.addView(btn, bp)
            except Exception as exc:  # escape não derruba o painel
                Clock.schedule_once(lambda _dt, e=str(exc): (
                    self.state.log(f"Botão fechar falhou: {e}"),
                    self.refresh_log()))
            params = params_cls(-1, int(metrics.heightPixels * 0.70))
            params.gravity = 48  # TOP
            activity.addContentView(wrapper, params)
            webview.requestFocus()
            webview.loadUrl(cached_config(self.state)["endpoints"]["sigma_panel_url"] + "/")
        except Exception as exc:
            Clock.schedule_once(
                lambda _dt, e=str(exc): self._open_failed(e))
            return
        self._webview, self._wrapper = webview, wrapper
        Clock.schedule_once(lambda _dt: self._start_poll())

    def _open_failed(self, error):
        self._opening = False
        self.panel.force_close()
        self.state.log(f"Não consegui abrir o painel: {error}")
        self._set_status("Falha abrindo o painel — toque em Abrir painel",
                         RED)
        self.refresh_log()

    def _start_poll(self):
        self._opening = False
        if self._poll is None:
            self._poll = Clock.schedule_interval(self._poll_panel, 2)

    # v21: capturar TUDO que a SPA usa — document.cookie (XSRF),
    # UA real da WebView e storage SEM truncar token/auth (o corte
    # de 2000 podia quebrar o JSON de auth e sobrar token errado).
    _JS = ("(function(){try{var o={url:location.href,ls:{},ss:{},"
           "cookie:document.cookie||'',ua:navigator.userAgent||'',"
           "text:(document.body?document.body.innerText.slice(0,600):'')};"
           "function cap(k,v){var lk=k.toLowerCase();"
           "var n=(lk.indexOf('token')>=0||lk.indexOf('auth')>=0||"
           "lk.indexOf('jwt')>=0)?20000:500;"
           "return String(v).slice(0,n);}"
           "for(var i=0;i<localStorage.length;i++){var k=localStorage.key(i);"
           "o.ls[k]=cap(k,localStorage.getItem(k));}"
           "for(var j=0;j<sessionStorage.length;j++){"
           "var k2=sessionStorage.key(j);"
           "o.ss[k2]=cap(k2,sessionStorage.getItem(k2));}"
           "return JSON.stringify(o);}catch(e){"
           "return JSON.stringify({url:location.href});}})()")

    def _poll_panel(self, _dt):
        if self._webview is None:
            return
        # Painel aberto de verdade renova o carimbo: relogin pode
        # passar de 10 min e a vigia não pode retomar com a sessão
        # velha no meio do login dele.
        self.state.set("panel_open_at", str(int(time.time())))
        self._run_on_ui(self._read_panel)

    def _read_panel(self):
        """Thread de UI: cookies + URL + storage via JS."""
        cookies, url = {}, ""
        try:
            from jnius import autoclass
            manager = autoclass("android.webkit.CookieManager").getInstance()
            # Flush ANTES de ler e vários caminhos: cookie com
            # path=/api não aparece na leitura da raiz — era o
            # cookies=- do log mesmo logado (v20).
            manager.flush()
            # Inclui cf_clearance (liberação da Cloudflare, v22):
            # ele mora no CookieManager e semeia a WebView do
            # serviço, que tem perfil próprio.
            for path in ("/", "/api/", "/api/resellers",
                         "/#/dashboard"):
                cookies.update(parse_cookie_header(
                    manager.getCookie(cached_config(self.state)["endpoints"]["sigma_panel_url"] + path) or ""))
            cookies.update(parse_cookie_header(
                manager.getCookie(cached_config(self.state)["endpoints"]["sigma_panel_url"]) or ""))
            if self._webview is not None:
                url = str(self._webview.getUrl() or "")
        except Exception:
            pass
        done = {"v": False}

        def deliver(storage, text, js_url, js_cookie="", ua=""):
            if not done["v"]:
                done["v"] = True
                merged = {**parse_cookie_header(js_cookie), **cookies}
                Clock.schedule_once(lambda _dt: self._on_panel(
                    merged, js_url or url, storage, text, ua))

        Clock.schedule_once(lambda _dt: deliver({}, "", url), 3)
        try:
            _, _, JsValue = self._listener_classes()

            def on_js(value):
                storage, text, js_url = {}, "", url
                js_cookie, ua = "", ""
                try:
                    data = json.loads(str(value))
                    if isinstance(data, str):
                        data = json.loads(data)
                    if isinstance(data, dict):
                        storage = {**(data.get("ls") or {}),
                                   **(data.get("ss") or {})}
                        text = str(data.get("text") or "")
                        js_url = str(data.get("url") or url)
                        js_cookie = str(data.get("cookie") or "")
                        ua = str(data.get("ua") or "")
                except Exception:
                    pass
                deliver(storage, text, js_url, js_cookie, ua)

            callback = JsValue(on_js)
            # Só callbacks JS são descartáveis — nunca click/back.
            self._js_callbacks = (self._js_callbacks + [callback])[-4:]
            if self._webview is not None:
                self._webview.evaluateJavascript(self._JS, callback)
            else:
                deliver({}, "", url)
        except Exception:
            deliver({}, "", url)

    def _on_panel(self, cookies, url, storage, text, ua=""):
        if self._webview is None:
            return
        tokens = token_candidates(storage)
        self._panel_storage_keys = sorted(storage or {})
        token = token_from_storage(storage)
        # Sinal forte (Dashboard/token) decide JÁ, sem esperar a
        # identidade: rota lenta não pode segurar o fechamento.
        if self._panel_verdict(cookies, url, text, token,
                               _empty_identity(), tokens, ua):
            return
        if self._checking or not (cookies or token):
            return
        if self.panel.relogin and not self.panel.session_changed(
                cookies, token):
            # Ainda é a sessão velha: não martela a rota de
            # identidade com token recusado a cada poll.
            return
        self._checking = True
        email, password = self.email.text.strip(), self.password.text

        def check():
            sigma = SigmaClient(email=email, password=password,
                                token=token,
                                transport=self._transport())
            sigma.tokens, sigma.user_agent = tokens, ua
            sigma.import_cookies(cookies)
            try:
                identity = sigma.identity()
            except Exception:
                from entregador.session import Identity
                identity = Identity()
            identity._async = True
            Clock.schedule_once(lambda _dt: self._panel_verdict(
                cookies, url, text, token, identity, tokens, ua))

        threading.Thread(target=check, daemon=True).start()

    def _panel_verdict(self, cookies, url, text, token, identity,
                       tokens=None, ua=""):
        """True se o painel fechou (aceito)."""
        if identity is not None and getattr(identity, "_async", False):
            self._checking = False
        if self._webview is None:
            return True
        diag = (f"url={url.split('?')[0]} cookies="
                f"{','.join(sorted(cookies)) or '-'} "
                f"tokens={len(tokens or [])} "
                f"storage={','.join(getattr(self, '_panel_storage_keys', [])) or '-'}")
        if diag != getattr(self, "_last_diag", ""):
            self._last_diag = diag
            self.state.log(f"Painel: {diag}")
            self.refresh_log()
        action = self.panel.poll(url, text, cookies, token, identity,
                                 tokens=tokens, user_agent=ua)
        if action == "accept":
            self.state.save_session(self.email.text.strip(), cookies,
                                    token, tokens=tokens, user_agent=ua)
            self.state.session_renewed()
            self._close_panel()
            self.state.log("✅ Login no painel concluído — sessão salva")
            self._set_status("Sessão salva — vigiando a fila"
                             if self.running else
                             "Sessão salva — pode ligar",
                             GREEN if self.running else RED)
            self.refresh_log()
            return True
        elif action == "wrong":
            self.state.log("Painel logado em outra conta — saia e entre "
                           "com o e-mail digitado no app")
            self._set_status("Outra conta no painel — entre com seu e-mail",
                             RED)
            self.refresh_log()

    def _manual_close(self):
        result = self.panel.manual_close()
        if result == "noop":
            # Já aceito/fechado no estado, mas a TELA pode ter ficado:
            # fechar de verdade mesmo assim, sem log repetido.
            self._close_panel()
            return
        self.state.log("Botão fechar painel tocado")
        if result == "saved":
            # Sessão nova substitui a velha e a fila tenta de
            # imediato, contador de tentativas zerado.
            self.state.save_session(
                self.email.text.strip(),
                self.panel.last.get("cookies") or {},
                self.panel.last.get("token") or "",
                tokens=self.panel.last.get("tokens") or [],
                user_agent=self.panel.last.get("user_agent") or "")
            self.state.session_renewed()
            self.state.log("✅ Painel fechado por você — login novo "
                           "salvo, fila tentando de imediato")
            self._set_status("Login novo salvo — vigiando a fila"
                             if self.running else
                             "Login novo salvo — pode ligar",
                             GREEN if self.running else RED)
        elif result == "unchanged":
            self.state.log("Painel fechado sem relogar — sessão "
                           "anterior mantida")
            self._set_status("Painel fechado — sessão anterior mantida",
                             RED)
        else:
            self.state.log("Painel fechado sem sessão detectada")
            self._set_status("Painel fechado — Abrir painel pra logar", RED)
        self._close_panel()
        self.refresh_log()

    def _panel_back(self) -> bool:
        webview = self._webview
        if webview is None:
            return False
        try:
            from entregador.session import url_logged_in
            url = str(webview.getUrl() or "")
            if webview.canGoBack() and not url_logged_in(url):
                webview.goBack()
                return True
        except Exception:
            pass
        Clock.schedule_once(lambda _dt: self._manual_close())
        return True

    def _on_keyboard(self, _w, key, _s, _c, _m):
        if key in (27, 1001) and self._webview is not None:
            self._run_on_ui(lambda: self._panel_back())
            return True
        return False

    def _close_panel(self):
        self.state.set("panel_open", "0")
        if self._poll:
            self._poll.cancel()
            self._poll = None
        webview, self._webview = self._webview, None
        wrapper, self._wrapper = self._wrapper, None
        btn, self._close_btn = self._close_btn, None
        self._click_listener = self._back_listener = None
        self._js_callbacks = []
        self._opening = False
        self._checking = False
        if webview is None and wrapper is None:
            return

        def destroy():
            # Cada passo isolado: um erro não pode impedir os outros.
            # Esconder primeiro = some da tela na hora, garantido.
            for view in (wrapper, btn, webview):
                try:
                    if view is not None:
                        view.setVisibility(8)  # GONE
                except Exception:
                    pass
            for view in (wrapper, webview):
                try:
                    if view is not None:
                        parent = view.getParent()
                        if parent:
                            parent.removeView(view)
                except Exception:
                    pass
            try:
                if wrapper is not None:
                    wrapper.removeAllViews()
            except Exception:
                pass
            for fn in ("stopLoading", "destroy"):
                try:
                    if webview is not None:
                        getattr(webview, fn)()
                except Exception:
                    pass

        self._run_on_ui(destroy)
        # Segunda passada: se algo sobreviveu, sai agora.
        Clock.schedule_once(lambda _dt: self._run_on_ui(destroy), 0.6)

    # --- log ---
    def on_send_log(self, _btn):
        self._save_fields()
        typed = self.secret.text.strip()
        saved = self.state.get("secret")
        secret = log_secret(typed, saved)
        status = self.status.text
        if not secret:
            self._set_status("Preenche o código de pareamento pra "
                             "enviar o log", RED)
            return
        self._set_status("Enviando log…", SILVER)

        def send():
            # Rabo do log + estado: o coletor corta o início em
            # 16000 chars e as linhas novas sumiam (v18).
            try:
                hb = int(time.time()) - int(
                    float(self.state.get("service_heartbeat") or 0))
            except ValueError:
                hb = -1
            header = (
                f"ESTADO v{__version__} ligado={self.running} "
                f"service_enabled={self.state.get('service_enabled')} "
                f"panel_open={self.state.get('panel_open')} "
                f"needs_human={self.state.get('needs_human')} "
                f"heartbeat_ha={hb}s "
                f"sigma_base={self.state.get('sigma_base') or '-'} "
                f"notif={self.state.get_json('notif_estado', {})}")
            log_text = format_log_tail(self.state.logs(500), header)
            try:
                Lojinha(secret).send_log(__version__, status, log_text)
            except Exception as exc:
                # Digitado recusado e há salvo diferente: tenta o salvo.
                if saved and saved != secret:
                    try:
                        Lojinha(saved).send_log(__version__, status,
                                                log_text)
                    except Exception as exc2:
                        return self._log_failed(exc2)
                else:
                    return self._log_failed(exc)
            self.state.log("Log enviado pro Muse ✅")
            Clock.schedule_once(lambda _dt: (
                self._set_status("Log enviado pro Muse ✅", GREEN),
                self.refresh_log()))

        threading.Thread(target=send, daemon=True).start()

    def _log_failed(self, exc):
        message = log_failure_message(exc)
        self.state.log(message)
        Clock.schedule_once(lambda _dt: (
            self._set_status(message, RED), self.refresh_log()))

    def on_clear_log(self, btn):
        if not self._clear_armed:
            self._clear_armed = True
            btn.text = "Confirmar apagar?"
            Clock.schedule_once(lambda _dt: self._disarm(btn), 5)
            return
        self._disarm(btn)
        self.state.clear_log()
        self.refresh_log()

    def _disarm(self, btn):
        self._clear_armed = False
        btn.text = "Apagar log"


if __name__ == "__main__":
    EntregadorApp().run()
