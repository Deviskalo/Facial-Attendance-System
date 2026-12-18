"""Teacher portal: assigned classes, schedule, and students."""

import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine


@pytest.fixture
def teacher_portal_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "teacher_portal.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    return tmp_path


@pytest.fixture
def teacher_portal_client(teacher_portal_env, monkeypatch):
    from backend import main, auth

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    with TestClient(main.app) as client:
        yield client, main


def _setup(client):
    db.create_employee("TEA501", "Ada Teacher", "Math", "TEACHER", 1)
    cls = db.create_class("10th Grade")
    db.set_teacher_classes("TEA501", [cls["id"]])
    db.create_employee("STU501", "Alice Student", "A", "STUDENT", 1)
    db.assign_student_to_class("STU501", cls["id"])
    subject = client.post(
        "/api/subjects", json={"name": "Mathematics", "code": "MATH"}
    ).json()
    client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"subject_id": subject["id"], "teacher_id": "TEA501"},
    )
    room = client.post("/api/rooms", json={"name": "Room 101"}).json()
    period = client.post(
        "/api/periods",
        json={"label": "Period 1", "start_time": "08:00", "end_time": "08:45"},
    ).json()
    client.post(
        "/api/timetable",
        json={
            "class_id": cls["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA501",
            "room_id": room["id"],
            "period_id": period["id"],
            "day_of_week": 1,
        },
    )
    return {"teacher_id": "TEA501", "class": cls}


def test_teacher_portal_renders_assigned_data(teacher_portal_client):
    client, _ = teacher_portal_client
    setup = _setup(client)
    tid = setup["teacher_id"]

    page = client.get(f"/admin/teachers/{tid}/portal")
    assert page.status_code == 200
    for text in ("Ada Teacher", "10th Grade", "Alice Student", "Mathematics", "Monday", "Room 101"):
        assert text in page.text


def test_teacher_portal_rejects_non_teacher(teacher_portal_client):
    client, _ = teacher_portal_client
    db.create_employee("EMP501", "Eve Employee", "X", "EMPLOYEE", 1)
    assert client.get("/admin/teachers/EMP501/portal").status_code == 404
    assert client.get("/admin/teachers/NOPE/portal").status_code == 404


def test_teacher_portal_link_from_person_detail(teacher_portal_client):
    client, _ = teacher_portal_client
    _setup(client)
    page = client.get("/admin/people/TEA501")
    assert page.status_code == 200
    assert "/admin/teachers/TEA501/portal" in page.text