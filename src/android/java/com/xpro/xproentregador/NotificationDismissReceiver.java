package com.xpro.xproentregador;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

/**
 * Android 14+ deixa o usuário deslizar/dispensar a notificação
 * de serviço foreground. Relato do Willian (2026-12-14): ao
 * fechar na barra, o Entregador desligava. Dispensar NÃO pode
 * matar o vigia: este receiver recebe o deleteIntent e recoloca
 * a notificação na hora; o heartbeat do serviço confere a cada
 * 5s e recoloca também se algo escapar.
 */
public class NotificationDismissReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        Log.i("XProEntregador",
                "notificacao dispensada - recolocando, vigia segue");
        EntregadorServiceBase.repostNotification(context);
    }
}
