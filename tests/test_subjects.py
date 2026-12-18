"""Subjects and teaching assignments: storage, API, and admin pages."""

import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine


@pytest.fixture
def subject_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "subjects.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    return tmp_path


@pytest.fixture
def subject_client(subject_env, monkeypatch):
    from backend import main

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    with TestClient(main.app) as client:
        yield client, main


def test_subject_create_list_update_and_delete(subject_client):
    client, _ = subject_client

    created = client.post(
        "/api/subjects", json={"name": "  Mathematics  ", "code": " MATH "}
    )
    assert created.status_code == 200
    subject = created.json()
    assert subject["name"] == "Mathematics"
    assert subject["code"] == "MATH"

    duplicate = client.post("/api/subjects", json={"name": "mathematics"})
    assert duplicate.status_code == 400
    assert "already exists" in duplicate.json()["detail"]

    art = client.post("/api/subjects", json={"name": "Art"}).json()
    listed = client.get("/api/subjects")
    assert listed.status_code == 200
    names = [item["name"] for item in listed.json()]
    assert names == ["Art", "Mathematics"]

    updated = client.patch(
        f"/api/subjects/{subject['id']}",
        json={"name": "Advanced Mathematics", "code": "AMATH"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Advanced Mathematics"
    assert updated.json()["code"] == "AMATH"

    conflict = client.patch(
        f"/api/subjects/{art['id']}", json={"name": "advanced mathematics"}
    )
    assert conflict.status_code == 400

    deleted = client.delete(f"/api/subjects/{subject['id']}")
    assert deleted.status_code == 200
    assert client.delete(f"/api/subjects/{subject['id']}").status_code == 404
    remaining = [item["id"] for item in client.get("/api/subjects").json()]
    assert subject["id"] not in remaining


def test_subject_validation(subject_client):
    client, _ = subject_client

    invalid_payloads = [
        {"name": "   "},
        {"name": "x" * 101},
        {"name": "Science", "code": "x" * 21},
        ["not", "a", "dict"],
    ]
    for payload in invalid_payloads:
        response = client.post("/api/subjects", json=payload)
        assert response.status_code == 400

    missing = client.patch("/api/subjects/9999", json={"name": "Math"})
    assert missing.status_code == 404
    missing_delete = client.delete("/api/subjects/9999")
    assert missing_delete.status_code == 404


def test_teaching_assignments_link_class_subject_and_teacher(subject_client, monkeypatch):
    client, _ = subject_client
    cls = db.create_class("10th Grade")
    db.create_employee("TEA101", "Ada Teacher", "Science", "TEACHER", 1)
    db.create_employee("TEA102", "Ben Teacher", "Math", "TEACHER", 1)
    db.create_employee("STU101", "Sam Student", "Student", "STUDENT", 1)
    inactive = db.create_employee("TEA103", "Old Teacher", "Math", "TEACHER", 1)
    db.update_employee(inactive["id"], is_active=0)
    math = client.post(
        "/api/subjects", json={"name": "Mathematics", "code": "MATH"}
    ).json()
    science = client.post(
        "/api/subjects", json={"name": "Science", "code": "SCI"}
    ).json()

    missing_subject = client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"teacher_id": "TEA101"},
    )
    assert missing_subject.status_code == 400
    invalid_subject = client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"subject_id": 9999, "teacher_id": "TEA101"},
    )
    assert invalid_subject.status_code == 400
    for teacher_id in ("STU101", "TEA103", "NOPE"):
        invalid_teacher = client.post(
            f"/api/classes/{cls['id']}/teaching-assignments",
            json={"subject_id": math["id"], "teacher_id": teacher_id},
        )
        assert invalid_teacher.status_code == 400
        assert "active teacher" in invalid_teacher.json()["detail"]

    added = client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"subject_id": math["id"], "teacher_id": "TEA101"},
    )
    assert added.status_code == 200
    assignment = added.json()
    assert assignment["class_id"] == cls["id"]
    assert assignment["subject_name"] == "Mathematics"
    assert assignment["teacher_name"] == "Ada Teacher"

    duplicate = client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"subject_id": math["id"], "teacher_id": "TEA101"},
    )
    assert duplicate.status_code == 400
    assert "already assigned" in duplicate.json()["detail"]

    co_teacher = client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"subject_id": math["id"], "teacher_id": "TEA102"},
    )
    assert co_teacher.status_code == 200
    second_subject = client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"subject_id": science["id"], "teacher_id": "TEA102"},
    )
    assert second_subject.status_code == 200

    listed = client.get(f"/api/classes/{cls['id']}/teaching-assignments")
    assert listed.status_code == 200
    rows = listed.json()
    assert len(rows) == 3
    assert [row["subject_name"] for row in rows] == [
        "Mathematics",
        "Mathematics",
        "Science",
    ]

    from backend import auth

    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    subjects_page = client.get("/admin/subjects")
    assert subjects_page.status_code == 200
    assert "Subject list" in subjects_page.text
    assert "Mathematics" in subjects_page.text
    class_page = client.get(f"/admin/classes/{cls['id']}")
    assert class_page.status_code == 200
    assert "Subjects and teachers" in class_page.text
    assert "Ada Teacher" in class_page.text
    assert "Ben Teacher" in class_page.text

    removed = client.delete(f"/api/teaching-assignments/{assignment['id']}")
    assert removed.status_code == 200
    assert client.delete(
        f"/api/teaching-assignments/{assignment['id']}"
    ).status_code == 404
    assert len(client.get(f"/api/classes/{cls['id']}/teaching-assignments").json()) == 2


def test_deleting_class_or_subject_removes_assignments(subject_client):
    client, _ = subject_client
    cls = db.create_class("9th Grade")
    other = db.create_class("8th Grade")
    db.create_employee("TEA201", "Cara Teacher", "English", "TEACHER", 1)
    subject = client.post("/api/subjects", json={"name": "English"}).json()

    first = client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"subject_id": subject["id"], "teacher_id": "TEA201"},
    ).json()
    second = client.post(
        f"/api/classes/{other['id']}/teaching-assignments",
        json={"subject_id": subject["id"], "teacher_id": "TEA201"},
    ).json()

    assert client.delete(f"/api/classes/{cls['id']}").status_code == 200
    assert db.get_teaching_assignment(first["id"]) is None
    assert db.get_teaching_assignment(second["id"]) is not None

    assert client.delete(f"/api/subjects/{subject['id']}").status_code == 200
    assert db.get_teaching_assignment(second["id"]) is None
    assert db.get_class_teaching_assignments(other["id"]) == []


def test_class_teaching_assignments_requires_class(subject_client):
    client, _ = subject_client

    listed = client.get("/api/classes/9999/teaching-assignments")
    assert listed.status_code == 404
    added = client.post(
        "/api/classes/9999/teaching-assignments",
        json={"subject_id": 1, "teacher_id": "TEA001"},
    )
    assert added.status_code == 404
