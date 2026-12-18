"""Self-service portals for teachers and students."""

import io
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine
from backend.mobile_auth import hash_password


@pytest.fixture
def portals_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "portals.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    return tmp_path


@pytest.fixture
def portals_client(portals_env, monkeypatch):
    from backend import main, auth, config

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    monkeypatch.setattr(config, "MATERIALS_DIR", portals_env / "materials")
    (portals_env / "materials").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "MATERIALS_DIR", portals_env / "materials")
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    with TestClient(main.app) as client:
        yield client, main


def _setup(client):
    cls = db.create_class("10th Grade")
    db.create_employee("TEA801", "Ada Teacher", "Math", "TEACHER", 1)
    db.create_employee("STU801", "Alice Student", "A", "STUDENT", 1)
    db.assign_student_to_class("STU801", cls["id"])
    db.create_mobile_user(
        "teacher801", "Ada", hash_password("pw"), "operator",
        linked_employee_id="TEA801",
    )
    db.create_mobile_user(
        "student801", "Alice", hash_password("pw"), "operator",
        linked_employee_id="STU801",
    )
    return {"class": cls}


def test_portal_login_and_teacher_page(portals_client):
    client, _ = portals_client
    _setup(client)

    # Bad credentials.
    r = client.post("/portal/login", data={"username": "teacher801", "password": "wrong"})
    assert r.status_code == 200
    assert "Invalid" in r.text

    # Good login redirects.
    r = client.post(
        "/portal/login", data={"username": "teacher801", "password": "pw"},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert r.headers["location"] == "/portal"

    # Follow to portal (teacher).
    client.cookies.update(r.cookies)
    r = client.get("/portal")
    assert r.status_code == 200
    # teacher portal page
    r = client.get("/portal/teacher")
    assert r.status_code == 200
    assert "Ada Teacher" in r.text

    # Logout.
    r = client.get("/portal/logout", follow_redirects=False)
    assert r.status_code == 302
    assert client.get("/portal/teacher", follow_redirects=False).status_code == 302  # redirected to login


def test_portal_student_page_and_material_download(portals_client):
    client, _ = portals_client
    setup = _setup(client)
    cls = setup["class"]

    # Upload a material for the class (admin).
    import io
    files = {"file": ("lesson.txt", io.BytesIO(b"hello"), "text/plain")}
    r = client.post(
        "/api/materials", data={"title": "Lesson", "class_id": cls["id"]}, files=files
    )
    assert r.status_code == 200
    mid = r.json()["id"]

    # Student login.
    r = client.post(
        "/portal/login", data={"username": "student801", "password": "pw"},
        follow_redirects=False,
    )
    client.cookies.update(r.cookies)

    r = client.get("/portal/student")
    assert r.status_code == 200
    assert "Alice Student" in r.text
    assert "Lesson" in r.text

    # Download works for logged-in student.
    r = client.get(f"/portal/materials/{mid}/download")
    assert r.status_code == 200

    # Teacher cannot download student material? teacher portal user not student -> 403
    # (login as teacher instead)
    client.get("/portal/logout")
    r = client.post(
        "/portal/login", data={"username": "teacher801", "password": "pw"},
        follow_redirects=False,
    )
    client.cookies.update(r.cookies)
    r = client.get(f"/portal/materials/{mid}/download")
    assert r.status_code == 403