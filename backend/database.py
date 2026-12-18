from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Generator, Iterable, Optional

import numpy as np

from backend.config import DB_PATH, DEFAULT_SETTINGS, ensure_directories


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


DEFAULT_CLASS_NAMES = [
    "1st Grade",
    "2nd Grade",
    "3rd Grade",
    *[f"{grade}th Grade" for grade in range(4, 13)],
]


def connect() -> sqlite3.Connection:
    ensure_directories()
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def get_db() -> Generator[sqlite3.Connection, None, None]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS employees (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                department TEXT NOT NULL,
                is_active INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS face_embeddings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                employee_id TEXT NOT NULL,
                embedding_data BLOB NOT NULL,
                pose_label TEXT NOT NULL,
                FOREIGN KEY(employee_id) REFERENCES employees(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS attendance_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                employee_id TEXT NOT NULL,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                event_type TEXT NOT NULL,
                status TEXT NOT NULL,
                confidence_score REAL,
                FOREIGN KEY(employee_id) REFERENCES employees(id)
            );

            CREATE TABLE IF NOT EXISTS attendance_log_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                changed_at TIMESTAMP NOT NULL,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                attendance_log_id INTEGER,
                before_data TEXT,
                after_data TEXT,
                reason TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS classes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE
            );

            CREATE TABLE IF NOT EXISTS student_classes (
                student_id TEXT NOT NULL,
                class_id INTEGER NOT NULL,
                PRIMARY KEY(student_id, class_id),
                FOREIGN KEY(student_id) REFERENCES employees(id) ON DELETE CASCADE,
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS class_attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_id INTEGER NOT NULL,
                student_id TEXT NOT NULL,
                attendance_date TEXT NOT NULL,
                period_id INTEGER,
                status TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(class_id, student_id, attendance_date, period_id),
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
                FOREIGN KEY(student_id) REFERENCES employees(id) ON DELETE CASCADE,
                FOREIGN KEY(period_id) REFERENCES periods(id) ON DELETE SET NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_class_attendance_unique
                ON class_attendance(class_id, student_id, attendance_date, COALESCE(period_id, 0));

            CREATE TABLE IF NOT EXISTS assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                class_id INTEGER,
                subject_id INTEGER,
                teacher_id TEXT,
                due_date TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
                FOREIGN KEY(subject_id) REFERENCES subjects(id) ON DELETE SET NULL,
                FOREIGN KEY(teacher_id) REFERENCES employees(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS assignment_submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                assignment_id INTEGER NOT NULL,
                student_id TEXT NOT NULL,
                submitted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                content TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'submitted',
                grade TEXT,
                feedback TEXT NOT NULL DEFAULT '',
                UNIQUE(assignment_id, student_id),
                FOREIGN KEY(assignment_id) REFERENCES assignments(id) ON DELETE CASCADE,
                FOREIGN KEY(student_id) REFERENCES employees(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS exams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                class_id INTEGER,
                subject_id INTEGER,
                teacher_id TEXT,
                exam_date TEXT,
                max_score REAL NOT NULL DEFAULT 100,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
                FOREIGN KEY(subject_id) REFERENCES subjects(id) ON DELETE SET NULL,
                FOREIGN KEY(teacher_id) REFERENCES employees(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS exam_scores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                student_id TEXT NOT NULL,
                score REAL,
                remarks TEXT NOT NULL DEFAULT '',
                UNIQUE(exam_id, student_id),
                FOREIGN KEY(exam_id) REFERENCES exams(id) ON DELETE CASCADE,
                FOREIGN KEY(student_id) REFERENCES employees(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS learning_materials (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                class_id INTEGER,
                subject_id INTEGER,
                teacher_id TEXT,
                original_filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
                FOREIGN KEY(subject_id) REFERENCES subjects(id) ON DELETE SET NULL,
                FOREIGN KEY(teacher_id) REFERENCES employees(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS class_teachers (
                teacher_id TEXT NOT NULL,
                class_id INTEGER NOT NULL,
                PRIMARY KEY(teacher_id, class_id),
                FOREIGN KEY(teacher_id) REFERENCES employees(id) ON DELETE CASCADE,
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS subjects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                code TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS teaching_assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_id INTEGER NOT NULL,
                subject_id INTEGER NOT NULL,
                teacher_id TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(class_id, subject_id, teacher_id),
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
                FOREIGN KEY(subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
                FOREIGN KEY(teacher_id) REFERENCES employees(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                capacity INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS periods (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL COLLATE NOCASE UNIQUE,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS timetable_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_id INTEGER NOT NULL,
                subject_id INTEGER NOT NULL,
                teacher_id TEXT NOT NULL,
                room_id INTEGER NOT NULL,
                period_id INTEGER NOT NULL,
                day_of_week INTEGER NOT NULL CHECK (day_of_week BETWEEN 1 AND 7),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(class_id, day_of_week, period_id),
                UNIQUE(room_id, day_of_week, period_id),
                UNIQUE(teacher_id, day_of_week, period_id),
                FOREIGN KEY(class_id) REFERENCES classes(id) ON DELETE CASCADE,
                FOREIGN KEY(subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
                FOREIGN KEY(teacher_id) REFERENCES employees(id) ON DELETE CASCADE,
                FOREIGN KEY(room_id) REFERENCES rooms(id) ON DELETE CASCADE,
                FOREIGN KEY(period_id) REFERENCES periods(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS system_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mobile_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                display_name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'operator', 'reviewer')),
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mobile_access_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked_at TEXT,
                FOREIGN KEY(user_id) REFERENCES mobile_users(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_mobile_access_tokens_user
                ON mobile_access_tokens(user_id);

            CREATE TABLE IF NOT EXISTS kiosks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                location TEXT NOT NULL,
                device_id TEXT NOT NULL UNIQUE,
                camera_device TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen TIMESTAMP,
                token_hash TEXT
            );

            CREATE TABLE IF NOT EXISTS kiosk_settings (
                kiosk_id INTEGER PRIMARY KEY,
                camera_device TEXT,
                camera_source TEXT,
                camera_url TEXT,
                camera_resolution TEXT DEFAULT '640x480',
                camera_fps INTEGER DEFAULT 30,
                audio_enabled INTEGER NOT NULL DEFAULT 0,
                welcome_message TEXT,
                is_configured INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (kiosk_id) REFERENCES kiosks(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS kiosk_status (
                kiosk_id INTEGER PRIMARY KEY,
                status TEXT NOT NULL,
                last_heartbeat TIMESTAMP,
                error_message TEXT,
                FOREIGN KEY (kiosk_id) REFERENCES kiosks(id) ON DELETE CASCADE
            );
            """
        )

        # Migration: add kiosk_id to attendance_logs for existing databases
        log_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(attendance_logs)").fetchall()
        }
        if "kiosk_id" not in log_columns:
            conn.execute(
                "ALTER TABLE attendance_logs ADD COLUMN kiosk_id INTEGER"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_attendance_logs_kiosk_id "
                "ON attendance_logs(kiosk_id)"
            )

        audit_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(attendance_log_audit)").fetchall()
        }
        if "reason" not in audit_columns:
            conn.execute(
                "ALTER TABLE attendance_log_audit "
                "ADD COLUMN reason TEXT NOT NULL DEFAULT ''"
            )

        # Migration: add a pairing token hash to kiosks for existing databases
        kiosk_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(kiosks)").fetchall()
        }
        if "token_hash" not in kiosk_columns:
            conn.execute("ALTER TABLE kiosks ADD COLUMN token_hash TEXT")

        # Migration: track whether an admin has saved kiosk settings.
        kiosk_settings_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(kiosk_settings)").fetchall()
        }
        if "is_configured" not in kiosk_settings_columns:
            conn.execute(
                "ALTER TABLE kiosk_settings "
                "ADD COLUMN is_configured INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute(
                "UPDATE kiosk_settings SET is_configured = 1 WHERE "
                "(camera_device IS NOT NULL AND TRIM(camera_device) != '') OR "
                "(camera_resolution IS NOT NULL AND camera_resolution != '640x480') OR "
                "(camera_fps IS NOT NULL AND camera_fps != 30) OR "
                "(audio_enabled IS NOT NULL AND audio_enabled != 0) OR "
                "(welcome_message IS NOT NULL AND TRIM(welcome_message) != '')"
            )

        # Migration: add per-kiosk camera source and URL. Move old URL values
        # that were stored in camera_device into the network URL fields.
        if (
            "camera_source" not in kiosk_settings_columns
            or "camera_url" not in kiosk_settings_columns
        ):
            if "camera_source" not in kiosk_settings_columns:
                conn.execute(
                    "ALTER TABLE kiosk_settings ADD COLUMN camera_source TEXT"
                )
            if "camera_url" not in kiosk_settings_columns:
                conn.execute(
                    "ALTER TABLE kiosk_settings ADD COLUMN camera_url TEXT"
                )
            conn.execute(
                "UPDATE kiosk_settings SET camera_source = 'url', "
                "camera_url = TRIM(camera_device), camera_device = NULL "
                "WHERE camera_device IS NOT NULL AND ("
                "LOWER(TRIM(camera_device)) LIKE 'http://%' OR "
                "LOWER(TRIM(camera_device)) LIKE 'https://%')"
            )
            conn.execute(
                "UPDATE kiosk_settings SET camera_source = 'device' "
                "WHERE camera_source IS NULL AND camera_device IS NOT NULL "
                "AND TRIM(camera_device) != ''"
            )

        # Migration: link a mobile account to a teacher, staff, or employee
        mobile_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(mobile_users)").fetchall()
        }
        if "linked_employee_id" not in mobile_columns:
            conn.execute("ALTER TABLE mobile_users ADD COLUMN linked_employee_id TEXT")

        # Ensure employees table has role and consent columns for student use
        emp_columns = {row["name"] for row in conn.execute("PRAGMA table_info(employees)").fetchall()}
        if "role" not in emp_columns:
            conn.execute("ALTER TABLE employees ADD COLUMN role TEXT NOT NULL DEFAULT 'STAFF'")
        if "consent_given" not in emp_columns:
            conn.execute("ALTER TABLE employees ADD COLUMN consent_given INTEGER NOT NULL DEFAULT 0")

        # Create academic terms and holidays tables for school calendar
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS academic_terms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                description TEXT
            );

            CREATE TABLE IF NOT EXISTS holidays (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                date TEXT NOT NULL UNIQUE,
                description TEXT
            );
            """
        )

        conn.executemany(
            "INSERT OR IGNORE INTO classes (name) VALUES (?)",
            [(name,) for name in DEFAULT_CLASS_NAMES],
        )
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO system_settings (key, value) VALUES (?, ?)",
                (key, value),
            )


def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT value FROM system_settings WHERE key = ?", (key,)
        ).fetchone()
        if row:
            return row["value"]
        return default


def get_all_settings() -> dict[str, str]:
    with get_db() as conn:
        rows = conn.execute("SELECT key, value FROM system_settings").fetchall()
        data = {row["key"]: row["value"] for row in rows}
    for key, value in DEFAULT_SETTINGS.items():
        data.setdefault(key, value)
    return data


def set_setting(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO system_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def set_settings(updates: dict[str, str]) -> None:
    with get_db() as conn:
        for key, value in updates.items():
            conn.execute(
                "INSERT INTO system_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )


def create_mobile_user(
    username: str,
    display_name: str,
    password_hash: str,
    role: str,
    linked_employee_id: Optional[str] = None,
) -> dict[str, Any]:
    created = _now()
    with get_db() as conn:
        cursor = conn.execute(
            "INSERT INTO mobile_users "
            "(username, display_name, password_hash, role, created_at, linked_employee_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (username, display_name, password_hash, role, created, linked_employee_id),
        )
        user_id = cursor.lastrowid
    return {
        "id": user_id,
        "username": username,
        "display_name": display_name,
        "role": role,
        "is_active": 1,
        "created_at": created,
        "linked_employee_id": linked_employee_id,
    }


def list_mobile_users() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, username, display_name, role, is_active, created_at, linked_employee_id "
            "FROM mobile_users ORDER BY username COLLATE NOCASE"
        ).fetchall()
    return [dict(row) for row in rows]


def get_mobile_user(user_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM mobile_users WHERE id = ?", (user_id,)
        ).fetchone()
    return dict(row) if row else None


def get_mobile_user_by_username(username: str) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM mobile_users WHERE username = ? COLLATE NOCASE",
            (username,),
        ).fetchone()
    return dict(row) if row else None


def update_mobile_user(user_id: int, **fields: Any) -> None:
    allowed = {"display_name", "password_hash", "role", "is_active", "linked_employee_id"}
    changes = {key: value for key, value in fields.items() if key in allowed}
    if not changes:
        return
    assignments = ", ".join(f"{key} = ?" for key in changes)
    with get_db() as conn:
        conn.execute(
            f"UPDATE mobile_users SET {assignments} WHERE id = ?",
            [*changes.values(), user_id],
        )


def create_mobile_access_token(
    token_hash: str, user_id: int, created_at: str, expires_at: str
) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO mobile_access_tokens "
            "(token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (token_hash, user_id, created_at, expires_at),
        )


def get_mobile_user_for_token(
    token_hash: str, now: str
) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT u.id, u.username, u.display_name, u.role, u.linked_employee_id "
            "FROM mobile_access_tokens t "
            "JOIN mobile_users u ON u.id = t.user_id "
            "WHERE t.token_hash = ? AND t.revoked_at IS NULL "
            "AND t.expires_at > ? AND u.is_active = 1",
            (token_hash, now),
        ).fetchone()
    return dict(row) if row else None


def revoke_mobile_access_token(token_hash: str, revoked_at: str) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE mobile_access_tokens SET revoked_at = ? "
            "WHERE token_hash = ? AND revoked_at IS NULL",
            (revoked_at, token_hash),
        )


def revoke_mobile_user_tokens(user_id: int, revoked_at: str) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE mobile_access_tokens SET revoked_at = ? "
            "WHERE user_id = ? AND revoked_at IS NULL",
            (revoked_at, user_id),
        )


def next_employee_id() -> str:
    return next_person_id("EMP")


def next_person_id(prefix: str) -> str:
    with get_db() as conn:
        rows = conn.execute("SELECT id FROM employees").fetchall()
    numbers = []
    for row in rows:
        emp_id = row["id"]
        if emp_id.startswith(f"{prefix}-"):
            suffix = emp_id.split("-", 1)[-1]
            if suffix.isdigit():
                numbers.append(int(suffix))
    nxt = max(numbers, default=100) + 1
    return f"{prefix}-{nxt}"


def create_employee(emp_id: str, name: str, department: str, role: str = "STAFF", consent_given: int = 0) -> dict[str, Any]:
    created = _now()
    with get_db() as conn:
        conn.execute(
            "INSERT INTO employees (id, name, department, is_active, created_at, role, consent_given) "
            "VALUES (?, ?, ?, 1, ?, ?, ?)",
            (emp_id, name, department, created, role, int(consent_given)),
        )
    return {
        "id": emp_id,
        "name": name,
        "department": department,
        "is_active": 1,
        "created_at": created,
        "role": role,
        "consent_given": int(consent_given),
    }


def list_employees(active_only: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM employees"
    if active_only:
        sql += " WHERE is_active = 1"
    sql += " ORDER BY created_at DESC"
    with get_db() as conn:
        return [dict(row) for row in conn.execute(sql).fetchall()]


def list_people_by_role(role: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM employees WHERE UPPER(role) = ? ORDER BY name, id",
            (role.upper(),),
        ).fetchall()
    return [dict(row) for row in rows]


def get_employee(emp_id: str) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM employees WHERE id = ?", (emp_id,)
        ).fetchone()
        return dict(row) if row else None


def update_employee(emp_id: str, **fields: Any) -> None:
    if not fields:
        return
    allowed = {"name", "department", "is_active", "role", "consent_given"}
    parts = []
    values: list[Any] = []
    for key, value in fields.items():
        if key in allowed:
            parts.append(f"{key} = ?")
            values.append(value)
    if not parts:
        return
    values.append(emp_id)
    with get_db() as conn:
        conn.execute(
            f"UPDATE employees SET {', '.join(parts)} WHERE id = ?", values
        )


def get_employee_attendance(emp_id: str, limit: int = 20) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, timestamp, event_type, status, confidence_score "
            "FROM attendance_logs WHERE employee_id = ? "
            "ORDER BY timestamp DESC, id DESC LIMIT ?",
            (emp_id, limit),
        ).fetchall()
    return [dict(row) for row in rows]


def delete_employee(emp_id: str) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM face_embeddings WHERE employee_id = ?", (emp_id,))
        conn.execute("DELETE FROM employees WHERE id = ?", (emp_id,))


def add_embedding(emp_id: str, embedding: np.ndarray, pose_label: str) -> None:
    blob = np.asarray(embedding, dtype=np.float32).tobytes()
    with get_db() as conn:
        conn.execute(
            "INSERT INTO face_embeddings (employee_id, embedding_data, pose_label) "
            "VALUES (?, ?, ?)",
            (emp_id, blob, pose_label),
        )


def embeddings_for_employee(emp_id: str) -> list[tuple[str, np.ndarray]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT pose_label, embedding_data FROM face_embeddings WHERE employee_id = ?",
            (emp_id,),
        ).fetchall()
    out = []
    for row in rows:
        vec = np.frombuffer(row["embedding_data"], dtype=np.float32)
        out.append((row["pose_label"], vec))
    return out


def all_embeddings(exclude_employee_id: Optional[str] = None) -> list[tuple[str, np.ndarray]]:
    sql = "SELECT employee_id, embedding_data FROM face_embeddings"
    params: tuple[str, ...] = ()
    if exclude_employee_id:
        sql += " WHERE employee_id != ?"
        params = (exclude_employee_id,)
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [
        (row["employee_id"], np.frombuffer(row["embedding_data"], dtype=np.float32))
        for row in rows
    ]


def group_embeddings_by_employee(active_only: bool = True) -> dict[str, list[np.ndarray]]:
    sql = (
        "SELECT e.id AS employee_id, f.embedding_data "
        "FROM face_embeddings f "
        "JOIN employees e ON e.id = f.employee_id"
    )
    if active_only:
        sql += " WHERE e.is_active = 1"
    grouped: dict[str, list[np.ndarray]] = {}
    with get_db() as conn:
        for row in conn.execute(sql).fetchall():
            vec = np.frombuffer(row["embedding_data"], dtype=np.float32)
            grouped.setdefault(row["employee_id"], []).append(vec)
    return grouped


def insert_log(
    employee_id: str,
    event_type: str,
    status: str,
    confidence_score: Optional[float] = None,
    timestamp: Optional[str] = None,
    kiosk_id: Optional[int] = None,
) -> dict[str, Any]:
    ts = timestamp or _now()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO attendance_logs "
            "(employee_id, timestamp, event_type, status, confidence_score, kiosk_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (employee_id, ts, event_type, status, confidence_score, kiosk_id),
        )
        log_id = cur.lastrowid
    return {
        "id": log_id,
        "employee_id": employee_id,
        "timestamp": ts,
        "event_type": event_type,
        "status": status,
        "confidence_score": confidence_score,
        "kiosk_id": kiosk_id,
    }


def last_log_for_employee(employee_id: str) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM attendance_logs WHERE employee_id = ? "
            "ORDER BY timestamp DESC, id DESC LIMIT 1",
            (employee_id,),
        ).fetchone()
        return dict(row) if row else None


def get_log(log_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM attendance_logs WHERE id = ?", (log_id,)
        ).fetchone()
    return dict(row) if row else None


def update_log(log_id: int, reason: str, **fields: Any) -> None:
    allowed = {"timestamp", "event_type", "status"}
    changes = {key: value for key, value in fields.items() if key in allowed}
    if not changes:
        return
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM attendance_logs WHERE id = ?", (log_id,)
        ).fetchone()
        if not row:
            return
        before = dict(row)
        changed = {
            key: value for key, value in changes.items() if before[key] != value
        }
        if not changed:
            return
        assignments = ", ".join(f"{key} = ?" for key in changed)
        conn.execute(
            f"UPDATE attendance_logs SET {assignments} WHERE id = ?",
            [*changed.values(), log_id],
        )
        after = {**before, **changed}
        _insert_log_audit(
            conn,
            "edit",
            before["employee_id"],
            log_id,
            before,
            after,
            reason,
        )


def _insert_log_audit(
    conn: sqlite3.Connection,
    action: str,
    employee_id: str,
    log_id: Optional[int],
    before: Optional[dict[str, Any]],
    after: Optional[dict[str, Any]],
    reason: str,
) -> None:
    conn.execute(
        "INSERT INTO attendance_log_audit "
        "(changed_at, actor, action, employee_id, attendance_log_id, before_data, after_data, reason) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            _now(),
            "admin",
            action,
            employee_id,
            log_id,
            json.dumps(before, sort_keys=True) if before is not None else None,
            json.dumps(after, sort_keys=True) if after is not None else None,
            reason,
        ),
    )


def insert_manual_log(
    employee_id: str,
    event_type: str,
    status: str,
    reason: str,
    timestamp: Optional[str] = None,
) -> dict[str, Any]:
    ts = timestamp or _now()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO attendance_logs "
            "(employee_id, timestamp, event_type, status, confidence_score) "
            "VALUES (?, ?, ?, ?, NULL)",
            (employee_id, ts, event_type, status),
        )
        record = {
            "id": cur.lastrowid,
            "employee_id": employee_id,
            "timestamp": ts,
            "event_type": event_type,
            "status": status,
            "confidence_score": None,
        }
        _insert_log_audit(
            conn, "manual_present", employee_id, cur.lastrowid, None, record, reason
        )
    return record


def delete_logs_for_employee_on_date(employee_id: str, day: str, reason: str) -> None:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM attendance_logs WHERE employee_id = ? AND timestamp LIKE ?",
            (employee_id, f"{day}%"),
        ).fetchall()
        for row in rows:
            before = dict(row)
            _insert_log_audit(
                conn,
                "manual_absence",
                employee_id,
                before["id"],
                before,
                None,
                reason,
            )
        if not rows:
            _insert_log_audit(
                conn, "manual_absence", employee_id, None, None, None, reason
            )
        conn.execute(
            "DELETE FROM attendance_logs WHERE employee_id = ? AND timestamp LIKE ?",
            (employee_id, f"{day}%"),
        )


def query_log_audit(limit: Optional[int] = 100) -> list[dict[str, Any]]:
    with get_db() as conn:
        sql = (
            "SELECT a.*, e.name, e.department "
            "FROM attendance_log_audit a "
            "LEFT JOIN employees e ON e.id = a.employee_id "
            "ORDER BY a.id DESC"
        )
        if limit is None:
            rows = conn.execute(sql).fetchall()
        else:
            rows = conn.execute(sql + " LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def query_daily_department_summary(day: Optional[str] = None) -> list[dict[str, Any]]:
    selected_day = day or datetime.now().strftime("%Y-%m-%d")
    with get_db() as conn:
        rows = conn.execute(
            "SELECT e.department, "
            "COUNT(DISTINCT e.id) AS enrolled, "
            "COUNT(DISTINCT CASE WHEN l.event_type = 'CHECK_IN' THEN e.id END) AS present, "
            "COUNT(DISTINCT CASE WHEN l.event_type = 'CHECK_IN' AND l.status = 'LATE' "
            "THEN e.id END) AS late "
            "FROM employees e "
            "LEFT JOIN attendance_logs l ON l.employee_id = e.id "
            "AND l.timestamp >= ? AND l.timestamp < date(?, '+1 day') "
            "WHERE e.is_active = 1 "
            "GROUP BY e.department ORDER BY e.department",
            (selected_day, selected_day),
        ).fetchall()
    summary = []
    for row in rows:
        department_row = dict(row)
        department_row["absent"] = department_row["enrolled"] - department_row["present"]
        summary.append(department_row)
    return summary


def query_logs(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    department: Optional[str] = None,
    status: Optional[str] = None,
    kiosk_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT l.*, e.name, e.department, "
        "k.name AS kiosk_name, k.location AS kiosk_location "
        "FROM attendance_logs l "
        "JOIN employees e ON e.id = l.employee_id "
        "LEFT JOIN kiosks k ON k.id = l.kiosk_id "
        "WHERE 1=1"
    )
    params: list[Any] = []
    if start_date:
        sql += " AND l.timestamp >= ?"
        params.append(f"{start_date} 00:00:00")
    if end_date:
        sql += " AND l.timestamp <= ?"
        params.append(f"{end_date} 23:59:59")
    if department:
        sql += " AND e.department = ?"
        params.append(department)
    if status:
        sql += " AND l.status = ?"
        params.append(status)
    if kiosk_id is not None:
        sql += " AND l.kiosk_id = ?"
        params.append(kiosk_id)
    sql += " ORDER BY l.timestamp DESC, l.id DESC"
    with get_db() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def query_kiosk_attendance_summary(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    department: Optional[str] = None,
    status: Optional[str] = None,
    kiosk_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Count attendance records per kiosk using the same filters as query_logs."""
    sql = (
        "SELECT l.kiosk_id AS kiosk_id, k.name AS kiosk_name, "
        "k.location AS kiosk_location, COUNT(*) AS records, "
        "SUM(CASE WHEN l.event_type = 'CHECK_IN' THEN 1 ELSE 0 END) AS check_ins, "
        "SUM(CASE WHEN l.event_type = 'CHECK_OUT' THEN 1 ELSE 0 END) AS check_outs, "
        "COUNT(DISTINCT l.employee_id) AS people "
        "FROM attendance_logs l "
        "JOIN employees e ON e.id = l.employee_id "
        "LEFT JOIN kiosks k ON k.id = l.kiosk_id "
        "WHERE 1=1"
    )
    params: list[Any] = []
    if start_date:
        sql += " AND l.timestamp >= ?"
        params.append(f"{start_date} 00:00:00")
    if end_date:
        sql += " AND l.timestamp <= ?"
        params.append(f"{end_date} 23:59:59")
    if department:
        sql += " AND e.department = ?"
        params.append(department)
    if status:
        sql += " AND l.status = ?"
        params.append(status)
    if kiosk_id is not None:
        sql += " AND l.kiosk_id = ?"
        params.append(kiosk_id)
    sql += (
        " GROUP BY l.kiosk_id, k.name, k.location "
        " ORDER BY (l.kiosk_id IS NULL), k.name"
    )
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def departments() -> list[str]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT DISTINCT department FROM employees ORDER BY department"
        ).fetchall()
    return [row["department"] for row in rows]


def dashboard_metrics(day: Optional[str] = None) -> dict[str, int]:
    day = day or datetime.now().strftime("%Y-%m-%d")
    with get_db() as conn:
        enrolled = conn.execute(
            "SELECT COUNT(*) AS n FROM employees "
            "WHERE is_active = 1 AND UPPER(role) = 'STUDENT'"
        ).fetchone()["n"]
        present_rows = conn.execute(
            "SELECT DISTINCT l.employee_id FROM attendance_logs l "
            "JOIN employees e ON e.id = l.employee_id "
            "WHERE l.timestamp LIKE ? AND l.event_type = 'CHECK_IN' "
            "AND e.is_active = 1 AND UPPER(e.role) = 'STUDENT'",
            (f"{day}%",),
        ).fetchall()
        late_rows = conn.execute(
            "SELECT DISTINCT l.employee_id FROM attendance_logs l "
            "JOIN employees e ON e.id = l.employee_id "
            "WHERE l.timestamp LIKE ? AND l.status = 'LATE' "
            "AND e.is_active = 1 AND UPPER(e.role) = 'STUDENT'",
            (f"{day}%",),
        ).fetchall()
    present = len(present_rows)
    late = len(late_rows)
    absent = max(enrolled - present, 0)
    return {
        "enrolled": enrolled,
        "present": present,
        "late": late,
        "absent": absent,
    }


def query_daily_class_summary(day: Optional[str] = None) -> list[dict[str, Any]]:
    selected_day = day or datetime.now().strftime("%Y-%m-%d")
    with get_db() as conn:
        rows = conn.execute(
            "SELECT COALESCE(c.name, 'Unassigned') AS class_name, "
            "COUNT(DISTINCT e.id) AS enrolled, "
            "COUNT(DISTINCT CASE WHEN l.event_type = 'CHECK_IN' THEN e.id END) AS present, "
            "COUNT(DISTINCT CASE WHEN l.event_type = 'CHECK_IN' AND l.status = 'LATE' "
            "THEN e.id END) AS late "
            "FROM employees e "
            "LEFT JOIN student_classes sc ON sc.student_id = e.id "
            "LEFT JOIN classes c ON c.id = sc.class_id "
            "LEFT JOIN attendance_logs l ON l.employee_id = e.id "
            "AND l.timestamp >= ? AND l.timestamp < date(?, '+1 day') "
            "WHERE e.is_active = 1 AND UPPER(e.role) = 'STUDENT' "
            "GROUP BY c.id, c.name ORDER BY c.name",
            (selected_day, selected_day),
        ).fetchall()
    summary = []
    for row in rows:
        class_row = dict(row)
        class_row["absent"] = class_row["enrolled"] - class_row["present"]
        summary.append(class_row)
    return summary


def query_mobile_people(
    role: Optional[str],
    search: Optional[str],
    class_id: Optional[int],
    active_only: bool,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    conditions = ["1 = 1"]
    params: list[Any] = []
    if role:
        conditions.append("UPPER(e.role) = ?")
        params.append(role.upper())
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        conditions.append(
            "(e.name LIKE ? ESCAPE '\\' OR e.id LIKE ? ESCAPE '\\' "
            "OR e.department LIKE ? ESCAPE '\\')"
        )
        params.extend((pattern, pattern, pattern))
    if class_id is not None:
        conditions.append(
            "UPPER(e.role) = 'STUDENT' AND EXISTS ("
            "SELECT 1 FROM student_classes sc "
            "WHERE sc.student_id = e.id AND sc.class_id = ?)"
        )
        params.append(class_id)
    if active_only:
        conditions.append("e.is_active = 1")
    where_clause = " AND ".join(conditions)

    with get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS total FROM employees e WHERE {where_clause}",
            params,
        ).fetchone()["total"]
        rows = conn.execute(
            "SELECT e.id, e.name, e.department, e.role, e.is_active, e.created_at "
            f"FROM employees e WHERE {where_clause} "
            "ORDER BY e.name COLLATE NOCASE, e.id LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        people = [dict(row) for row in rows]
        if people:
            ids = [person["id"] for person in people]
            placeholders = ",".join("?" for _ in ids)
            class_rows = conn.execute(
                "SELECT sc.student_id AS person_id, c.id AS class_id, c.name "
                "FROM student_classes sc JOIN classes c ON c.id = sc.class_id "
                f"WHERE sc.student_id IN ({placeholders}) "
                "UNION ALL "
                "SELECT ct.teacher_id AS person_id, c.id AS class_id, c.name "
                "FROM class_teachers ct JOIN classes c ON c.id = ct.class_id "
                f"WHERE ct.teacher_id IN ({placeholders}) "
                "ORDER BY name COLLATE NOCASE, class_id",
                [*ids, *ids],
            ).fetchall()
        else:
            class_rows = []

    classes_by_person: dict[str, list[dict[str, Any]]] = {}
    for row in class_rows:
        classes_by_person.setdefault(row["person_id"], []).append(
            {"id": row["class_id"], "name": row["name"]}
        )
    for person in people:
        person["is_active"] = bool(person["is_active"])
        person["classes"] = classes_by_person.get(person["id"], [])
    return people, total


def query_mobile_attendance(
    start_date: Optional[str],
    end_date: Optional[str],
    person_id: Optional[str],
    role: Optional[str],
    event_type: Optional[str],
    status: Optional[str],
    class_id: Optional[int],
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    conditions = ["1 = 1"]
    params: list[Any] = []
    if start_date:
        conditions.append("l.timestamp >= ?")
        params.append(f"{start_date} 00:00:00")
    if end_date:
        conditions.append("l.timestamp < date(?, '+1 day')")
        params.append(end_date)
    if person_id:
        conditions.append("l.employee_id = ?")
        params.append(person_id)
    if role:
        conditions.append("UPPER(e.role) = ?")
        params.append(role.upper())
    if event_type:
        conditions.append("l.event_type = ?")
        params.append(event_type)
    if status:
        conditions.append("l.status = ?")
        params.append(status)
    if class_id is not None:
        conditions.append(
            "UPPER(e.role) = 'STUDENT' AND EXISTS ("
            "SELECT 1 FROM student_classes sc "
            "WHERE sc.student_id = e.id AND sc.class_id = ?)"
        )
        params.append(class_id)
    where_clause = " AND ".join(conditions)

    with get_db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS total FROM attendance_logs l "
            "JOIN employees e ON e.id = l.employee_id "
            f"WHERE {where_clause}",
            params,
        ).fetchone()["total"]
        rows = conn.execute(
            "SELECT l.id, l.employee_id, e.name, e.department, e.role, "
            "l.timestamp, l.event_type, l.status "
            "FROM attendance_logs l JOIN employees e ON e.id = l.employee_id "
            f"WHERE {where_clause} "
            "ORDER BY l.timestamp DESC, l.id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    return [dict(row) for row in rows], total


def present_employee_ids(day: Optional[str] = None) -> set[str]:
    day = day or datetime.now().strftime("%Y-%m-%d")
    with get_db() as conn:
        rows = conn.execute(
            "SELECT DISTINCT employee_id FROM attendance_logs "
            "WHERE timestamp LIKE ? AND event_type = 'CHECK_IN'",
            (f"{day}%",),
        ).fetchall()
    return {row["employee_id"] for row in rows}


def serialize_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


# Classes and student-class association helpers
def create_class(name: str) -> dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute("INSERT OR IGNORE INTO classes (name) VALUES (?)", (name,))
        if cur.lastrowid:
            class_id = cur.lastrowid
        else:
            row = conn.execute("SELECT id FROM classes WHERE name = ?", (name,)).fetchone()
            class_id = row["id"]
    return {"id": class_id, "name": name}


def list_classes() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute("SELECT id, name FROM classes ORDER BY name").fetchall()
    grade_order = {name: index for index, name in enumerate(DEFAULT_CLASS_NAMES)}
    return sorted(
        (dict(row) for row in rows),
        key=lambda cls: (
            grade_order.get(cls["name"], len(grade_order)),
            cls["name"].casefold(),
        ),
    )


def assign_student_to_class(student_id: str, class_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO student_classes (student_id, class_id) VALUES (?, ?)",
            (student_id, class_id),
        )


def assign_student_to_classes(student_id: str, class_ids: list[int]) -> None:
    if not class_ids:
        return
    records = [(student_id, int(cid)) for cid in class_ids]
    with get_db() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO student_classes (student_id, class_id) VALUES (?, ?)",
            records,
        )


def set_student_classes(student_id: str, class_ids: list[int]) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM student_classes WHERE student_id = ?", (student_id,))
        if class_ids:
            records = [(student_id, int(cid)) for cid in class_ids]
            conn.executemany(
                "INSERT OR IGNORE INTO student_classes (student_id, class_id) VALUES (?, ?)",
                records,
            )


def remove_student_from_class(student_id: str, class_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "DELETE FROM student_classes WHERE student_id = ? AND class_id = ?",
            (student_id, class_id),
        )


def get_student_classes(student_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT c.id, c.name FROM classes c "
            "JOIN student_classes sc ON sc.class_id = c.id "
            "WHERE sc.student_id = ? ORDER BY c.name",
            (student_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_teacher_classes(teacher_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT c.id, c.name FROM classes c "
            "JOIN class_teachers ct ON ct.class_id = c.id "
            "WHERE ct.teacher_id = ? ORDER BY c.name",
            (teacher_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_teacher_teaching_classes(teacher_id: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT DISTINCT c.id, c.name FROM classes c "
            "JOIN teaching_assignments ta ON ta.class_id = c.id "
            "WHERE ta.teacher_id = ? ORDER BY c.name",
            (teacher_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def set_teacher_classes(teacher_id: str, class_ids: list[int]) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM class_teachers WHERE teacher_id = ?", (teacher_id,))
        conn.executemany(
            "INSERT INTO class_teachers (teacher_id, class_id) VALUES (?, ?)",
            [(teacher_id, class_id) for class_id in class_ids],
        )


def get_students_in_class(class_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT e.* FROM employees e "
            "JOIN student_classes sc ON sc.student_id = e.id "
            "WHERE sc.class_id = ? ORDER BY e.name",
            (class_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_class_attendance(
    class_id: int,
    attendance_date: str,
    period_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    with get_db() as conn:
        if period_id is None:
            rows = conn.execute(
                "SELECT ca.*, e.name AS student_name "
                "FROM class_attendance ca JOIN employees e ON e.id = ca.student_id "
                "WHERE ca.class_id = ? AND ca.attendance_date = ? AND ca.period_id IS NULL "
                "ORDER BY e.name",
                (class_id, attendance_date),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT ca.*, e.name AS student_name "
                "FROM class_attendance ca JOIN employees e ON e.id = ca.student_id "
                "WHERE ca.class_id = ? AND ca.attendance_date = ? AND ca.period_id = ? "
                "ORDER BY e.name",
                (class_id, attendance_date, period_id),
            ).fetchall()
    return [dict(row) for row in rows]


def mark_class_attendance(
    class_id: int,
    attendance_date: str,
    period_id: Optional[int],
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    saved: list[dict[str, Any]] = []
    with get_db() as conn:
        for record in records:
            student_id = str(record.get("student_id") or "").strip()
            status = str(record.get("status") or "").strip()
            note = str(record.get("note") or "").strip()
            if not student_id or not status:
                continue
            existing = conn.execute(
                "SELECT id FROM class_attendance "
                "WHERE class_id = ? AND student_id = ? AND attendance_date = ? "
                "AND (period_id IS ? OR period_id = ?)",
                (class_id, student_id, attendance_date, period_id, period_id),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE class_attendance SET status = ?, note = ?, recorded_at = CURRENT_TIMESTAMP "
                    "WHERE id = ?",
                    (status, note, existing["id"]),
                )
                saved.append({"id": existing["id"], "student_id": student_id, "status": status})
            else:
                try:
                    cur = conn.execute(
                        "INSERT INTO class_attendance "
                        "(class_id, student_id, attendance_date, period_id, status, note) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (class_id, student_id, attendance_date, period_id, status, note),
                    )
                    saved.append({"id": cur.lastrowid, "student_id": student_id, "status": status})
                except sqlite3.IntegrityError:
                    row = conn.execute(
                        "SELECT id FROM class_attendance "
                        "WHERE class_id = ? AND student_id = ? AND attendance_date = ? "
                        "AND COALESCE(period_id, 0) = COALESCE(?, 0)",
                        (class_id, student_id, attendance_date, period_id),
                    ).fetchone()
                    if row:
                        conn.execute(
                            "UPDATE class_attendance SET status = ?, note = ?, recorded_at = CURRENT_TIMESTAMP "
                            "WHERE id = ?",
                            (status, note, row["id"]),
                        )
                        saved.append({"id": row["id"], "student_id": student_id, "status": status})
                    else:
                        raise
    return saved


def delete_class_attendance_for_class(class_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM class_attendance WHERE class_id = ?", (class_id,))


def get_class_sponsors(class_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT e.id, e.name, e.department, e.role FROM employees e "
            "JOIN class_teachers ct ON ct.teacher_id = e.id "
            "WHERE ct.class_id = ? ORDER BY e.name",
            (class_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def list_class_sponsor_candidates() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, name, department, role FROM employees "
            "WHERE is_active = 1 AND UPPER(role) IN ('TEACHER', 'STAFF', 'EMPLOYEE') "
            "ORDER BY name"
        ).fetchall()
    return [dict(row) for row in rows]


def set_class_sponsors(class_id: int, teacher_ids: list[str]) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM class_teachers WHERE class_id = ?", (class_id,))
        conn.executemany(
            "INSERT INTO class_teachers (teacher_id, class_id) VALUES (?, ?)",
            [(teacher_id, class_id) for teacher_id in teacher_ids],
        )


def delete_class(class_id: int) -> None:
    with get_db() as conn:
        # remove associations then the class
        conn.execute("DELETE FROM student_classes WHERE class_id = ?", (class_id,))
        conn.execute("DELETE FROM class_attendance WHERE class_id = ?", (class_id,))
        conn.execute("DELETE FROM timetable_entries WHERE class_id = ?", (class_id,))
        conn.execute("DELETE FROM teaching_assignments WHERE class_id = ?", (class_id,))
        conn.execute("DELETE FROM classes WHERE id = ?", (class_id,))


def update_class(class_id: int, name: str) -> None:
    with get_db() as conn:
        conn.execute("UPDATE classes SET name = ? WHERE id = ?", (name, class_id))


# Subjects and teaching assignment helpers
def list_subjects() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT s.id, s.name, s.code, COUNT(ta.id) AS assignment_count "
            "FROM subjects s "
            "LEFT JOIN teaching_assignments ta ON ta.subject_id = s.id "
            "GROUP BY s.id, s.name, s.code "
            "ORDER BY s.name COLLATE NOCASE"
        ).fetchall()
    return [dict(row) for row in rows]


def get_subject(subject_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, name, code FROM subjects WHERE id = ?", (subject_id,)
        ).fetchone()
    return dict(row) if row else None


def create_subject(name: str, code: str = "") -> dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO subjects (name, code) VALUES (?, ?)", (name, code)
        )
        subject_id = cur.lastrowid
    return {"id": subject_id, "name": name, "code": code}


def update_subject(subject_id: int, name: str, code: str = "") -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE subjects SET name = ?, code = ? WHERE id = ?",
            (name, code, subject_id),
        )


def delete_subject(subject_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "DELETE FROM timetable_entries WHERE subject_id = ?", (subject_id,)
        )
        conn.execute(
            "DELETE FROM teaching_assignments WHERE subject_id = ?", (subject_id,)
        )
        conn.execute("DELETE FROM subjects WHERE id = ?", (subject_id,))


def list_teaching_candidates() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, name, department, role FROM employees "
            "WHERE is_active = 1 AND UPPER(role) = 'TEACHER' ORDER BY name"
        ).fetchall()
    return [dict(row) for row in rows]


def _teaching_assignment_query() -> str:
    return (
        "SELECT ta.id, ta.class_id, ta.subject_id, ta.teacher_id, "
        "s.name AS subject_name, s.code AS subject_code, "
        "e.name AS teacher_name, e.department AS teacher_department "
        "FROM teaching_assignments ta "
        "JOIN subjects s ON s.id = ta.subject_id "
        "JOIN employees e ON e.id = ta.teacher_id "
    )


def get_class_teaching_assignments(class_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            _teaching_assignment_query()
            + "WHERE ta.class_id = ? "
            "ORDER BY s.name COLLATE NOCASE, e.name COLLATE NOCASE",
            (class_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_teaching_assignment(assignment_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            _teaching_assignment_query() + "WHERE ta.id = ?", (assignment_id,)
        ).fetchone()
    return dict(row) if row else None


def add_teaching_assignment(
    class_id: int, subject_id: int, teacher_id: str
) -> dict[str, Any]:
    with get_db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO teaching_assignments "
            "(class_id, subject_id, teacher_id) VALUES (?, ?, ?)",
            (class_id, subject_id, teacher_id),
        )
        row = conn.execute(
            _teaching_assignment_query()
            + "WHERE ta.class_id = ? AND ta.subject_id = ? AND ta.teacher_id = ?",
            (class_id, subject_id, teacher_id),
        ).fetchone()
    return dict(row)


def remove_teaching_assignment(assignment_id: int) -> None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT class_id, subject_id, teacher_id FROM teaching_assignments "
            "WHERE id = ?",
            (assignment_id,),
        ).fetchone()
        if row:
            conn.execute(
                "DELETE FROM timetable_entries WHERE class_id = ? "
                "AND subject_id = ? AND teacher_id = ?",
                (row["class_id"], row["subject_id"], row["teacher_id"]),
            )
        conn.execute(
            "DELETE FROM teaching_assignments WHERE id = ?", (assignment_id,)
        )


def list_teaching_assignments() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT ta.id, ta.class_id, ta.subject_id, ta.teacher_id, "
            "c.name AS class_name, s.name AS subject_name, "
            "s.code AS subject_code, e.name AS teacher_name "
            "FROM teaching_assignments ta "
            "JOIN classes c ON c.id = ta.class_id "
            "JOIN subjects s ON s.id = ta.subject_id "
            "JOIN employees e ON e.id = ta.teacher_id "
            "ORDER BY c.name, s.name COLLATE NOCASE, e.name COLLATE NOCASE"
        ).fetchall()
    return [dict(row) for row in rows]


# Rooms, periods, and timetable helpers
DAY_NAMES = {
    1: "Monday",
    2: "Tuesday",
    3: "Wednesday",
    4: "Thursday",
    5: "Friday",
    6: "Saturday",
    7: "Sunday",
}


def list_rooms() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT r.id, r.name, r.capacity, COUNT(te.id) AS entry_count "
            "FROM rooms r "
            "LEFT JOIN timetable_entries te ON te.room_id = r.id "
            "GROUP BY r.id, r.name, r.capacity "
            "ORDER BY r.name COLLATE NOCASE"
        ).fetchall()
    return [dict(row) for row in rows]


def get_room(room_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, name, capacity FROM rooms WHERE id = ?", (room_id,)
        ).fetchone()
    return dict(row) if row else None


def create_room(name: str, capacity: Optional[int] = None) -> dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO rooms (name, capacity) VALUES (?, ?)", (name, capacity)
        )
        room_id = cur.lastrowid
    return {"id": room_id, "name": name, "capacity": capacity}


def update_room(
    room_id: int, name: str, capacity: Optional[int] = None
) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE rooms SET name = ?, capacity = ? WHERE id = ?",
            (name, capacity, room_id),
        )


def delete_room(room_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "DELETE FROM timetable_entries WHERE room_id = ?", (room_id,)
        )
        conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,))


def list_periods() -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT p.id, p.label, p.start_time, p.end_time, "
            "COUNT(te.id) AS entry_count "
            "FROM periods p "
            "LEFT JOIN timetable_entries te ON te.period_id = p.id "
            "GROUP BY p.id, p.label, p.start_time, p.end_time "
            "ORDER BY p.start_time, p.end_time, p.label COLLATE NOCASE"
        ).fetchall()
    return [dict(row) for row in rows]


def get_period(period_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, label, start_time, end_time FROM periods WHERE id = ?",
            (period_id,),
        ).fetchone()
    return dict(row) if row else None


def create_period(label: str, start_time: str, end_time: str) -> dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO periods (label, start_time, end_time) VALUES (?, ?, ?)",
            (label, start_time, end_time),
        )
        period_id = cur.lastrowid
    return {
        "id": period_id,
        "label": label,
        "start_time": start_time,
        "end_time": end_time,
    }


def update_period(
    period_id: int, label: str, start_time: str, end_time: str
) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE periods SET label = ?, start_time = ?, end_time = ? "
            "WHERE id = ?",
            (label, start_time, end_time, period_id),
        )


def delete_period(period_id: int) -> None:
    with get_db() as conn:
        conn.execute(
            "DELETE FROM timetable_entries WHERE period_id = ?", (period_id,)
        )
        conn.execute(
            "DELETE FROM class_attendance WHERE period_id = ?", (period_id,)
        )
        conn.execute("DELETE FROM periods WHERE id = ?", (period_id,))


def _timetable_query() -> str:
    return (
        "SELECT te.id, te.class_id, te.subject_id, te.teacher_id, "
        "te.room_id, te.period_id, te.day_of_week, "
        "c.name AS class_name, s.name AS subject_name, "
        "s.code AS subject_code, e.name AS teacher_name, "
        "r.name AS room_name, p.label AS period_label, "
        "p.start_time, p.end_time "
        "FROM timetable_entries te "
        "JOIN classes c ON c.id = te.class_id "
        "JOIN subjects s ON s.id = te.subject_id "
        "JOIN employees e ON e.id = te.teacher_id "
        "JOIN rooms r ON r.id = te.room_id "
        "JOIN periods p ON p.id = te.period_id "
    )


def list_timetable_entries(
    class_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
    room_id: Optional[int] = None,
    day_of_week: Optional[int] = None,
) -> list[dict[str, Any]]:
    filters = []
    params: list[Any] = []
    if class_id is not None:
        filters.append("te.class_id = ?")
        params.append(class_id)
    if teacher_id is not None:
        filters.append("te.teacher_id = ?")
        params.append(teacher_id)
    if room_id is not None:
        filters.append("te.room_id = ?")
        params.append(room_id)
    if day_of_week is not None:
        filters.append("te.day_of_week = ?")
        params.append(day_of_week)
    query = _timetable_query()
    if filters:
        query += "WHERE " + " AND ".join(filters) + " "
    query += "ORDER BY te.day_of_week, p.start_time, c.name COLLATE NOCASE"
    with get_db() as conn:
        rows = conn.execute(query, params).fetchall()
    entries = []
    for row in rows:
        entry = dict(row)
        entry["day_name"] = DAY_NAMES.get(entry["day_of_week"], "")
        entries.append(entry)
    return entries


def get_timetable_entry(entry_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            _timetable_query() + "WHERE te.id = ?", (entry_id,)
        ).fetchone()
    if not row:
        return None
    entry = dict(row)
    entry["day_name"] = DAY_NAMES.get(entry["day_of_week"], "")
    return entry


def find_timetable_clash(
    class_id: int,
    teacher_id: str,
    room_id: int,
    period_id: int,
    day_of_week: int,
    exclude_id: Optional[int] = None,
) -> Optional[str]:
    with get_db() as conn:
        rows = conn.execute(
            _timetable_query()
            + "WHERE te.day_of_week = ? AND te.period_id = ? "
            "AND (te.class_id = ? OR te.teacher_id = ? OR te.room_id = ?)",
            (day_of_week, period_id, class_id, teacher_id, room_id),
        ).fetchall()
    for row in rows:
        if exclude_id is not None and row["id"] == exclude_id:
            continue
        if row["class_id"] == class_id:
            return (
                f"{row['class_name']} already has {row['subject_name']} "
                "in this period."
            )
        if row["teacher_id"] == teacher_id:
            return (
                f"{row['teacher_name']} already teaches {row['class_name']} "
                "in this period."
            )
        if row["room_id"] == room_id:
            return (
                f"{row['room_name']} is already used by "
                f"{row['class_name']} in this period."
            )
    return None


def add_timetable_entry(
    class_id: int,
    subject_id: int,
    teacher_id: str,
    room_id: int,
    period_id: int,
    day_of_week: int,
) -> dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO timetable_entries "
            "(class_id, subject_id, teacher_id, room_id, period_id, "
            "day_of_week) VALUES (?, ?, ?, ?, ?, ?)",
            (class_id, subject_id, teacher_id, room_id, period_id, day_of_week),
        )
        entry_id = cur.lastrowid
    return get_timetable_entry(entry_id)


def delete_timetable_entry(entry_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM timetable_entries WHERE id = ?", (entry_id,))


def get_teacher_schedule(teacher_id: str) -> list[dict[str, Any]]:
    return list_timetable_entries(teacher_id=teacher_id)


# ---------------------------------------------------------------------------
# Kiosk management (multi-kiosk support)
# ---------------------------------------------------------------------------

# Assignments and homework helpers
def create_assignment(
    title: str,
    description: str = "",
    class_id: Optional[int] = None,
    subject_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
    due_date: Optional[str] = None,
) -> dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO assignments (title, description, class_id, subject_id, teacher_id, due_date) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (title, description, class_id, subject_id, teacher_id, due_date),
        )
        aid = cur.lastrowid
    return get_assignment(aid)  # type: ignore[return-value]


def get_assignment(assignment_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT a.*, c.name AS class_name, s.name AS subject_name, "
            "s.code AS subject_code, e.name AS teacher_name "
            "FROM assignments a "
            "LEFT JOIN classes c ON c.id = a.class_id "
            "LEFT JOIN subjects s ON s.id = a.subject_id "
            "LEFT JOIN employees e ON e.id = a.teacher_id "
            "WHERE a.id = ?",
            (assignment_id,),
        ).fetchone()
    return dict(row) if row else None


def list_assignments(
    class_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
    subject_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT a.*, c.name AS class_name, s.name AS subject_name, "
        "s.code AS subject_code, e.name AS teacher_name "
        "FROM assignments a "
        "LEFT JOIN classes c ON c.id = a.class_id "
        "LEFT JOIN subjects s ON s.id = a.subject_id "
        "LEFT JOIN employees e ON e.id = a.teacher_id "
        "WHERE 1=1"
    )
    params: list[Any] = []
    if class_id is not None:
        sql += " AND a.class_id = ?"
        params.append(class_id)
    if teacher_id is not None:
        sql += " AND a.teacher_id = ?"
        params.append(teacher_id)
    if subject_id is not None:
        sql += " AND a.subject_id = ?"
        params.append(subject_id)
    sql += " ORDER BY a.due_date IS NULL, a.due_date, a.created_at DESC"
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def update_assignment(assignment_id: int, **fields: Any) -> None:
    allowed = {"title", "description", "class_id", "subject_id", "teacher_id", "due_date"}
    changes = {k: v for k, v in fields.items() if k in allowed}
    if not changes:
        return
    parts = [f"{k} = ?" for k in changes]
    values = list(changes.values()) + [assignment_id]
    with get_db() as conn:
        conn.execute(
            f"UPDATE assignments SET {', '.join(parts)} WHERE id = ?", values
        )


def delete_assignment(assignment_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM assignment_submissions WHERE assignment_id = ?", (assignment_id,))
        conn.execute("DELETE FROM assignments WHERE id = ?", (assignment_id,))


def get_student_assignments(student_id: str) -> list[dict[str, Any]]:
    # Assignments for classes the student belongs to.
    with get_db() as conn:
        rows = conn.execute(
            "SELECT a.*, c.name AS class_name, s.name AS subject_name, "
            "s.code AS subject_code, e.name AS teacher_name, "
            "sub.id AS submission_id, sub.status AS submission_status, "
            "sub.submitted_at, sub.grade, sub.feedback "
            "FROM assignments a "
            "LEFT JOIN student_classes sc ON sc.class_id = a.class_id "
            "LEFT JOIN classes c ON c.id = a.class_id "
            "LEFT JOIN subjects s ON s.id = a.subject_id "
            "LEFT JOIN employees e ON e.id = a.teacher_id "
            "LEFT JOIN assignment_submissions sub "
            "  ON sub.assignment_id = a.id AND sub.student_id = ? "
            "WHERE a.class_id IS NULL OR sc.student_id = ? "
            "ORDER BY a.due_date IS NULL, a.due_date, a.created_at DESC",
            (student_id, student_id),
        ).fetchall()
    return [dict(row) for row in rows]


def list_submissions(assignment_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT sub.*, e.name AS student_name "
            "FROM assignment_submissions sub "
            "JOIN employees e ON e.id = sub.student_id "
            "WHERE sub.assignment_id = ? ORDER BY e.name",
            (assignment_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def submit_assignment(
    assignment_id: int, student_id: str, content: str = ""
) -> dict[str, Any]:
    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM assignment_submissions WHERE assignment_id = ? AND student_id = ?",
            (assignment_id, student_id),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE assignment_submissions SET content = ?, submitted_at = CURRENT_TIMESTAMP, status = 'submitted' "
                "WHERE id = ?",
                (content, existing["id"]),
            )
            sid = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO assignment_submissions (assignment_id, student_id, content) VALUES (?, ?, ?)",
                (assignment_id, student_id, content),
            )
            sid = cur.lastrowid
    with get_db() as conn:
        row = conn.execute(
            "SELECT sub.*, e.name AS student_name FROM assignment_submissions sub "
            "JOIN employees e ON e.id = sub.student_id WHERE sub.id = ?",
            (sid,),
        ).fetchone()
    return dict(row) if row else {"id": sid}


def grade_submission(
    submission_id: int, grade: Optional[str] = None, feedback: str = "", status: str = "graded"
) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE assignment_submissions SET grade = ?, feedback = ?, status = ? WHERE id = ?",
            (grade, feedback, status, submission_id),
        )


def delete_submissions_for_assignment(assignment_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM assignment_submissions WHERE assignment_id = ?", (assignment_id,))


# Exams, grades, and report cards helpers
def create_exam(
    title: str,
    class_id: Optional[int] = None,
    subject_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
    exam_date: Optional[str] = None,
    max_score: float = 100,
) -> dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO exams (title, class_id, subject_id, teacher_id, exam_date, max_score) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (title, class_id, subject_id, teacher_id, exam_date, max_score),
        )
        eid = cur.lastrowid
    return get_exam(eid)  # type: ignore[return-value]


def get_exam(exam_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT e.*, c.name AS class_name, s.name AS subject_name, "
            "s.code AS subject_code, t.name AS teacher_name "
            "FROM exams e "
            "LEFT JOIN classes c ON c.id = e.class_id "
            "LEFT JOIN subjects s ON s.id = e.subject_id "
            "LEFT JOIN employees t ON t.id = e.teacher_id "
            "WHERE e.id = ?",
            (exam_id,),
        ).fetchone()
    return dict(row) if row else None


def list_exams(
    class_id: Optional[int] = None,
    subject_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT e.*, c.name AS class_name, s.name AS subject_name, "
        "s.code AS subject_code, t.name AS teacher_name "
        "FROM exams e "
        "LEFT JOIN classes c ON c.id = e.class_id "
        "LEFT JOIN subjects s ON s.id = e.subject_id "
        "LEFT JOIN employees t ON t.id = e.teacher_id "
        "WHERE 1=1"
    )
    params: list[Any] = []
    if class_id is not None:
        sql += " AND e.class_id = ?"
        params.append(class_id)
    if subject_id is not None:
        sql += " AND e.subject_id = ?"
        params.append(subject_id)
    if teacher_id is not None:
        sql += " AND e.teacher_id = ?"
        params.append(teacher_id)
    sql += " ORDER BY e.exam_date IS NULL, e.exam_date, e.created_at DESC"
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def update_exam(exam_id: int, **fields: Any) -> None:
    allowed = {"title", "class_id", "subject_id", "teacher_id", "exam_date", "max_score"}
    changes = {k: v for k, v in fields.items() if k in allowed}
    if not changes:
        return
    parts = [f"{k} = ?" for k in changes]
    values = list(changes.values()) + [exam_id]
    with get_db() as conn:
        conn.execute(f"UPDATE exams SET {', '.join(parts)} WHERE id = ?", values)


def delete_exam(exam_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM exam_scores WHERE exam_id = ?", (exam_id,))
        conn.execute("DELETE FROM exams WHERE id = ?", (exam_id,))


def record_exam_score(
    exam_id: int, student_id: str, score: Optional[float] = None, remarks: str = ""
) -> dict[str, Any]:
    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM exam_scores WHERE exam_id = ? AND student_id = ?",
            (exam_id, student_id),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE exam_scores SET score = ?, remarks = ? WHERE id = ?",
                (score, remarks, existing["id"]),
            )
            sid = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO exam_scores (exam_id, student_id, score, remarks) VALUES (?, ?, ?, ?)",
                (exam_id, student_id, score, remarks),
            )
            sid = cur.lastrowid
    with get_db() as conn:
        row = conn.execute(
            "SELECT es.*, e.name AS student_name FROM exam_scores es "
            "JOIN employees e ON e.id = es.student_id WHERE es.id = ?",
            (sid,),
        ).fetchone()
    return dict(row) if row else {"id": sid}


def list_exam_scores(exam_id: int) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT es.*, e.name AS student_name "
            "FROM exam_scores es JOIN employees e ON e.id = es.student_id "
            "WHERE es.exam_id = ? ORDER BY e.name",
            (exam_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_student_report_card(student_id: str) -> list[dict[str, Any]]:
    # Returns exam scores grouped by exam for a student.
    with get_db() as conn:
        rows = conn.execute(
            "SELECT es.score, es.remarks, e.title, e.exam_date, e.max_score, "
            "c.name AS class_name, s.name AS subject_name, s.code AS subject_code, "
            "t.name AS teacher_name "
            "FROM exam_scores es "
            "JOIN exams e ON e.id = es.exam_id "
            "LEFT JOIN classes c ON c.id = e.class_id "
            "LEFT JOIN subjects s ON s.id = e.subject_id "
            "LEFT JOIN employees t ON t.id = e.teacher_id "
            "WHERE es.student_id = ? "
            "ORDER BY e.exam_date IS NULL, e.exam_date, s.name COLLATE NOCASE",
            (student_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def list_students_in_class_with_scores(class_id: int, exam_id: int) -> list[dict[str, Any]]:
    students = get_students_in_class(class_id)
    scores = {s["student_id"]: s for s in list_exam_scores(exam_id)}
    for s in students:
        sc = scores.get(s["id"])
        s["score"] = sc["score"] if sc else None
        s["remarks"] = sc["remarks"] if sc else ""
        s["submission_id"] = sc["id"] if sc else None
    return students


# Learning materials helpers
def create_learning_material(
    title: str,
    original_filename: str,
    stored_path: str,
    description: str = "",
    class_id: Optional[int] = None,
    subject_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
) -> dict[str, Any]:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO learning_materials (title, description, class_id, subject_id, "
            "teacher_id, original_filename, stored_path) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (title, description, class_id, subject_id, teacher_id, original_filename, stored_path),
        )
        mid = cur.lastrowid
    return get_learning_material(mid)  # type: ignore[return-value]


def get_learning_material(material_id: int) -> Optional[dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT m.*, c.name AS class_name, s.name AS subject_name, "
            "s.code AS subject_code, t.name AS teacher_name "
            "FROM learning_materials m "
            "LEFT JOIN classes c ON c.id = m.class_id "
            "LEFT JOIN subjects s ON s.id = m.subject_id "
            "LEFT JOIN employees t ON t.id = m.teacher_id "
            "WHERE m.id = ?",
            (material_id,),
        ).fetchone()
    return dict(row) if row else None


def list_learning_materials(
    class_id: Optional[int] = None,
    subject_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT m.*, c.name AS class_name, s.name AS subject_name, "
        "s.code AS subject_code, t.name AS teacher_name "
        "FROM learning_materials m "
        "LEFT JOIN classes c ON c.id = m.class_id "
        "LEFT JOIN subjects s ON s.id = m.subject_id "
        "LEFT JOIN employees t ON t.id = m.teacher_id "
        "WHERE 1=1"
    )
    params: list[Any] = []
    if class_id is not None:
        sql += " AND (m.class_id IS NULL OR m.class_id = ?)"
        params.append(class_id)
    if subject_id is not None:
        sql += " AND (m.subject_id IS NULL OR m.subject_id = ?)"
        params.append(subject_id)
    if teacher_id is not None:
        sql += " AND m.teacher_id = ?"
        params.append(teacher_id)
    sql += " ORDER BY m.created_at DESC"
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def get_student_materials(student_id: str) -> list[dict[str, Any]]:
    # Materials for classes the student is in, plus whole-school (NULL class_id).
    with get_db() as conn:
        rows = conn.execute(
            "SELECT m.*, c.name AS class_name, s.name AS subject_name, "
            "s.code AS subject_code, t.name AS teacher_name "
            "FROM learning_materials m "
            "LEFT JOIN classes c ON c.id = m.class_id "
            "LEFT JOIN subjects s ON s.id = m.subject_id "
            "LEFT JOIN employees t ON t.id = m.teacher_id "
            "WHERE m.class_id IS NULL OR m.class_id IN ("
            "  SELECT class_id FROM student_classes WHERE student_id = ?"
            ") ORDER BY m.created_at DESC",
            (student_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def delete_learning_material(material_id: int) -> Optional[str]:
    material = get_learning_material(material_id)
    if not material:
        return None
    with get_db() as conn:
        conn.execute("DELETE FROM learning_materials WHERE id = ?", (material_id,))
    return material.get("stored_path")


def create_kiosk(
    name: str,
    location: str,
    device_id: str,
    camera_device: Optional[str] = None,
) -> dict[str, Any]:
    """Create a new kiosk registration."""
    created = _now()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO kiosks (name, location, device_id, camera_device, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, location, device_id, camera_device, created),
        )
        kiosk_id = cur.lastrowid
    # Initialize default settings and status
    upsert_kiosk_settings(
        kiosk_id,
        camera_resolution="640x480",
        camera_fps=30,
        audio_enabled=0,
        welcome_message="",
    )
    set_kiosk_status(kiosk_id, "offline")
    return {
        "id": kiosk_id,
        "name": name,
        "location": location,
        "device_id": device_id,
        "camera_device": camera_device,
        "is_active": 1,
        "created_at": created,
        "last_seen": None,
    }


def _public_kiosk(row: sqlite3.Row) -> dict[str, Any]:
    """Return a kiosk row without its token hash, plus a paired flag."""
    data = dict(row)
    data["paired"] = bool(data.pop("token_hash", None))
    return data


def list_kiosks() -> list[dict[str, Any]]:
    """List all kiosks ordered by name."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM kiosks ORDER BY name"
        ).fetchall()
    return [_public_kiosk(row) for row in rows]


def get_kiosk(kiosk_id: int) -> Optional[dict[str, Any]]:
    """Get a kiosk by ID, without its token hash."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM kiosks WHERE id = ?", (kiosk_id,)
        ).fetchone()
    return _public_kiosk(row) if row else None


def get_kiosk_token_hash(kiosk_id: int) -> Optional[str]:
    """Get the stored pairing token hash for a kiosk."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT token_hash FROM kiosks WHERE id = ?", (kiosk_id,)
        ).fetchone()
    return row["token_hash"] if row else None


def set_kiosk_token(kiosk_id: int, token_hash: Optional[str]) -> None:
    """Store or clear the pairing token hash for a kiosk."""
    with get_db() as conn:
        conn.execute(
            "UPDATE kiosks SET token_hash = ? WHERE id = ?",
            (token_hash, kiosk_id),
        )


def get_kiosk_by_device_id(device_id: str) -> Optional[dict[str, Any]]:
    """Get a kiosk by its device fingerprint."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM kiosks WHERE device_id = ?", (device_id,)
        ).fetchone()
    return dict(row) if row else None


def update_kiosk(kiosk_id: int, **fields: Any) -> None:
    """Update kiosk fields. Allowed: name, location, camera_device, is_active."""
    allowed = {"name", "location", "camera_device", "is_active"}
    changes = {key: value for key, value in fields.items() if key in allowed}
    if not changes:
        return
    assignments = ", ".join(f"{key} = ?" for key in changes)
    with get_db() as conn:
        conn.execute(
            f"UPDATE kiosks SET {assignments} WHERE id = ?",
            [*changes.values(), kiosk_id],
        )


def delete_kiosk(kiosk_id: int) -> None:
    """Delete a kiosk and its settings/status records."""
    with get_db() as conn:
        conn.execute("DELETE FROM kiosk_settings WHERE kiosk_id = ?", (kiosk_id,))
        conn.execute("DELETE FROM kiosk_status WHERE kiosk_id = ?", (kiosk_id,))
        conn.execute("DELETE FROM kiosks WHERE id = ?", (kiosk_id,))


def update_kiosk_heartbeat(kiosk_id: int) -> None:
    """Update the last_seen timestamp for a kiosk."""
    with get_db() as conn:
        conn.execute(
            "UPDATE kiosks SET last_seen = ? WHERE id = ?",
            (_now(), kiosk_id),
        )


def set_kiosk_status(
    kiosk_id: int,
    status: str,
    error_message: Optional[str] = None,
) -> None:
    """Set or update the operational status of a kiosk."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT kiosk_id FROM kiosk_status WHERE kiosk_id = ?",
            (kiosk_id,),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE kiosk_status SET status = ?, last_heartbeat = ?, "
                "error_message = ? WHERE kiosk_id = ?",
                (status, _now(), error_message, kiosk_id),
            )
        else:
            conn.execute(
                "INSERT INTO kiosk_status (kiosk_id, status, last_heartbeat, error_message) "
                "VALUES (?, ?, ?, ?)",
                (kiosk_id, status, _now(), error_message),
            )


def get_kiosk_status(kiosk_id: int) -> Optional[dict[str, Any]]:
    """Get the current status record for a kiosk."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM kiosk_status WHERE kiosk_id = ?", (kiosk_id,)
        ).fetchone()
    return dict(row) if row else None


def upsert_kiosk_settings(kiosk_id: int, **fields: Any) -> None:
    """Create or update kiosk-specific settings."""
    allowed = {
        "camera_device",
        "camera_source",
        "camera_url",
        "camera_resolution",
        "camera_fps",
        "audio_enabled",
        "welcome_message",
        "is_configured",
    }
    changes = {key: value for key, value in fields.items() if key in allowed}
    if not changes:
        return
    with get_db() as conn:
        row = conn.execute(
            "SELECT kiosk_id FROM kiosk_settings WHERE kiosk_id = ?",
            (kiosk_id,),
        ).fetchone()
        if row:
            assignments = ", ".join(f"{key} = ?" for key in changes)
            conn.execute(
                f"UPDATE kiosk_settings SET {assignments} WHERE kiosk_id = ?",
                [*changes.values(), kiosk_id],
            )
        else:
            columns = ", ".join(changes.keys())
            placeholders = ", ".join("?" for _ in changes)
            conn.execute(
                f"INSERT INTO kiosk_settings (kiosk_id, {columns}) "
                f"VALUES (?, {placeholders})",
                [kiosk_id, *changes.values()],
            )


def get_kiosk_settings(kiosk_id: int) -> Optional[dict[str, Any]]:
    """Get kiosk-specific settings."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM kiosk_settings WHERE kiosk_id = ?", (kiosk_id,)
        ).fetchone()
    return dict(row) if row else None
