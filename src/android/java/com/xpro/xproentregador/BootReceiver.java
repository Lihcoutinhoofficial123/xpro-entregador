package com.xpro.xproentregador;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

import java.io.File;

/** Religa a vigia ao ligar o aparelho / após atualizar o app,
 *  só se o Willian deixou o Entregador ligado (arquivo-flag). */
public class BootReceiver extends BroadcastReceiver {
    private boolean flagExists(File dir) {
        if (dir == null) {
            return false;
        }
        if (new File(dir, "entregador_enabled").exists()) {
            return true;
        }
        File[] subs = dir.listFiles();
        if (subs != null) {
            for (File sub : subs) {
                if (sub.isDirectory()
                        && new File(sub, "entregador_enabled").exists()) {
                    return true;
                }
            }
        }
        return false;
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        String action = intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            return;
        }
        if (!flagExists(context.getFilesDir())) {
            return;
        }
        // Intent completa do p4a (extras obrigatorios); intent vazia
        // quebrava o PythonService com NullPointerException.
        Intent service = ServiceEntregador.getDefaultIntent(
                context, "icon", "XPRO Entregador",
                "Vigiando a fila — entrega automática", "");
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            context.startForegroundService(service);
        } else {
            context.startService(service);
        }
    }
}
