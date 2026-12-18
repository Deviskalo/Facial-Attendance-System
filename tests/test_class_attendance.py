"""Class-level attendance: marking, upsert, validation, and admin page."""

import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine


@pytest.fixture
def class_attendance_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "class_attendance.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    return tmp_path


@pytest.fixture
def class_attendance_client(class_attendance_env, monkeypatch):
    from backend import main

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    with TestClient(main.app) as client:
        yield client, main


def _setup_class(client):
    cls = db.create_class("10th Grade")
    db.create_employee("STU101", "Alice Student", "A", "STUDENT", 1)
    db.create_employee("STU102", "Bob Student", "B", "STUDENT", 1)
    db.assign_student_to_class("STU101", cls["id"])
    db.assign_student_to_class("STU102", cls["id"])
    period = client.post(
        "/api/periods",
        json={"label": "Period 1", "start_time": "08:00", "end_time": "08:45"},
    ).json()
    return {"class": cls, "period": period}


def test_class_attendance_mark_and_upsert(class_attendance_client):
    client, _ = class_attendance_client
    setup = _setup_class(client)
    cls = setup["class"]

    response = client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={
            "date": "2026-01-05",
            "period_id": None,
            "records": [
                {"student_id": "STU101", "status": "present", "note": "on time"},
                {"student_id": "STU102", "status": "absent", "note": ""},
            ],
        },
    )
    assert response.status_code == 200
    assert response.json()["count"] == 2

    rows = client.get(
        f"/api/classes/{cls['id']}/attendance?date=2026-01-05"
    ).json()
    assert len(rows) == 2
    by_student = {row["student_id"]: row for row in rows}
    assert by_student["STU101"]["status"] == "present"
    assert by_student["STU102"]["status"] == "absent"

    # Upsert: marking again updates instead of creating a duplicate.
    client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={
            "date": "2026-01-05",
            "period_id": None,
            "records": [{"student_id": "STU101", "status": "late", "note": ""}],
        },
    )
    rows = client.get(
        f"/api/classes/{cls['id']}/attendance?date=2026-01-05"
    ).json()
    assert len(rows) == 2
    by_student = {row["student_id"]: row for row in rows}
    assert by_student["STU101"]["status"] == "late"
    assert by_student["STU102"]["status"] == "absent"


def test_class_attendance_period_and_whole_day_separate(class_attendance_client):
    client, _ = class_attendance_client
    setup = _setup_class(client)
    cls = setup["class"]
    period = setup["period"]

    client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={
            "date": "2026-01-05",
            "period_id": period["id"],
            "records": [{"student_id": "STU101", "status": "present"}],
        },
    )
    client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={
            "date": "2026-01-05",
            "period_id": None,
            "records": [{"student_id": "STU101", "status": "absent"}],
        },
    )
    period_rows = client.get(
        f"/api/classes/{cls['id']}/attendance?date=2026-01-05&period_id={period['id']}"
    ).json()
    whole_rows = client.get(
        f"/api/classes/{cls['id']}/attendance?date=2026-01-05"
    ).json()
    assert len(period_rows) == 1 and period_rows[0]["status"] == "present"
    assert len(whole_rows) == 1 and whole_rows[0]["status"] == "absent"


def test_class_attendance_validates_students_and_status(class_attendance_client):
    client, _ = class_attendance_client
    setup = _setup_class(client)
    cls = setup["class"]

    db.create_employee("STU999", "Outsider", "Z", "STUDENT", 1)

    # Student not in class.
    response = client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={
            "date": "2026-01-05",
            "records": [{"student_id": "STU999", "status": "present"}],
        },
    )
    assert response.status_code == 400
    assert "not in this class" in response.json()["detail"]

    # Invalid status.
    response = client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={
            "date": "2026-01-05",
            "records": [{"student_id": "STU101", "status": "foo"}],
        },
    )
    assert response.status_code == 400

    # Missing date.
    response = client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={"records": [{"student_id": "STU101", "status": "present"}]},
    )
    assert response.status_code == 400

    # Invalid period.
    response = client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={
            "date": "2026-01-05",
            "period_id": 9999,
            "records": [{"student_id": "STU101", "status": "present"}],
        },
    )
    assert response.status_code == 400

    # Unknown class.
    assert client.get("/api/classes/9999/attendance?date=2026-01-05").status_code == 404
    assert (
        client.post(
            "/api/classes/9999/attendance",
            json={
                "date": "2026-01-05",
                "records": [{"student_id": "STU101", "status": "present"}],
            },
        ).status_code
        == 404
    )


def test_class_attendance_admin_page_and_delete_cleanup(
    class_attendance_client, monkeypatch
):
    client, _ = class_attendance_client
    setup = _setup_class(client)
    cls = setup["class"]
    period = setup["period"]

    client.post(
        f"/api/classes/{cls['id']}/attendance",
        json={
            "date": "2026-01-05",
            "period_id": period["id"],
            "records": [{"student_id": "STU101", "status": "present", "note": "ok"}],
        },
    )

    from backend import auth

    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    page = client.get(f"/admin/classes/{cls['id']}/attendance?date=2026-01-05&period_id={period['id']}")
    assert page.status_code == 200
    for text in ("Class attendance", "Alice Student", "STU101", "Present"):
        assert text in page.text
    assert client.get(f"/admin/classes/{cls['id']}").status_code == 200

    # Deleting the class removes its attendance.
    assert client.delete(f"/api/classes/{cls['id']}").status_code == 200
    assert db.list_class_attendance(cls["id"], "2026-01-05", period["id"]) == []
    # Period deletion also removes its attendance.
    cls2 = db.create_class("11th Grade")
    db.create_employee("STU201", "Cara Student", "C", "STUDENT", 1)
    db.assign_student_to_class("STU201", cls2["id"])
    client.post(
        f"/api/classes/{cls2['id']}/attendance",
        json={
            "date": "2026-01-06",
            "period_id": period["id"],
            "records": [{"student_id": "STU201", "status": "present"}],
        },
    )
    assert client.delete(f"/api/periods/{period['id']}").status_code == 200
    assert db.list_class_attendance(cls2["id"], "2026-01-06", None) == []