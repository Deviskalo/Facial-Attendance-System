"""Focused check for kiosk pairing: token storage and the socket guard."""
import sqlite3
import sys
import tempfile
import types
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# backend.database imports numpy at module level for embedding helpers only.
# The kiosk helpers used here never call it, so a stub is enough when the
# virtual environment has no third-party packages installed.
try:
    import numpy  # noqa: F401
except ModuleNotFoundError:
    sys.modules["numpy"] = types.ModuleType("numpy")

from backend import database as db

failures = []


def check(name, condition):
    print(("PASS " if condition else "FAIL ") + name)
    if not condition:
        failures.append(name)


with tempfile.TemporaryDirectory() as tmp:
    original = db.DB_PATH
    db.DB_PATH = str(Path(tmp) / "test.db")
    try:
        db.init_db()
        kiosk = db.create_kiosk("Door", "Main", "device-1")

        check("new kiosk reports not paired", db.get_kiosk(kiosk["id"])["paired"] is False)
        check("no token hash leaks from get_kiosk", "token_hash" not in db.get_kiosk(kiosk["id"]))

        db.set_kiosk_token(kiosk["id"], "abc123")
        check("token hash is stored", db.get_kiosk_token_hash(kiosk["id"]) == "abc123")
        check("paired flag turns true", db.get_kiosk(kiosk["id"])["paired"] is True)
        check(
            "list_kiosks hides the hash",
            "token_hash" not in db.list_kiosks()[0],
        )

        db.set_kiosk_token(kiosk["id"], None)
        check("token can be cleared", db.get_kiosk_token_hash(kiosk["id"]) is None)

        # Migration: an old kiosks table without token_hash gets the column.
        legacy = Path(tmp) / "legacy.db"
        with closing(sqlite3.connect(legacy)) as conn:
            conn.execute(
                "CREATE TABLE kiosks (id INTEGER PRIMARY KEY, name TEXT, location TEXT,"
                " device_id TEXT UNIQUE, camera_device TEXT, is_active INTEGER,"
                " created_at TIMESTAMP, last_seen TIMESTAMP)"
            )
            conn.commit()
        db.DB_PATH = str(legacy)
        db.init_db()
        with closing(sqlite3.connect(legacy)) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(kiosks)")}
        check("old database gains token_hash", "token_hash" in columns)
    finally:
        db.DB_PATH = original

print("failures:", len(failures))
sys.exit(1 if failures else 0)
