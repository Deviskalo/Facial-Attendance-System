"""Exams, grades, and report cards."""

import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine


@pytest.fixture
def exams_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "exams.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    return tmp_path


@pytest.fixture
def exams_client(exams_env, monkeypatch):
    from backend import main, auth

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    with TestClient(main.app) as client:
        yield client, main


def _setup(client):
    cls = db.create_class("10th Grade")
    db.create_employee("TEA701", "Ada Teacher", "Math", "TEACHER", 1)
    db.create_employee("STU701", "Alice Student", "A", "STUDENT", 1)
    db.assign_student_to_class("STU701", cls["id"])
    subject = client.post(
        "/api/subjects", json={"name": "Mathematics", "code": "MATH"}
    ).json()
    return {"class": cls, "subject": subject}


def test_exams_crud_and_validation(exams_client):
    client, _ = exams_client
    setup = _setup(client)
    cls = setup["class"]
    subject = setup["subject"]

    assert client.post("/api/exams", json={"title": "  "}).status_code == 400

    created = client.post(
        "/api/exams",
        json={
            "title": "Midterm",
            "class_id": cls["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA701",
            "exam_date": "2026-01-10",
            "max_score": 100,
        },
    )
    assert created.status_code == 200
    eid = created.json()["id"]

    # Invalid class/subject/teacher/date/max_score.
    for payload in (
        {"title": "X", "class_id": 9999},
        {"title": "X", "subject_id": 9999},
        {"title": "X", "teacher_id": "NOPE"},
        {"title": "X", "exam_date": "bad"},
        {"title": "X", "max_score": 0},
        {"title": "X", "max_score": "abc"},
    ):
        assert client.post("/api/exams", json=payload).status_code == 400

    assert client.get(f"/api/exams/{eid}").status_code == 200
    patched = client.patch(
        f"/api/exams/{eid}", json={"title": "Midterm updated", "max_score": 50}
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "Midterm updated"
    assert patched.json()["max_score"] == 50

    assert client.get("/api/exams/9999").status_code == 404
    assert client.patch("/api/exams/9999", json={"title": "X"}).status_code == 404
    assert client.delete("/api/exams/9999").status_code == 404

    assert client.delete(f"/api/exams/{eid}").status_code == 200
    assert client.get(f"/api/exams/{eid}").status_code == 404


def test_exam_scores_and_report_card(exams_client):
    client, _ = exams_client
    setup = _setup(client)
    cls = setup["class"]
    subject = setup["subject"]

    eid = client.post(
        "/api/exams",
        json={"title": "Midterm", "class_id": cls["id"], "max_score": 100},
    ).json()["id"]

    # Record score.
    r = client.post(
        f"/api/exams/{eid}/scores",
        json={"records": [{"student_id": "STU701", "score": 85, "remarks": "good"}]},
    )
    assert r.status_code == 200

    # Invalid score range.
    assert (
        client.post(
            f"/api/exams/{eid}/scores",
            json={"records": [{"student_id": "STU701", "score": 200}]},
        ).status_code
        == 400
    )

    # Student not in class.
    db.create_employee("STU999", "Outsider", "Z", "STUDENT", 1)
    assert (
        client.post(
            f"/api/exams/{eid}/scores",
            json={"records": [{"student_id": "STU999", "score": 50}]},
        ).status_code
        == 400
    )

    # List scores.
    scores = client.get(f"/api/exams/{eid}/scores").json()
    assert len(scores) == 1
    assert scores[0]["score"] == 85

    # Report card.
    rows = db.get_student_report_card("STU701")
    assert len(rows) == 1
    assert rows[0]["score"] == 85

    # Export CSV.
    export = client.get(f"/api/report-cards/export?student_id=STU701")
    assert export.status_code == 200
    assert "text/csv" in export.headers["content-type"]

    # Unknown exam.
    assert client.get("/api/exams/9999/scores").status_code == 404


def test_exams_admin_pages_and_delete_cleanup(exams_client, monkeypatch):
    client, _ = exams_client
    setup = _setup(client)
    cls = setup["class"]

    eid = client.post(
        "/api/exams",
        json={"title": "Page exam", "class_id": cls["id"], "max_score": 100},
    ).json()["id"]
    db.record_exam_score(eid, "STU701", score=90, remarks="ok")

    from backend import auth

    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    page = client.get("/admin/exams")
    assert page.status_code == 200
    assert "Page exam" in page.text
    detail = client.get(f"/admin/exams/{eid}")
    assert detail.status_code == 200
    assert "STU701" not in detail.text or "Alice Student" in detail.text
    report = client.get("/admin/report-cards?student_id=STU701")
    assert report.status_code == 200

    # Delete cleans scores.
    assert client.delete(f"/api/exams/{eid}").status_code == 200
    assert db.list_exam_scores(eid) == []