"""Backup verification: archive checks and API endpoint."""

import io
import json
import os
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import backups
from backend import database as db

CREATED_AT = "2026-01-02 03:04:05"


@pytest.fixture
def backup_env(tmp_path, monkeypatch):
    """A temporary current database with one employee, log, and embedding."""
    current_db = tmp_path / "current.db"
    monkeypatch.setattr(db, "DB_PATH", str(current_db))
    monkeypatch.setattr(backups, "DB_PATH", current_db)
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    db.create_employee("STU001", "Alice", "Student", "STUDENT", 1)
    db.insert_log("STU001", "CHECK_IN", "ON_TIME")
    db.add_embedding("STU001", np.zeros(4, dtype=np.float32), "center")
    return tmp_path


def _archive(entries: dict[str, bytes | str]) -> io.BytesIO:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    buffer.seek(0)
    return buffer


def _valid_archive(
    db_bytes: bytes,
    created_at: str | None = CREATED_AT,
    include_faces: bool = True,
) -> io.BytesIO:
    entries: dict[str, bytes | str] = {"attendance.db": db_bytes}
    if created_at is not None:
        entries["manifest.json"] = json.dumps(
            {"created_at": created_at, "files": ["attendance.db"]}
        )
    if include_faces:
        entries["faces/STU001/center.jpg"] = b"face-image"
    return _archive(entries)


def test_verify_backup_reports_counts_and_keeps_current_data(backup_env):
    current_db = backup_env / "current.db"
    before = current_db.read_bytes()

    result = backups.verify_backup(_valid_archive(before))

    assert result["ok"] is True
    assert result["file_count"] == 3
    assert result["created_at"] == CREATED_AT
    assert result["employees"] == 1
    assert result["attendance_records"] == 1
    assert result["face_embeddings"] == 1
    assert result["face_images"] == 1
    assert result["total_bytes"] > len(before)
    assert current_db.read_bytes() == before
    assert list(backup_env.glob(".attendance-verify-*")) == []


def test_verify_backup_accepts_archive_without_manifest_or_faces(backup_env):
    current_db = backup_env / "current.db"
    before = current_db.read_bytes()

    result = backups.verify_backup(
        _valid_archive(before, created_at=None, include_faces=False)
    )

    assert result["ok"] is True
    assert result["file_count"] == 1
    assert result["created_at"] is None
    assert result["face_images"] == 0
    assert result["employees"] == 1


def test_verify_backup_rejects_bad_archives(backup_env):
    current_db = backup_env / "current.db"
    before = current_db.read_bytes()

    with pytest.raises(ValueError, match="not a valid ZIP backup"):
        backups.verify_backup(io.BytesIO(b"not a zip"))

    with pytest.raises(ValueError, match="does not contain attendance.db"):
        backups.verify_backup(_archive({}))

    with pytest.raises(ValueError, match="unsupported file"):
        backups.verify_backup(_archive({"notes.txt": "hello"}))

    with pytest.raises(ValueError, match="invalid SQLite database"):
        backups.verify_backup(_archive({"attendance.db": b"not sqlite"}))

    with pytest.raises(ValueError, match="unsafe file path"):
        backups.verify_backup(_archive({"../evil.txt": b"bad"}))

    with pytest.raises(ValueError, match="duplicate file"):
        backups.verify_backup(
            _archive(
                {
                    "attendance.db": before,
                    "faces/a.jpg": b"1",
                    "faces/A.jpg": b"2",
                }
            )
        )

    assert current_db.read_bytes() == before


def test_backup_status_lists_recent_archives_with_times_and_sizes(tmp_path):
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    older = backup_dir / "attendance-backup-20260101-010000-000000.zip"
    newer = backup_dir / "attendance-backup-20260102-020000-000000.zip"
    older.write_bytes(b"a" * 1024)
    newer.write_bytes(b"b" * 2048)
    os.utime(older, (1767225600, 1767225600))
    os.utime(newer, (1767312000, 1767312000))

    status = backups.backup_status(backup_dir)

    assert status["directory"] == str(backup_dir.resolve())
    assert status["archive_count"] == 2
    assert status["last_backup_file"] == newer.name
    assert [item["name"] for item in status["recent_backups"]] == [
        newer.name,
        older.name,
    ]
    assert status["recent_backups"][0]["size"] == "2.0 KB"
    assert status["last_backup"] == datetime.fromtimestamp(1767312000).isoformat(
        sep=" ", timespec="seconds"
    )


def test_backup_status_for_missing_folder(tmp_path):
    status = backups.backup_status(tmp_path / "missing")

    assert status["last_backup"] is None
    assert status["last_backup_file"] is None
    assert status["archive_count"] == 0
    assert status["recent_backups"] == []


def test_verify_backup_rejects_database_missing_required_tables(backup_env, tmp_path):
    empty_db = tmp_path / "empty.db"
    with sqlite3.connect(empty_db) as connection:
        connection.execute("CREATE TABLE only_one (id INTEGER)")
    empty_db_bytes = empty_db.read_bytes()

    with pytest.raises(ValueError, match="missing required attendance tables"):
        backups.verify_backup(_archive({"attendance.db": empty_db_bytes}))


@pytest.fixture
def backup_client(backup_env, tmp_path, monkeypatch):
    from backend import face_engine
    from backend import main

    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(
        face_engine, "EMBEDDING_IDS_PATH", tmp_path / "embedding_ids.json"
    )
    monkeypatch.setattr(main, "is_admin", lambda request: True)
    with TestClient(main.app) as client:
        yield client, main


def test_verify_backup_api_checks_file_and_requires_admin(
    backup_env, backup_client, monkeypatch
):
    client, main = backup_client
    current_db = backup_env / "current.db"
    data = _valid_archive(current_db.read_bytes()).read()
    before = current_db.read_bytes()

    response = client.post(
        "/api/backup/verify",
        files={"file": ("backup.zip", data, "application/zip")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["employees"] == 1
    assert body["attendance_records"] == 1
    assert body["face_embeddings"] == 1
    assert body["face_images"] == 1

    bad = client.post(
        "/api/backup/verify",
        files={"file": ("bad.zip", b"not a zip", "application/zip")},
    )
    assert bad.status_code == 400
    assert "not a valid ZIP backup" in bad.json()["detail"]

    wrong_name = client.post(
        "/api/backup/verify",
        files={"file": ("backup.txt", data, "text/plain")},
    )
    assert wrong_name.status_code == 400
    assert wrong_name.json()["detail"] == "Select a ZIP backup file."

    monkeypatch.setattr(main, "is_admin", lambda request: False)
    denied = client.post(
        "/api/backup/verify",
        files={"file": ("backup.zip", data, "application/zip")},
    )
    assert denied.status_code == 401
    assert current_db.read_bytes() == before
