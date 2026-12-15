"""Mobile account profile, password change, classes, and Android app release."""

import json
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine
from backend.auth import hash_password
from backend.mobile_auth import issue_access_token


@pytest.fixture
def account(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "mobile-profile.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(face_engine, "EMBEDDING_IDS_PATH", tmp_path / "ids.json")
    monkeypatch.setenv("MOBILE_API_ALLOW_HTTP", "1")
    monkeypatch.delenv("MOBILE_APK_URL", raising=False)

    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    user = db.create_mobile_user(
        "profile.user",
        "Profile User",
        hash_password("initial-password-123"),
        "operator",
    )
    token, _ = issue_access_token(user["id"])

    from backend import main

    with TestClient(main.app) as client:
        yield {"client": client, "main": main, "token": token, "user": user}


def _headers(token):
    return {"Authorization": f"Bearer {token}"}


def test_display_name_change_is_saved_and_validated(account):
    client = account["client"]
    token = account["token"]

    response = client.patch(
        "/api/v1/mobile/me",
        headers=_headers(token),
        json={"display_name": "  New   Kiosk Name  "},
    )
    assert response.status_code == 200
    assert response.json()["display_name"] == "New Kiosk Name"
    assert client.get("/api/v1/mobile/me", headers=_headers(token)).json()[
        "display_name"
    ] == "New Kiosk Name"

    assert (
        client.patch(
            "/api/v1/mobile/me", headers=_headers(token), json={"display_name": "  "}
        ).status_code
        == 400
    )
    assert (
        client.patch(
            "/api/v1/mobile/me",
            headers=_headers(token),
            json={"display_name": "x" * 101},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            "/api/v1/mobile/me", json={"display_name": "No Token"}
        ).status_code
        == 401
    )


def test_password_change_revokes_old_token_and_returns_a_new_one(account):
    client = account["client"]
    token = account["token"]

    def change(current, new):
        return client.post(
            "/api/v1/mobile/me/password",
            headers=_headers(token),
            json={"current_password": current, "new_password": new},
        )

    assert change("wrong-password-000", "a-new-password-456").status_code == 400
    assert change("initial-password-123", "short").status_code == 400
    assert change("initial-password-123", "initial-password-123").status_code == 400

    response = change("initial-password-123", "a-new-password-456")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["access_token"]

    assert client.get("/api/v1/mobile/me", headers=_headers(token)).status_code == 401
    assert (
        client.get(
            "/api/v1/mobile/me", headers=_headers(body["access_token"])
        ).status_code
        == 200
    )

    stored = db.get_mobile_user_by_username("profile.user")
    assert db.get_mobile_user(stored["id"])["password_hash"] != "initial-password-123"


def test_classes_endpoint_lists_school_classes(account):
    client = account["client"]
    token = account["token"]
    db.create_class("Form 2")

    assert client.get("/api/v1/mobile/classes").status_code == 401
    response = client.get("/api/v1/mobile/classes", headers=_headers(token))
    assert response.status_code == 200
    assert any(item["name"] == "Form 2" for item in response.json()["items"])


def test_mobile_app_release_uses_the_file_and_env_override(account, tmp_path, monkeypatch):
    client = account["client"]
    main = account["main"]
    release_file = tmp_path / "latest-build.json"
    monkeypatch.setattr(main, "MOBILE_RELEASE_PATH", release_file)

    missing = client.get("/api/v1/mobile/app").json()
    assert missing["available"] is False
    assert missing["download_url"] is None

    release_file.write_text(
        json.dumps(
            {
                "download_url": "https://expo.dev/artifacts/eas/from-file.apk",
                "build_id": "build-1",
                "built_at": "2026-12-15T10:00:00Z",
                "notes": "Preview build",
            }
        ),
        encoding="utf-8",
    )
    from_file = client.get("/api/v1/mobile/app").json()
    assert from_file["available"] is True
    assert from_file["download_url"] == "https://expo.dev/artifacts/eas/from-file.apk"
    assert from_file["build_id"] == "build-1"
    assert from_file["notes"] == "Preview build"

    monkeypatch.setenv("MOBILE_APK_URL", "https://expo.dev/artifacts/eas/from-env.apk")
    from_env = client.get("/api/v1/mobile/app").json()
    assert from_env["download_url"] == "https://expo.dev/artifacts/eas/from-env.apk"

    monkeypatch.setenv("MOBILE_APK_URL", "http://insecure.example/app.apk")
    assert client.get("/api/v1/mobile/app").json()["available"] is False


def test_download_page_offers_the_android_apk(account):
    client = account["client"]

    page = client.get("/download")
    assert page.status_code == 200
    assert "mobile-app-download" in page.text
    assert "/static/js/LatestMobileApp.js" in page.text
    assert client.get("/static/js/LatestMobileApp.js").status_code == 200
