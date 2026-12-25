package org.cybercash.security;

import android.app.Activity;
import android.content.Context;
import android.hardware.fingerprint.FingerprintManager;
import android.os.Build;
import android.os.CancellationSignal;
import android.os.Handler;
import android.os.Looper;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyPermanentlyInvalidatedException;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** AES-GCM vault. Every encrypt/decrypt requires a fingerprint scan. */
public final class CyberCashFingerprintBridge {
    private static final String KEY_ALIAS = "org.cybercash.biometric.pin.aes.v1";
    private static final Object LOCK = new Object();
    private static CancellationSignal cancellation;

    public interface ResultCallback {
        void onResult(String status, String value);
    }

    private CyberCashFingerprintBridge() {}

    private static Activity activity() {
        return org.kivy.android.PythonActivity.mActivity;
    }

    private static FingerprintManager manager() {
        Activity current = activity();
        if (current == null || Build.VERSION.SDK_INT < 23) return null;
        return (FingerprintManager) current.getSystemService(Context.FINGERPRINT_SERVICE);
    }

    public static boolean isAvailable() {
        try {
            FingerprintManager current = manager();
            return current != null && current.isHardwareDetected() && current.hasEnrolledFingerprints();
        } catch (Exception unavailable) {
            return false;
        }
    }

    /** Check persisted enrollment without showing an authentication prompt or reading the PIN. */
    public static boolean isCredentialAvailable(String sealed) {
        if (!isAvailable() || sealed == null || sealed.isEmpty()) return false;
        try {
            byte[] envelope = Base64.decode(sealed, Base64.NO_WRAP);
            if (envelope.length < 29 || envelope.length > 8192) return false;
            ByteBuffer buffer = ByteBuffer.wrap(envelope);
            int ivLength = buffer.get() & 0xff;
            if (ivLength != 12 || buffer.remaining() <= ivLength + 16) return false;
            byte[] iv = new byte[ivLength];
            buffer.get(iv);
            KeyStore store = openKeyStore();
            if (!store.containsAlias(KEY_ALIAS)) return false;
            SecretKey key = (SecretKey) store.getKey(KEY_ALIAS, null);
            if (key == null) return false;
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(128, iv));
            return true;
        } catch (KeyPermanentlyInvalidatedException invalidated) {
            return false;
        } catch (Exception unavailable) {
            return false;
        }
    }

    private static KeyStore openKeyStore() throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        return store;
    }

    private static SecretKey getOrCreateKey() throws Exception {
        KeyStore store = openKeyStore();
        if (store.containsAlias(KEY_ALIAS)) {
            try {
                SecretKey existing = (SecretKey) store.getKey(KEY_ALIAS, null);
                if (existing != null) {
                    Cipher probe = Cipher.getInstance("AES/GCM/NoPadding");
                    probe.init(Cipher.ENCRYPT_MODE, existing);
                    return existing;
                }
                store.deleteEntry(KEY_ALIAS);
            } catch (KeyPermanentlyInvalidatedException invalidated) {
                // Biometric enrollment changed; replace the unusable key only during fresh enrollment.
                store.deleteEntry(KEY_ALIAS);
            }
        }
        if (!store.containsAlias(KEY_ALIAS)) {
            KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
            KeyGenParameterSpec.Builder builder = new KeyGenParameterSpec.Builder(
                    KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setRandomizedEncryptionRequired(true)
                    .setUserAuthenticationRequired(true)
                    .setInvalidatedByBiometricEnrollment(true);
            if (Build.VERSION.SDK_INT >= 30) {
                builder.setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG);
            } else {
                builder.setUserAuthenticationValidityDurationSeconds(-1);
            }
            KeyGenParameterSpec spec = builder.build();
            generator.init(spec);
            generator.generateKey();
            store = openKeyStore();
        }
        return (SecretKey) store.getKey(KEY_ALIAS, null);
    }

    public static boolean deleteKey() {
        try {
            KeyStore store = openKeyStore();
            if (store.containsAlias(KEY_ALIAS)) store.deleteEntry(KEY_ALIAS);
            return !store.containsAlias(KEY_ALIAS);
        } catch (Exception ignored) {
            // Deleting a local credential must not expose its contents.
            return false;
        }
    }

    public static void encryptPayload(String payload, ResultCallback callback) {
        runAuthenticatedOperation(true, payload, callback);
    }

    public static void decryptPayload(String sealed, ResultCallback callback) {
        runAuthenticatedOperation(false, sealed, callback);
    }

    private static void runAuthenticatedOperation(final boolean encrypt, final String input,
                                                  final ResultCallback callback) {
        if (callback == null) return;
        new Handler(Looper.getMainLooper()).post(() -> beginOperation(encrypt, input, callback));
    }

    private static void beginOperation(final boolean encrypt, final String input,
                                       final ResultCallback callback) {
        if (!isAvailable() || input == null || input.isEmpty() || input.length() > 8192) {
            callback.onResult("unavailable", "");
            return;
        }

        final CancellationSignal signal = new CancellationSignal();
        final AtomicBoolean completed = new AtomicBoolean(false);
        final byte[] decryptBytes;
        try {
            synchronized (LOCK) {
                if (cancellation != null) {
                    callback.onResult("busy", "");
                    return;
                }
                cancellation = signal;
            }

            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            if (encrypt) {
                decryptBytes = null;
                cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey());
            } else {
                byte[] envelope = Base64.decode(input, Base64.NO_WRAP);
                if (envelope.length < 29 || envelope.length > 8192) {
                    finish(callback, completed, signal, "corrupt", "");
                    return;
                }
                ByteBuffer buffer = ByteBuffer.wrap(envelope);
                int ivLength = buffer.get() & 0xff;
                if (ivLength != 12 || buffer.remaining() <= ivLength + 16) {
                    finish(callback, completed, signal, "corrupt", "");
                    return;
                }
                byte[] iv = new byte[ivLength];
                buffer.get(iv);
                decryptBytes = new byte[buffer.remaining()];
                buffer.get(decryptBytes);
                KeyStore store = openKeyStore();
                if (!store.containsAlias(KEY_ALIAS)) {
                    finish(callback, completed, signal, "key_invalid", "");
                    return;
                }
                SecretKey existingKey = (SecretKey) store.getKey(KEY_ALIAS, null);
                if (existingKey == null) {
                    finish(callback, completed, signal, "key_invalid", "");
                    return;
                }
                cipher.init(Cipher.DECRYPT_MODE, existingKey, new GCMParameterSpec(128, iv));
            }

            FingerprintManager current = manager();
            current.authenticate(new FingerprintManager.CryptoObject(cipher), signal, 0,
                    new FingerprintManager.AuthenticationCallback() {
                        @Override
                        public void onAuthenticationSucceeded(FingerprintManager.AuthenticationResult result) {
                            try {
                                Cipher authenticated = result.getCryptoObject().getCipher();
                                String output;
                                if (encrypt) {
                                    byte[] iv = authenticated.getIV();
                                    byte[] ciphertext = authenticated.doFinal(input.getBytes(StandardCharsets.UTF_8));
                                    ByteBuffer envelope = ByteBuffer.allocate(1 + iv.length + ciphertext.length);
                                    envelope.put((byte) iv.length).put(iv).put(ciphertext);
                                    output = Base64.encodeToString(envelope.array(), Base64.NO_WRAP);
                                } else {
                                    output = new String(authenticated.doFinal(decryptBytes), StandardCharsets.UTF_8);
                                }
                                finish(callback, completed, signal, "success", output);
                            } catch (Exception failed) {
                                finish(callback, completed, signal, "failed", "");
                            }
                        }

                        @Override
                        public void onAuthenticationError(int errorCode, CharSequence errorText) {
                            String status = (errorCode == 5 || errorCode == 10) ? "cancelled" : "failed";
                            finish(callback, completed, signal, status, "");
                        }

                        @Override
                        public void onAuthenticationFailed() {
                            // Keep the system prompt open for another scan.
                        }
                    }, new Handler(Looper.getMainLooper()));
        } catch (android.security.keystore.KeyPermanentlyInvalidatedException invalidated) {
            finish(callback, completed, signal, "key_invalid", "");
        } catch (SecurityException denied) {
            finish(callback, completed, signal, "unavailable", "");
        } catch (Exception failed) {
            finish(callback, completed, signal, "failed", "");
        }
    }

    private static void finish(ResultCallback callback, AtomicBoolean completed,
                               CancellationSignal signal, String status, String value) {
        if (!completed.compareAndSet(false, true)) return;
        synchronized (LOCK) {
            if (cancellation == signal) cancellation = null;
        }
        callback.onResult(status, value);
    }
}
