package com.xpro.xproentregador;

import android.os.SystemClock;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;

/** v41 — gatilho Gmail: notificação do Gmail só ACORDA a vigia
 *  para conferir a fila da lojinha (modelo dual do Willian).
 *
 *  Privacidade por desenho: só o nome do pacote é conferido.
 *  O conteúdo da notificação NUNCA é lido,
 *  salvos ou logados; nenhuma credencial Gmail é usada. Quem
 *  manda continua sendo a fila, com anti-duplicação no Python.
 *
 *  Sinal pro Python sem mexer no SQLite: carimbo atômico
 *  (tmp + rename) em arquivo no filesDir. Debounce de 15s em
 *  relógio monotônico: rajada de e-mails = um despertar só.
 *  E-mail da própria entrega pode acordar uma vez; fila vazia
 *  volta ao fallback, sem loop.
 */
public class GmailWakeListener extends NotificationListenerService {
    private static final String GMAIL_PACKAGE =
            "com.google.android.gm";
    private static final long DEBOUNCE_MS = 15_000L;
    private long lastWakeElapsed = 0L;

    @Override
    public void onListenerConnected() {
        writeSignal("gmail_listener_state",
                "connected " + System.currentTimeMillis());
    }

    @Override
    public void onListenerDisconnected() {
        // Python volta pros 5s sozinho ao ver este estado:
        // sem listener provado, nada de fallback espaçado.
        writeSignal("gmail_listener_state",
                "disconnected " + System.currentTimeMillis());
    }

    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        if (sbn == null) {
            return;
        }
        // Só o pacote. Conteúdo nunca é acessado aqui.
        if (!GMAIL_PACKAGE.equals(sbn.getPackageName())) {
            return;
        }
        if (!remoteFlagEnabled()) {
            return;
        }
        long now = SystemClock.elapsedRealtime();
        synchronized (this) {
            if (lastWakeElapsed != 0L
                    && now - lastWakeElapsed < debounceMs()) {
                return;
            }
            lastWakeElapsed = now;
        }
        writeSignal("queue_wake_at",
                String.valueOf(System.currentTimeMillis()));
    }

    private String readRemoteValue(String name) {
        try {
            File file = new File(getFilesDir(), name);
            if (!file.isFile() || file.length() > 64) {
                return "";
            }
            try (FileInputStream in = new FileInputStream(file)) {
                byte[] data = new byte[(int) file.length()];
                int read = in.read(data);
                return read > 0
                        ? new String(data, 0, read,
                                StandardCharsets.UTF_8).trim()
                        : "";
            }
        } catch (Exception ignored) {
            return "";
        }
    }

    private boolean remoteFlagEnabled() {
        // v43: flag remota validada pelo Python; ausência = ligado.
        return !"0".equals(readRemoteValue("gmail_trigger_enabled"));
    }

    private long debounceMs() {
        // v43: debounce remoto validado pelo Python (0..120s);
        // arquivo ausente/inválido volta aos 15s embutidos.
        try {
            long value = Long.parseLong(
                    readRemoteValue("gmail_debounce_ms"));
            return value >= 0L && value <= 120_000L
                    ? value : DEBOUNCE_MS;
        } catch (Exception ignored) {
            return DEBOUNCE_MS;
        }
    }

    private void writeSignal(String name, String value) {
        try {
            File dir = getFilesDir();
            if (dir == null) {
                return;
            }
            File tmp = new File(dir, name + ".tmp");
            File dst = new File(dir, name);
            try (FileOutputStream out =
                         new FileOutputStream(tmp)) {
                out.write(value.getBytes(StandardCharsets.UTF_8));
                out.flush();
            }
            if (!tmp.renameTo(dst)) {
                // Rename recusado (raro): escrita direta de
                // reserva — sinal velho/parcial só gera uma
                // consulta extra da fila, nunca entrega errada.
                try (FileOutputStream out =
                             new FileOutputStream(dst)) {
                    out.write(value.getBytes(
                            StandardCharsets.UTF_8));
                    out.flush();
                }
                //noinspection ResultOfMethodCallIgnored
                tmp.delete();
            }
        } catch (Exception ignored) {
            // Gatilho é só atalho: se o sinal falhar, o polling
            // de reserva pega o pedido. Nunca derrubar o listener.
        }
    }
}
