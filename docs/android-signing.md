# Android APK signing and updates

The Android package remains `org.cybercash.cybercash`. Updates install over an existing app only when the signing certificate matches. The previous workflow produced debug APKs; because the original debug key is unavailable, the first APK signed with the new permanent release key requires a one-time uninstall/reinstall. Back up any local-only app data first. After that migration, keep the signing key unchanged for every update.

## Create the permanent release keystore on Windows

Use the `keytool.exe` bundled with Android Studio, or install a JDK 17. Keep the keystore outside the repository and make an encrypted offline backup.

In PowerShell, run:

```powershell
$keytool = "$env:ProgramFiles\Android\Android Studio\jbr\bin\keytool.exe"
& $keytool -genkeypair -v -keystore "$env:USERPROFILE\cybercash-release.jks" -alias cybercash-release -keyalg RSA -keysize 4096 -validity 10000
```

Choose strong passwords when prompted. Do not paste the keystore, passwords, or base64 into chat, source files, or a public issue.

## Add GitHub Actions secrets

Open the repository’s **Settings → Secrets and variables → Actions → New repository secret**. Add:

- `ANDROID_KEYSTORE_BASE64`: in PowerShell, encode the keystore and copy the result to the clipboard:
  ```powershell
  [Convert]::ToBase64String([IO.File]::ReadAllBytes("$env:USERPROFILE\cybercash-release.jks")) | Set-Clipboard
  ```
- `ANDROID_KEYSTORE_PASSWORD`: the keystore password
- `ANDROID_KEY_ALIAS`: `cybercash-release`
- `ANDROID_KEY_PASSWORD`: the key password

Keep the offline backup. Losing this key prevents future in-place updates.

After adding all four secrets, rerun **Actions → Build Android APK → Run workflow** on `codex-branded-apk-main`. The workflow will build a release APK, assign an increasing Android version code for each build, verify its signature, and publish only the signed release artifact. A missing or invalid key stops the workflow before it publishes an APK.
