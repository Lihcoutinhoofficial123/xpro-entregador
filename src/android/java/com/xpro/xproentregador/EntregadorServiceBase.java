package com.xpro.xproentregador;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Bundle;
import android.util.Log;

import org.kivy.android.PythonActivity;
import org.kivy.android.PythonService;

/**
 * Serviço foreground do Entregador (v17).
 *
 * Por que não usar o doStartForeground do python-for-android:
 * 1) ele cria o canal com IMPORTANCE_NONE — a notificação nunca
 *    aparece na barra (foi o que o Willian viu na v15/v16);
 * 2) ele chama startForeground(id, notification) sem o tipo — com
 *    targetSdk 34 no Android 14+ isso lança
 *    MissingForegroundServiceTypeException e o processo do serviço
 *    morre logo depois de ligar ("falha contínua", sem notificação).
 *
 * Aqui: canal IMPORTANCE_LOW (visível, sem som), notificação
 * persistente e startForeground com FOREGROUND_SERVICE_TYPE_DATA_SYNC,
 * casando com android:foregroundServiceType="dataSync" no manifesto.
 */
public class EntregadorServiceBase extends PythonService {

    private static final String TAG = "XProEntregador";
    private static final String CHANNEL_ID = "xpro_entregador_vigia";
    private static int serviceId = 0;
    private static String lastTitle = "XPRO Entregador";
    private static String lastText =
            "Vigiando a fila — entrega automática";

    /** Recoloca a notificação dispensada (deleteIntent). */
    public static void repostNotification(Context context) {
        updateNotification(context, lastTitle, lastText);
    }

    private static PendingIntent deleteIntent(Context context) {
        Intent dismiss = new Intent(context,
                NotificationDismissReceiver.class);
        dismiss.setAction("com.xpro.xproentregador.NOTIF_DISMISSED");
        return PendingIntent.getBroadcast(
                context, 1, dismiss,
                PendingIntent.FLAG_IMMUTABLE
                        | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    /**
     * Atualiza a notificação persistente (erro/sucesso) sem trocar
     * o id: a barra mostra o motivo simples quando a entrega falha,
     * não só o log (ordem do Willian, 2026-12-14).
     */
    public static void updateNotification(Context context,
                                          String title, String text) {
        lastTitle = title;
        lastText = text;
        try {
            NotificationManager manager = (NotificationManager)
                    context.getSystemService(
                            Context.NOTIFICATION_SERVICE);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                NotificationChannel channel = new NotificationChannel(
                        CHANNEL_ID, "Vigia de entregas",
                        NotificationManager.IMPORTANCE_LOW);
                channel.setShowBadge(false);
                manager.createNotificationChannel(channel);
            }
            Intent openApp = new Intent(context, PythonActivity.class);
            openApp.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP
                    | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            PendingIntent pIntent = PendingIntent.getActivity(
                    context, 0, openApp,
                    PendingIntent.FLAG_IMMUTABLE
                            | PendingIntent.FLAG_UPDATE_CURRENT);
            int smallIconId = context.getApplicationInfo().icon;
            int resId = context.getResources().getIdentifier(
                    "icon", "mipmap", context.getPackageName());
            if (resId != 0) {
                smallIconId = resId;
            }
            Notification.Builder builder = Build.VERSION.SDK_INT
                    >= Build.VERSION_CODES.O
                    ? new Notification.Builder(context, CHANNEL_ID)
                    : new Notification.Builder(context);
            Notification notification = builder
                    .setContentTitle(title)
                    .setContentText(text)
                    .setStyle(new Notification.BigTextStyle()
                            .bigText(text))
                    .setContentIntent(pIntent)
                    .setSmallIcon(smallIconId)
                    .setOngoing(true)
                    .setAutoCancel(false)
                    .setDeleteIntent(deleteIntent(context))
                    .setCategory(Notification.CATEGORY_SERVICE)
                    .build();
            notification.flags |= Notification.FLAG_NO_CLEAR
                    | Notification.FLAG_ONGOING_EVENT;
            manager.notify(serviceId, notification);
        } catch (Exception e) {
            Log.e(TAG, "updateNotification falhou: " + e, e);
        }
    }

    @Override
    protected void doStartForeground(Bundle extras) {
        String contentTitle = extras.getString("contentTitle");
        String contentText = extras.getString("contentText");
        if (contentTitle == null || contentTitle.isEmpty()) {
            contentTitle = "XPRO Entregador";
        }
        if (contentText == null || contentText.isEmpty()) {
            contentText = "Vigiando a fila — entrega automática";
        }
        Context context = getApplicationContext();

        NotificationManager manager = (NotificationManager)
                getSystemService(Context.NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID, "Vigia de entregas",
                    NotificationManager.IMPORTANCE_LOW);
            channel.setDescription(
                    "Mostra que o Entregador está vigiando a fila");
            channel.setShowBadge(false);
            manager.createNotificationChannel(channel);
        }

        Intent openApp = new Intent(context, PythonActivity.class);
        openApp.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP
                | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pIntent = PendingIntent.getActivity(
                context, 0, openApp,
                PendingIntent.FLAG_IMMUTABLE
                        | PendingIntent.FLAG_UPDATE_CURRENT);

        int smallIconId = context.getApplicationInfo().icon;
        int resId = getResources().getIdentifier(
                "icon", "mipmap", getPackageName());
        if (resId != 0) {
            smallIconId = resId;
        }

        Notification.Builder builder = Build.VERSION.SDK_INT
                >= Build.VERSION_CODES.O
                ? new Notification.Builder(context, CHANNEL_ID)
                : new Notification.Builder(context);
        Notification notification = builder
                .setContentTitle(contentTitle)
                .setContentText(contentText)
                .setContentIntent(pIntent)
                .setSmallIcon(smallIconId)
                .setOngoing(true)
                .setAutoCancel(false)
                .setDeleteIntent(deleteIntent(context))
                .setCategory(Notification.CATEGORY_SERVICE)
                .build();
        notification.flags |= Notification.FLAG_NO_CLEAR
                | Notification.FLAG_ONGOING_EVENT;
        lastTitle = contentTitle;
        lastText = contentText;

        serviceId = getServiceId();
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(getServiceId(), notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            } else {
                startForeground(getServiceId(), notification);
            }
            Log.i(TAG, "startForeground dataSync OK, notificacao ativa");
        } catch (Exception e) {
            // Nunca morrer calado: logcat guarda o motivo exato e a
            // tela acusa pela prova (batimento + notificação ativa).
            Log.e(TAG, "startForeground falhou: " + e, e);
            throw e;
        }
    }
}
