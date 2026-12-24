from pathlib import Path
import threading

import storage


def test_concurrent_atomic_writes_use_unique_temp_files(tmp_path, monkeypatch):
    target = tmp_path / "session.json"
    payloads = [bytes([index]) * 2048 for index in range(1, 9)]
    writers = [
        threading.Thread(target=storage._atomic_write, args=(str(target), payload))
        for payload in payloads
    ]

    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join(timeout=3)

    assert all(not writer.is_alive() for writer in writers)
    assert target.read_bytes() in payloads
    assert list(Path(tmp_path).glob("session.json.*.tmp")) == []


def test_auth_clear_keeps_remembered_number_and_preference(monkeypatch):
    data = {
        "access_token": "private-token",
        "refresh_token": "private-refresh",
        "user": {"id": 42},
        "expires_at": 123.0,
        "remember_me_enabled": True,
        "remember_me": {"momo": "0241234567", "first_name": "Ama"},
        "pin": "1234",
    }
    monkeypatch.setattr(storage, "_read_secure_data", lambda: dict(data))

    def write(updated):
        data.clear()
        data.update(updated)
        return True

    monkeypatch.setattr(storage, "_write_secure_data", write)

    assert storage.clear_auth_data() is True
    assert not {"access_token", "refresh_token", "user", "expires_at", "pin"} & data.keys()
    assert data["remember_me_enabled"] is True
    assert data["remember_me"]["momo"] == "0241234567"
