# Closed-app Android reminders (Firebase Cloud Messaging)

The notification bell keeps the authenticated in-app feed. FCM adds a generic Android system alert when a new feed notification is created, including while Cyber Cash is in the background or closed. The lock-screen text never contains amounts, names, OTPs, or transaction references; sign in and open Notifications to see details.

## One-time Firebase setup

1. In Firebase Console, create a project and add an **Android app** with package name `org.cybercash.cybercash`.
2. Download that Android app's `google-services.json`. This is client configuration, not a server credential. It must match the package exactly.
3. Base64-encode the file locally and add it to GitHub repository Actions secrets as `CYBERCASH_GOOGLE_SERVICES_JSON_B64`. Do not commit the JSON. Example PowerShell:
   ```powershell
   [Convert]::ToBase64String([IO.File]::ReadAllBytes(".\google-services.json")) | Set-Clipboard
   ```
   Paste the clipboard value directly into the GitHub secret; do not send it in chat.
4. In Google Cloud Console for this Firebase project, create a dedicated service account with permission to send Firebase Cloud Messaging messages. Download its JSON key, then add the **entire JSON** to Render's backend environment as `FCM_SERVICE_ACCOUNT_JSON`. Keep it server-side only; never put it in the APK, Git, or chat.
5. Rebuild/install the APK from GitHub Actions. Sign in, allow Android notifications when asked, and open the Notifications screen once to register the device token. Later token refreshes are picked up on the next authenticated notification sync.
6. Sign in after installing the configured APK and allow Android notifications when prompted. The app registers the device token after login; the in-app feed remains available under Notifications. Send a test reminder from an app action that creates a saved notification. It should appear as a generic Cyber Cash system notification; the full details remain in the signed-in app feed.

The APK workflow converts the supplied Firebase client configuration into Android resources, so Android can initialize FCM even when the Kivy process is closed. The backend starts its retrying push outbox worker only when the Render service account secret is configured. Without Firebase setup, normal app notifications and email/OTP flows continue unchanged.
