import base64

import storage


def test_biometric_storage_accepts_only_encrypted_envelope(monkeypatch):
    data = {}
    writes = []

    def read_data():
        return dict(data)

    def write_data(value):
        data.clear()
        data.update(value)
        writes.append(dict(value))
        return True

    monkeypatch.setattr(storage, "_read_secure_data", read_data)
    monkeypatch.setattr(storage, "_write_secure_data", write_data)

    assert storage.save_biometric_pin_blob("1234") is False
    assert data == {}

    envelope = b"\x0c" + (b"i" * 12) + (b"ciphertext-and-gcm-tag" * 2)
    sealed = base64.b64encode(envelope).decode("ascii")
    assert storage.save_biometric_pin_blob(sealed) is True
    assert storage.get_biometric_pin_blob() == sealed
    assert "pin" not in data
    assert "remember_me" not in data

    assert storage.clear_biometric_pin_blob() is True
    assert storage.get_biometric_pin_blob() == ""
    assert "biometric_pin_blob" not in data
    assert len(writes) == 2
