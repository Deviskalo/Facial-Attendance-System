"""Kiosk camera settings: URL checks, payload checks, and merge rules."""

import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine


@pytest.fixture
def camera_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "camera.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    return tmp_path


@pytest.fixture
def camera_client(camera_db, monkeypatch):
    from backend import main

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    with TestClient(main.app) as client:
        yield client, main


def test_normalize_camera_url(camera_db):
    from backend import main

    assert (
        main._normalize_camera_url("192.168.137.138:8080")
        == "http://192.168.137.138:8080"
    )
    assert (
        main._normalize_camera_url("  http://192.168.1.50:8080/video  ")
        == "http://192.168.1.50:8080/video"
    )
    assert (
        main._normalize_camera_url("https://camera.local/stream")
        == "https://camera.local/stream"
    )
    assert main._normalize_camera_url("   ") == ""

    with pytest.raises(HTTPException) as error:
        main._normalize_camera_url("ftp://camera/stream")
    assert error.value.status_code == 400

    with pytest.raises(HTTPException):
        main._normalize_camera_url("http://")


def test_clean_kiosk_settings_payload(camera_db):
    from backend import main

    cleaned = main._clean_kiosk_settings_payload(
        {
            "camera_device": "  cam-1  ",
            "camera_resolution": "1280x720",
            "camera_fps": "24",
            "audio_enabled": "1",
            "welcome_message": "  Welcome  ",
        }
    )
    assert cleaned == {
        "camera_device": "cam-1",
        "camera_resolution": "1280x720",
        "camera_fps": 24,
        "audio_enabled": 1,
        "welcome_message": "Welcome",
    }
    assert main._clean_kiosk_settings_payload(
        {"camera_device": "   ", "welcome_message": "   "}
    ) == {"camera_device": None, "welcome_message": ""}

    invalid_payloads = [
        {"camera_device": "x" * 201},
        {"camera_resolution": "800x600"},
        {"camera_fps": "0"},
        {"camera_fps": "61"},
        {"camera_fps": "abc"},
        {"audio_enabled": "2"},
        {"welcome_message": "x" * 201},
    ]
    for payload in invalid_payloads:
        with pytest.raises(HTTPException) as error:
            main._clean_kiosk_settings_payload(payload)
        assert error.value.status_code == 400

    with pytest.raises(HTTPException):
        main._clean_kiosk_settings_payload(["not", "a", "dict"])


def test_kiosk_settings_apply_only_after_admin_save(camera_client):
    client, main = camera_client
    db.set_setting("camera_source", "url")
    db.set_setting("camera_url", "http://192.168.137.138:8080")
    kiosk = db.create_kiosk("Main Entrance", "Gate A", "device-main")

    assert db.get_kiosk_settings(kiosk["id"])["is_configured"] == 0
    db.upsert_kiosk_settings(
        kiosk["id"],
        camera_device="cam-old",
        camera_resolution="1920x1080",
        camera_fps=15,
        audio_enabled=1,
        welcome_message="Old text",
    )
    merged = main._kiosk_camera_settings(kiosk["id"])
    assert merged["camera_source"] == "url"
    assert merged["camera_url"] == "http://192.168.137.138:8080"
    assert merged["camera_device_id"] == ""
    assert merged["camera_resolution"] == "1280x720"
    assert merged["camera_fps"] is None
    assert merged["audio_enabled"] is None
    assert merged["welcome_message"] == ""

    response = client.patch(
        f"/api/kiosks/{kiosk['id']}/settings",
        json={
            "camera_device": "cam-new",
            "camera_resolution": "1920x1080",
            "camera_fps": 20,
            "audio_enabled": 0,
            "welcome_message": "Welcome to class",
        },
    )
    assert response.status_code == 200
    assert db.get_kiosk_settings(kiosk["id"])["is_configured"] == 1

    runtime = client.get(f"/api/kiosks/{kiosk['id']}/runtime-settings")
    assert runtime.status_code == 200
    data = runtime.json()
    assert data["camera_source"] == "url"
    assert data["camera_url"] == "http://192.168.137.138:8080"
    assert data["camera_device_id"] == "cam-new"
    assert data["camera_resolution"] == "1920x1080"
    assert data["camera_fps"] == 20
    assert data["audio_enabled"] == 0
    assert data["welcome_message"] == "Welcome to class"


def test_save_settings_normalizes_camera_url(camera_client):
    client, _ = camera_client

    response = client.post(
        "/api/settings",
        json={
            "camera_enabled": "true",
            "camera_source": "url",
            "camera_url": " 192.168.137.138:8080 ",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["camera_source"] == "url"
    assert data["camera_url"] == "http://192.168.137.138:8080"
    assert db.get_setting("camera_url") == "http://192.168.137.138:8080"

    bad = client.post(
        "/api/settings",
        json={"camera_source": "url", "camera_url": "ftp://camera/stream"},
    )
    assert bad.status_code == 400
    assert "valid http:// or https://" in bad.json()["detail"]

    missing = client.post(
        "/api/settings",
        json={"camera_source": "url", "camera_url": ""},
    )
    assert missing.status_code == 400
    assert db.get_setting("camera_url") == "http://192.168.137.138:8080"


def test_init_db_marks_existing_configured_kiosk_rows(tmp_path, monkeypatch):
    old_db = tmp_path / "old-kiosks.db"
    monkeypatch.setattr(db, "DB_PATH", str(old_db))
    with sqlite3.connect(old_db) as connection:
        connection.executescript(
            """
            CREATE TABLE kiosk_settings (
                kiosk_id INTEGER PRIMARY KEY,
                camera_device TEXT,
                camera_resolution TEXT DEFAULT '640x480',
                camera_fps INTEGER DEFAULT 30,
                audio_enabled INTEGER NOT NULL DEFAULT 0,
                welcome_message TEXT
            );
            INSERT INTO kiosk_settings (
                kiosk_id, camera_device, camera_resolution,
                camera_fps, audio_enabled, welcome_message
            )
            VALUES
                (1, 'cam-1', '640x480', 30, 0, ''),
                (2, NULL, '640x480', 30, 0, NULL);
            """
        )

    db.init_db()

    with sqlite3.connect(old_db) as connection:
        rows = connection.execute(
            "SELECT kiosk_id, is_configured FROM kiosk_settings ORDER BY kiosk_id"
        ).fetchall()
    assert rows == [(1, 1), (2, 0)]
