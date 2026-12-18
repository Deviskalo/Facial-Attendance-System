"""Timetable, rooms, periods, clash checks, and teacher schedules."""

import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine


@pytest.fixture
def timetable_env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "timetable.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    return tmp_path


@pytest.fixture
def timetable_client(timetable_env, monkeypatch):
    from backend import main

    monkeypatch.setattr(main, "is_admin", lambda request: True)
    with TestClient(main.app) as client:
        yield client, main


def _setup_lesson(client):
    cls = db.create_class("10th Grade")
    other = db.create_class("11th Grade")
    db.create_employee("TEA301", "Ada Teacher", "Math", "TEACHER", 1)
    db.create_employee("TEA302", "Ben Teacher", "Math", "TEACHER", 1)
    subject = client.post(
        "/api/subjects", json={"name": "Mathematics", "code": "MATH"}
    ).json()
    client.post(
        f"/api/classes/{cls['id']}/teaching-assignments",
        json={"subject_id": subject["id"], "teacher_id": "TEA301"},
    )
    room = client.post("/api/rooms", json={"name": "Room 101", "capacity": 30}).json()
    period = client.post(
        "/api/periods",
        json={"label": "Period 1", "start_time": "08:00", "end_time": "08:45"},
    ).json()
    return {
        "class": cls,
        "other": other,
        "subject": subject,
        "room": room,
        "period": period,
    }


def test_rooms_and_periods_crud_and_validation(timetable_client):
    client, _ = timetable_client

    room = client.post(
        "/api/rooms", json={"name": "  Lab A  ", "capacity": "25"}
    )
    assert room.status_code == 200
    room_data = room.json()
    assert room_data["name"] == "Lab A"
    assert room_data["capacity"] == 25

    duplicate = client.post("/api/rooms", json={"name": "lab a"})
    assert duplicate.status_code == 400
    assert "already exists" in duplicate.json()["detail"]
    for payload in (
        {"name": " "},
        {"name": "x" * 101},
        {"name": "Lab B", "capacity": 0},
        {"name": "Lab B", "capacity": "many"},
    ):
        assert client.post("/api/rooms", json=payload).status_code == 400

    updated = client.patch(
        f"/api/rooms/{room_data['id']}", json={"name": "Lab A", "capacity": 40}
    )
    assert updated.status_code == 200
    assert updated.json()["capacity"] == 40
    assert client.patch(
        "/api/rooms/9999", json={"name": "Nope"}
    ).status_code == 404
    assert client.delete("/api/rooms/9999").status_code == 404
    assert client.delete(f"/api/rooms/{room_data['id']}").status_code == 200
    assert client.get("/api/rooms").json() == []

    period = client.post(
        "/api/periods",
        json={"label": " Period 1 ", "start_time": "08:00", "end_time": "08:45"},
    )
    assert period.status_code == 200
    period_data = period.json()
    assert period_data["label"] == "Period 1"

    assert client.post(
        "/api/periods",
        json={"label": "period 1", "start_time": "09:00", "end_time": "09:45"},
    ).status_code == 400
    for payload in (
        {"label": "", "start_time": "08:00", "end_time": "08:45"},
        {"label": "Break", "start_time": "8:00", "end_time": "08:45"},
        {"label": "Break", "start_time": "08:45", "end_time": "08:45"},
        {"label": "Break", "start_time": "09:00", "end_time": "08:00"},
    ):
        bad = client.post("/api/periods", json=payload)
        assert bad.status_code == 400
        assert "detail" in bad.json()

    updated_period = client.patch(
        f"/api/periods/{period_data['id']}",
        json={"label": "Period 1", "start_time": "08:00", "end_time": "08:50"},
    )
    assert updated_period.status_code == 200
    assert updated_period.json()["end_time"] == "08:50"
    assert client.patch(
        "/api/periods/9999",
        json={"label": "X", "start_time": "08:00", "end_time": "09:00"},
    ).status_code == 404
    assert client.delete("/api/periods/9999").status_code == 404
    assert client.delete(f"/api/periods/{period_data['id']}").status_code == 200


def test_timetable_clash_checks_and_teacher_schedule(timetable_client):
    client, _ = timetable_client
    setup = _setup_lesson(client)
    cls = setup["class"]
    other = setup["other"]
    subject = setup["subject"]
    room = setup["room"]
    period = setup["period"]
    client.post(
        f"/api/classes/{other['id']}/teaching-assignments",
        json={"subject_id": subject["id"], "teacher_id": "TEA301"},
    )
    room2 = client.post("/api/rooms", json={"name": "Room 102"}).json()
    period2 = client.post(
        "/api/periods",
        json={"label": "Period 2", "start_time": "09:00", "end_time": "09:45"},
    ).json()

    first = client.post(
        "/api/timetable",
        json={
            "class_id": cls["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA301",
            "room_id": room["id"],
            "period_id": period["id"],
            "day_of_week": 1,
        },
    )
    assert first.status_code == 200
    entry = first.json()
    assert entry["class_name"] == "10th Grade"
    assert entry["subject_name"] == "Mathematics"
    assert entry["teacher_name"] == "Ada Teacher"
    assert entry["room_name"] == "Room 101"
    assert entry["period_label"] == "Period 1"
    assert entry["day_name"] == "Monday"

    # Same class, same period: class clash and teacher clash.
    same_class = client.post(
        "/api/timetable",
        json={
            "class_id": cls["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA301",
            "room_id": room2["id"],
            "period_id": period["id"],
            "day_of_week": 1,
        },
    )
    assert same_class.status_code == 400
    assert "already has" in same_class.json()["detail"]

    # Different class, same teacher and period: teacher clash.
    teacher_clash = client.post(
        "/api/timetable",
        json={
            "class_id": other["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA301",
            "room_id": room2["id"],
            "period_id": period["id"],
            "day_of_week": 1,
        },
    )
    assert teacher_clash.status_code == 400
    assert "already teaches" in teacher_clash.json()["detail"]

    # Different class and teacher, same room and period: room clash.
    client.post(
        f"/api/classes/{other['id']}/teaching-assignments",
        json={"subject_id": subject["id"], "teacher_id": "TEA302"},
    )
    room_clash = client.post(
        "/api/timetable",
        json={
            "class_id": other["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA302",
            "room_id": room["id"],
            "period_id": period["id"],
            "day_of_week": 1,
        },
    )
    assert room_clash.status_code == 400
    assert "Room 101 is already used" in room_clash.json()["detail"]

    # Same teacher and room, different period: no clash.
    second = client.post(
        "/api/timetable",
        json={
            "class_id": other["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA302",
            "room_id": room["id"],
            "period_id": period2["id"],
            "day_of_week": 1,
        },
    )
    assert second.status_code == 200

    # Same teacher, room, and period on another day: no clash.
    another_day = client.post(
        "/api/timetable",
        json={
            "class_id": other["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA302",
            "room_id": room["id"],
            "period_id": period["id"],
            "day_of_week": 2,
        },
    )
    assert another_day.status_code == 200

    schedule = client.get("/api/teachers/TEA301/schedule")
    assert schedule.status_code == 200
    rows = schedule.json()
    assert len(rows) == 1
    assert rows[0]["day_name"] == "Monday"
    assert rows[0]["room_name"] == "Room 101"
    assert client.get("/api/teachers/NOPE/schedule").status_code == 404

    by_day = client.get("/api/timetable?teacher_id=TEA302&day_of_week=2")
    assert by_day.status_code == 200
    assert len(by_day.json()) == 1
    assert client.get("/api/timetable?day_of_week=9").status_code == 400

    removed = client.delete(f"/api/timetable/{entry['id']}")
    assert removed.status_code == 200
    assert client.delete(f"/api/timetable/{entry['id']}").status_code == 404


def test_timetable_requires_valid_teaching_assignment(timetable_client):
    client, _ = timetable_client
    setup = _setup_lesson(client)
    cls = setup["class"]
    subject = setup["subject"]
    room = setup["room"]
    period = setup["period"]
    db.create_employee("TEA303", "Cara Teacher", "Math", "TEACHER", 1)
    base = {
        "class_id": cls["id"],
        "subject_id": subject["id"],
        "teacher_id": "TEA301",
        "room_id": room["id"],
        "period_id": period["id"],
        "day_of_week": 1,
    }

    unassigned = dict(base, teacher_id="TEA303")
    response = client.post("/api/timetable", json=unassigned)
    assert response.status_code == 400
    assert "Assign this teacher" in response.json()["detail"]

    for field, value in (
        ("class_id", 9999),
        ("subject_id", 9999),
        ("room_id", 9999),
        ("period_id", 9999),
        ("teacher_id", "NOPE"),
        ("day_of_week", 0),
        ("day_of_week", 8),
        ("class_id", "bad"),
    ):
        bad = client.post("/api/timetable", json=dict(base, **{field: value}))
        assert bad.status_code == 400
        assert bad.json()["detail"]


def test_timetable_admin_page_and_delete_cleanup(timetable_client, monkeypatch):
    client, _ = timetable_client
    setup = _setup_lesson(client)
    cls = setup["class"]
    subject = setup["subject"]
    room = setup["room"]
    period = setup["period"]
    entry = client.post(
        "/api/timetable",
        json={
            "class_id": cls["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA301",
            "room_id": room["id"],
            "period_id": period["id"],
            "day_of_week": 3,
        },
    ).json()

    from backend import auth

    monkeypatch.setattr(auth, "is_admin", lambda request: True)
    db.set_setting(auth.ADMIN_PASSWORD_KEY, "test-hash")
    page = client.get("/admin/timetable")
    assert page.status_code == 200
    for text in (
        "Rooms",
        "Periods",
        "Lessons",
        "Teacher schedule",
        "Room 101",
        "Period 1",
        "Ada Teacher",
        "Wednesday",
    ):
        assert text in page.text
    nav = client.get("/admin")
    assert "Timetable" in nav.text

    # Deleting a room removes its lessons.
    assert client.delete(f"/api/rooms/{room['id']}").status_code == 200
    assert db.get_timetable_entry(entry["id"]) is None

    room2 = client.post("/api/rooms", json={"name": "Room 102"}).json()
    period2 = client.post(
        "/api/periods",
        json={"label": "Period 2", "start_time": "09:00", "end_time": "09:45"},
    ).json()
    second = client.post(
        "/api/timetable",
        json={
            "class_id": cls["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA301",
            "room_id": room2["id"],
            "period_id": period2["id"],
            "day_of_week": 1,
        },
    ).json()
    assert client.delete(f"/api/periods/{period2['id']}").status_code == 200
    assert db.get_timetable_entry(second["id"]) is None

    third = client.post(
        "/api/timetable",
        json={
            "class_id": cls["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA301",
            "room_id": room2["id"],
            "period_id": period["id"],
            "day_of_week": 1,
        },
    ).json()
    assert client.delete(f"/api/classes/{cls['id']}").status_code == 200
    assert db.get_timetable_entry(third["id"]) is None
    fourth = client.post(
        "/api/timetable",
        json={
            "class_id": db.create_class("12th Grade")["id"],
            "subject_id": subject["id"],
            "teacher_id": "TEA301",
            "room_id": room2["id"],
            "period_id": period["id"],
            "day_of_week": 1,
        },
    )
    assert fourth.status_code == 400
