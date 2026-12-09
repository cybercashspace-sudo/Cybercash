"""Small, duplicate-safe Android notification bridge for live account updates."""
from __future__ import annotations

import hashlib

try:
    from kivy.utils import platform as kivy_platform
except Exception:  # pragma: no cover - desktop tooling
    kivy_platform = ""


def show_device_notification(notification_key: str, *, title: str, message: str) -> bool:
    """Post a privacy-safe local Android notification; return False when unsupported."""
    if str(kivy_platform or "").strip().lower() != "android":
        return False
    try:
        from jnius import autoclass

        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        BuildVersion = autoclass("android.os.Build$VERSION")
        Context = autoclass("android.content.Context")
        Notification = autoclass("android.app.Notification")
        NotificationManager = autoclass("android.app.NotificationManager")
        activity = PythonActivity.mActivity
        context = activity.getApplicationContext()
        sdk = int(BuildVersion.SDK_INT)
        if sdk >= 33 and int(activity.checkSelfPermission("android.permission.POST_NOTIFICATIONS")) != 0:
            return False

        channel_id = "cyber_cash_account_updates"
        manager = context.getSystemService(Context.NOTIFICATION_SERVICE)
        if sdk >= 26:
            NotificationChannel = autoclass("android.app.NotificationChannel")
            channel = NotificationChannel(
                channel_id,
                "CYBER CASH account updates",
                NotificationManager.IMPORTANCE_DEFAULT,
            )
            channel.setDescription("Important wallet and account activity")
            manager.createNotificationChannel(channel)
            builder = Notification.Builder(context, channel_id)
        else:
            builder = Notification.Builder(context)
            builder.setPriority(0)

        digest = hashlib.sha256(str(notification_key or "notification").encode("utf-8")).digest()
        notification_id = int.from_bytes(digest[:4], "big") & 0x7FFFFFFF
        builder.setSmallIcon(17301642)  # Android system info icon; always present in the platform.
        builder.setContentTitle("CYBER CASH")
        builder.setContentText(str(message or "You have a new account update.")[:120])
        BigTextStyle = autoclass("android.app.Notification$BigTextStyle")
        builder.setStyle(BigTextStyle().bigText(str(message or "You have a new account update.")[:240]))
        builder.setAutoCancel(True)
        builder.setCategory("msg")

        Intent = autoclass("android.content.Intent")
        PendingIntent = autoclass("android.app.PendingIntent")
        intent = Intent(activity, activity.getClass())
        flags = 0x08000000  # FLAG_UPDATE_CURRENT
        if sdk >= 23:
            flags |= 0x04000000  # FLAG_IMMUTABLE
        pending_intent = PendingIntent.getActivity(activity, notification_id, intent, flags)
        builder.setContentIntent(pending_intent)
        manager.notify(notification_id, builder.build())
        return True
    except Exception:
        return False
