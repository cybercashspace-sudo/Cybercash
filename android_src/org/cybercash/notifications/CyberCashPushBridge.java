package org.cybercash.notifications;

import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import com.google.firebase.FirebaseApp;
import com.google.firebase.FirebaseOptions;
import com.google.firebase.messaging.FirebaseMessaging;

public final class CyberCashPushBridge {
    private static final String PREFS = "cyber_cash_push";
    private static final String TOKEN_KEY = "fcm_token";
    private static final String CHANNEL_ID = "cyber_cash_account_updates";
    private static volatile FirebaseApp firebaseApp;
    private static volatile Context appContext;

    private CyberCashPushBridge() {}

    public static synchronized void initialize(
            String apiKey, String appId, String projectId, String senderId) {
        try {
            Context activity = org.kivy.android.PythonActivity.mActivity;
            if (activity == null) return;
            Context context = activity.getApplicationContext();
            appContext = context;
            createChannel(context);
            if (firebaseApp == null) {
                try {
                    // Prefer the default app prepared from android_res/values/firebase.xml.
                    firebaseApp = FirebaseApp.getInstance();
                } catch (IllegalStateException notConfiguredByResources) {
                    if (apiKey == null || apiKey.isEmpty() || appId == null || appId.isEmpty()
                            || projectId == null || projectId.isEmpty()
                            || senderId == null || senderId.isEmpty()) {
                        return;
                    }
                    FirebaseOptions options = new FirebaseOptions.Builder()
                            .setApiKey(apiKey)
                            .setApplicationId(appId)
                            .setProjectId(projectId)
                            .setGcmSenderId(senderId)
                            .build();
                    firebaseApp = FirebaseApp.initializeApp(context, options);
                }
            }
        } catch (Exception ignored) {
            // Firebase setup is optional until the project configuration is installed.
        }
    }

    public static void requestToken() {
        try {
            FirebaseApp app = firebaseApp;
            if (app == null) return;
            FirebaseMessaging.getInstance(app).getToken().addOnCompleteListener(task -> {
                if (!task.isSuccessful() || task.getResult() == null) return;
                Context context = appContext;
                if (context == null) return;
                SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
                prefs.edit().putString(TOKEN_KEY, task.getResult()).apply();
            });
        } catch (Exception ignored) {
        }
    }

    public static String getToken() {
        try {
            Context context = appContext;
            if (context == null) {
                Context activity = org.kivy.android.PythonActivity.mActivity;
                if (activity == null) return "";
                context = activity.getApplicationContext();
                appContext = context;
            }
            return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(TOKEN_KEY, "");
        } catch (Exception ignored) {
            return "";
        }
    }

    private static void createChannel(Context context) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null) return;
        NotificationChannel channel = manager.getNotificationChannel(CHANNEL_ID);
        if (channel == null) {
            channel = new NotificationChannel(
                    CHANNEL_ID, "CYBER CASH alerts and reminders", NotificationManager.IMPORTANCE_DEFAULT);
        } else {
            channel.setName("CYBER CASH alerts and reminders");
        }
        channel.setDescription("Account activity, wallet alerts, and app updates");
        manager.createNotificationChannel(channel);
    }
}
