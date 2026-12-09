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

    private CyberCashPushBridge() {}

    public static synchronized void initialize(
            String apiKey, String appId, String projectId, String senderId) {
        try {
            Context context = org.kivy.android.PythonActivity.mActivity.getApplicationContext();
            if (apiKey == null || apiKey.isEmpty() || appId == null || appId.isEmpty()
                    || projectId == null || projectId.isEmpty() || senderId == null || senderId.isEmpty()) {
                return;
            }
            if (firebaseApp == null) {
                for (FirebaseApp existing : FirebaseApp.getApps(context)) {
                    if ("cyber_cash".equals(existing.getName())) {
                        firebaseApp = existing;
                        break;
                    }
                }
                if (firebaseApp == null) {
                    FirebaseOptions options = new FirebaseOptions.Builder()
                            .setApiKey(apiKey)
                            .setApplicationId(appId)
                            .setProjectId(projectId)
                            .setGcmSenderId(senderId)
                            .build();
                    firebaseApp = FirebaseApp.initializeApp(context, options, "cyber_cash");
                }
            }
            createChannel(context);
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
                Context context = org.kivy.android.PythonActivity.mActivity.getApplicationContext();
                SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
                prefs.edit().putString(TOKEN_KEY, task.getResult()).apply();
            });
        } catch (Exception ignored) {
        }
    }

    public static String getToken() {
        try {
            Context context = org.kivy.android.PythonActivity.mActivity.getApplicationContext();
            return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(TOKEN_KEY, "");
        } catch (Exception ignored) {
            return "";
        }
    }

    private static void createChannel(Context context) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager manager = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (manager == null || manager.getNotificationChannel(CHANNEL_ID) != null) return;
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID, "CYBER CASH account updates", NotificationManager.IMPORTANCE_DEFAULT);
        channel.setDescription("Important account and wallet reminders");
        manager.createNotificationChannel(channel);
    }
}
