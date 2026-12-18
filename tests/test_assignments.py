"""Assignments and homework: create, list, submit, grade, delete."""

import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine


@pytest.fixture
def assignments_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "assignments.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    return tmp_path


@pytest.fixture
def assignments_client(assignments_env, monkeypatch):
    from backend import main, auth

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    with TestClient(main.app) as client:
        yield client, main


def _setup(client):
    cls = db.create_class("10th Grade")
    db.create_employee("TEA601", "Ada Teacher", "Math", "TEACHER", 1)
    db.create_employee("STU601", "Alice Student", "A", "STUDENT", 1)
    db.assign_student_to_class("STU601", cls["id"])
    subject = client.post(
        "/api/subjects", json={"name": "Mathematics", "code": "MATH"}
    ).json()
    return {"class": cls, "subject": subject}


def test_assignments_crud_and_validation(assignments_client):
    client, _ = assignments_client
    setup = _setup(client)
    cls = setup["class"]
    subject = setup["subject"]

    # Missing title.
    assert client.post("/api/assignments", json={"title": "  "}).status_code == 400

    created = client.post(
        "/api/assignments",
        json={
            "title": "Homework 1",
            "description": "Solve problems",
            "class_id": cls["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA601",
            "due_date": "2026-01-10",
        },
    )
    assert created.status_code == 200
    aid = created.json()["id"]
    assert created.json()["title"] == "Homework 1"

    # Invalid class/subject/teacher/due_date.
    for payload in (
        {"title": "X", "class_id": 9999},
        {"title": "X", "subject_id": 9999},
        {"title": "X", "teacher_id": "NOPE"},
        {"title": "X", "due_date": "not-a-date"},
    ):
        assert client.post("/api/assignments", json=payload).status_code == 400

    # Get and update.
    assert client.get(f"/api/assignments/{aid}").status_code == 200
    patched = client.patch(
        f"/api/assignments/{aid}", json={"title": "Homework 1 updated", "due_date": None}
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Homework 1 updated"
    assert patched.json()["due_date"] is None

    # List filter by class.
    by_class = client.get(f"/api/assignments?class_id={cls['id']}")
    assert by_class.status_code == 200
    assert len(by_class.json()) == 1

    # Unknown assignment.
    assert client.get("/api/assignments/9999").status_code == 404
    assert client.patch("/api/assignments/9999", json={"title": "X"}).status_code == 404
    assert client.delete("/api/assignments/9999").status_code == 404

    # Delete.
    assert client.delete(f"/api/assignments/{aid}").status_code == 200
    assert client.get(f"/api/assignments/{aid}").status_code == 404


def test_assignments_submissions_and_grading(assignments_client):
    client, _ = assignments_client
    setup = _setup(client)
    cls = setup["class"]

    aid = client.post(
        "/api/assignments",
        json={"title": "HW", "class_id": cls["id"]},
    ).json()["id"]

    # Student sees the assignment.
    assigns = db.get_student_assignments("STU601")
    assert len(assigns) == 1
    assert assigns[0]["id"] == aid

    # Submit.
    sub = db.submit_assignment(aid, "STU601", "my answer")
    assert sub["status"] == "submitted"

    # Resubmit updates instead of duplicating.
    db.submit_assignment(aid, "STU601", "updated answer")
    subs = db.list_submissions(aid)
    assert len(subs) == 1
    assert subs[0]["content"] == "updated answer"

    # Grade.
    client.post(
        f"/api/assignments/{aid}/grade",
        json={"student_id": "STU601", "grade": "A", "feedback": "good"},
    )
    subs = db.list_submissions(aid)
    assert subs[0]["grade"] == "A"
    assert subs[0]["status"] == "graded"

    # Grade unknown submission.
    response = client.post(
        f"/api/assignments/{aid}/grade",
        json={"student_id": "NOPE", "grade": "B"},
    )
    assert response.status_code == 404


def test_assignments_admin_pages(assignments_client, monkeypatch):
    client, _ = assignments_client
    setup = _setup(client)
    cls = setup["class"]

    aid = client.post(
        "/api/assignments",
        json={"title": "HW page", "class_id": cls["id"]},
    ).json()["id"]
    db.submit_assignment(aid, "STU601", "answer")

    from backend import auth

    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    page = client.get("/admin/assignments")
    assert page.status_code == 200
    assert "HW page" in page.text
    detail = client.get(f"/admin/assignments/{aid}")
    assert detail.status_code == 200
    assert "STU601" not in detail.text or "Alice Student" in detail.text


def test_assignments_delete_cleans_submissions(assignments_client):
    client, _ = assignments_client
    setup = _setup(client)
    cls = setup["class"]

    aid = client.post(
        "/api/assignments",
        json={"title": "HW", "class_id": cls["id"]},
    ).json()["id"]
    db.submit_assignment(aid, "STU601", "answer")
    assert client.delete(f"/api/assignments/{aid}").status_code == 200
    assert db.list_submissions(aid) == []