"""Kiosk pairing: socket and heartbeat access control.

These tests need the application packages (fastapi, starlette, numpy, cv2).
The InsightFace model is not downloaded or loaded by these code paths.
"""

import hashlib
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine

GOOD_TOKEN = "good-token"


@pytest.fixture
def kiosk_client(tmp_path, monkeypatch):
    """A test client with a temporary database and one paired kiosk."""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "pairing.db"))
    monkeypatch.setattr(
        face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy"
    )
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )

    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    kiosk = db.create_kiosk("Main Door", "Building A", "pairing-device-1")
    db.set_kiosk_token(kiosk["id"], hashlib.sha256(GOOD_TOKEN.encode()).hexdigest())

    # Import after the path patches, because the app prepares the match cache
    # and the database when the module loads.
    from backend.main import app

    with TestClient(app) as client:
        yield client, kiosk


def test_paired_kiosk_opens_socket(kiosk_client):
    client, kiosk = kiosk_client
    with client.websocket_connect(f"/ws/kiosk/{kiosk['id']}") as ws:
        ws.send_json({"type": "auth", "token": GOOD_TOKEN})
        assert ws.receive_json() == {"type": "auth", "ok": True}


def test_bad_token_is_rejected(kiosk_client):
    client, kiosk = kiosk_client
    with client.websocket_connect(f"/ws/kiosk/{kiosk['id']}") as ws:
        ws.send_json({"type": "auth", "token": "wrong-token"})
        assert ws.receive_json() == {"type": "auth", "ok": False}
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1008


def test_heartbeat_needs_a_token_or_admin(kiosk_client):
    client, kiosk = kiosk_client
    path = f"/api/kiosks/{kiosk['id']}/heartbeat"

    assert client.post(path).status_code == 401
    assert client.post(path, headers={"Authorization": "Bearer wrong"}).status_code == 401

    response = client.post(path, headers={"Authorization": f"Bearer {GOOD_TOKEN}"})
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
