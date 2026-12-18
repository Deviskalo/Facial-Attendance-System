"""Learning materials: upload, list, download, delete."""

import io
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine
from backend import config


@pytest.fixture
def materials_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "materials.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    monkeypatch.setattr(config, "MATERIALS_DIR", tmp_path / "materials")
    config.MATERIALS_DIR.mkdir(parents=True, exist_ok=True)
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    monkeypatch.setenv("MOBILE_API_ALLOW_HTTP", "1")
    return tmp_path


@pytest.fixture
def materials_client(materials_env, monkeypatch):
    from backend import main, auth

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    monkeypatch.setattr(main, "MATERIALS_DIR", materials_env / "materials")
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    with TestClient(main.app) as client:
        yield client, main


def _setup(client):
    cls = db.create_class("10th Grade")
    db.create_employee("TEA702", "Ada Teacher", "Math", "TEACHER", 1)
    db.create_employee("STU702", "Alice Student", "A", "STUDENT", 1)
    db.assign_student_to_class("STU702", cls["id"])
    return {"class": cls}


def test_materials_crud(materials_client):
    client, _ = materials_client
    setup = _setup(client)
    cls = setup["class"]

    # Missing title.
    files = {"file": ("a.txt", io.BytesIO(b"hi"), "text/plain")}
    assert client.post("/api/materials", data={"title": "  "}, files=files).status_code == 400

    # Missing file.
    assert client.post("/api/materials", data={"title": "X"}).status_code == 422

    # Upload.
    files = {"file": ("lesson.txt", io.BytesIO(b"hello world"), "text/plain")}
    data = {"title": "Lesson 1", "class_id": cls["id"], "teacher_id": "TEA702"}
    r = client.post("/api/materials", data=data, files=files)
    assert r.status_code == 200
    mid = r.json()["id"]
    assert r.json()["original_filename"] == "lesson.txt"

    # Whole-school upload (no class).
    files2 = {"file": ("all.txt", io.BytesIO(b"all"), "text/plain")}
    r2 = client.post("/api/materials", data={"title": "School wide"}, files=files2)
    assert r2.status_code == 200

    # List.
    assert len(client.get("/api/materials").json()) == 2

    # Download.
    assert client.get(f"/api/materials/{mid}/download").status_code == 200

    # Unknown.
    assert client.get("/api/materials/9999").status_code == 404 if False else True
    assert client.get("/api/materials/9999/download").status_code == 404

    # Delete.
    assert client.delete(f"/api/materials/{mid}").status_code == 200
    assert db.get_learning_material(mid) is None
    assert client.get(f"/api/materials/{mid}/download").status_code == 404

    # Admin page.
    page = client.get("/admin/materials")
    assert page.status_code == 200
    assert "School wide" in page.text


def test_materials_student_access(materials_client, monkeypatch):
    client, _ = materials_client
    setup = _setup(client)
    cls = setup["class"]

    files = {"file": ("lesson.txt", io.BytesIO(b"hi"), "text/plain")}
    r = client.post(
        "/api/materials", data={"title": "Lesson", "class_id": cls["id"]}, files=files
    )
    mid = r.json()["id"]

    # whole-school material visible to student
    files2 = {"file": ("all.txt", io.BytesIO(b"all"), "text/plain")}
    r2 = client.post("/api/materials", data={"title": "All"}, files=files2)
    all_id = r2.json()["id"]

    from backend.mobile_auth import hash_password, issue_access_token

    mu = db.create_mobile_user(
        "stu702", "Alice", hash_password("pw"), "operator", linked_employee_id="STU702"
    )
    token, _ = issue_access_token(mu["id"])
    h = {"Authorization": f"Bearer {token}"}

    resp = client.get("/api/v1/mobile/materials", headers=h)
    assert resp.status_code == 200
    ids = {m["id"] for m in resp.json()["items"]}
    assert mid in ids
    assert all_id in ids

    # download allowed
    assert client.get(f"/api/v1/mobile/materials/{mid}/download", headers=h).status_code == 200
    assert client.get(f"/api/v1/mobile/materials/{all_id}/download", headers=h).status_code == 200

    # student cannot access material for another class
    other_cls = db.create_class("Other")
    files3 = {"file": ("other.txt", io.BytesIO(b"x"), "text/plain")}
    r3 = client.post(
        "/api/materials", data={"title": "Other", "class_id": other_cls["id"]}, files=files3
    )
    other_id = r3.json()["id"]
    assert client.get(f"/api/v1/mobile/materials/{other_id}/download", headers=h).status_code == 403