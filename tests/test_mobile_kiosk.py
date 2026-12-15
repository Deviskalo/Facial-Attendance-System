"""Mobile kiosk check-in: a phone marks attendance from one photo.

The face engine is stubbed, so these tests do not download or load InsightFace.
"""

import base64
import io
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageOps
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine
from backend.auth import hash_password
from backend.mobile_auth import issue_access_token

PHOTO = "data:image/jpeg;base64," + base64.b64encode(b"fake-jpeg-bytes").decode()
BMP = np.zeros((480, 640, 3), dtype=np.uint8)
MATCHED = {"matched": True, "employee_id": "STU100", "distance": 0.12, "confidence": 0.88}


def _analysis(face_count: int) -> dict:
    faces = [
        {"bbox": [10, 10, 110, 110], "det_score": 0.99, "embedding": np.ones(512, np.float32)}
        for _ in range(face_count)
    ]
    return {
        "quality": {
            "ok": face_count == 1,
            "brightness": 120.0,
            "blur": 200.0,
            "face_count": face_count,
            "issues": [] if face_count == 1 else ["No face detected."],
        },
        "faces": faces,
        "frame_size": [640, 480],
    }


@pytest.fixture
def kiosk(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "mobile-kiosk.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(face_engine, "EMBEDDING_IDS_PATH", tmp_path / "ids.json")
    monkeypatch.setenv("MOBILE_API_ALLOW_HTTP", "1")

    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")
    db.create_employee("STU100", "Avery Mensah", "Form 2", role="STUDENT", consent_given=1)
    operator = db.create_mobile_user(
        "kiosk.operator", "Kiosk Operator", hash_password("secret-pass"), "operator"
    )
    reviewer = db.create_mobile_user(
        "kiosk.reviewer", "Kiosk Reviewer", hash_password("secret-pass"), "reviewer"
    )
    operator_token, _ = issue_access_token(operator["id"])
    reviewer_token, _ = issue_access_token(reviewer["id"])

    from backend import main

    with TestClient(main.app) as client:
        yield {
            "client": client,
            "main": main,
            "operator": operator_token,
            "reviewer": reviewer_token,
        }


def _stub_engine(kiosk, monkeypatch, face_count=1, match=None):
    main = kiosk["main"]
    monkeypatch.setattr(main, "decode_image", lambda _raw: BMP)
    monkeypatch.setattr(main, "analyze_frame", lambda _frame: _analysis(face_count))
    monkeypatch.setattr(main, "match_embedding", lambda _emb: dict(match or MATCHED))


def _post(kiosk, token, image=PHOTO):
    return kiosk["client"].post(
        "/api/v1/mobile/kiosk/check-in",
        headers={"Authorization": f"Bearer {token}"},
        json={"image": image},
    )


def test_recognized_face_marks_check_in(kiosk, monkeypatch):
    _stub_engine(kiosk, monkeypatch)

    response = _post(kiosk, kiosk["operator"])

    assert response.status_code == 200
    body = response.json()
    assert body["result"] == "CHECK_IN"
    assert body["name"] == "Avery Mensah"
    assert body["employee_id"] == "STU100"
    assert body["logged"] is True
    assert db.last_log_for_employee("STU100") is not None


def test_second_scan_reports_already_marked(kiosk, monkeypatch):
    _stub_engine(kiosk, monkeypatch)

    _post(kiosk, kiosk["operator"])
    response = _post(kiosk, kiosk["operator"])

    assert response.status_code == 200
    assert response.json()["result"] == "ALREADY_MARKED"
    assert response.json()["logged"] is False


def test_unknown_face_is_not_logged(kiosk, monkeypatch):
    _stub_engine(
        kiosk,
        monkeypatch,
        match={"matched": False, "employee_id": None, "distance": 0.9, "confidence": 0.1},
    )

    response = _post(kiosk, kiosk["operator"])

    assert response.status_code == 200
    assert response.json()["result"] == "UNKNOWN"
    assert db.last_log_for_employee("STU100") is None


def test_two_faces_are_rejected(kiosk, monkeypatch):
    _stub_engine(kiosk, monkeypatch, face_count=2)

    response = _post(kiosk, kiosk["operator"])

    assert response.status_code == 200
    assert response.json()["result"] == "MULTIPLE_FACES"


def test_reviewer_role_cannot_use_the_kiosk(kiosk, monkeypatch):
    _stub_engine(kiosk, monkeypatch)
    assert _post(kiosk, kiosk["reviewer"]).status_code == 403


def test_missing_token_and_bad_photo_are_rejected(kiosk, monkeypatch):
    monkeypatch.setattr(kiosk["main"], "decode_image", lambda _raw: None)

    body = {"image": PHOTO}
    assert kiosk["client"].post("/api/v1/mobile/kiosk/check-in", json=body).status_code == 401
    assert _post(kiosk, kiosk["operator"], "not-a-data-url").status_code == 400
    assert _post(kiosk, kiosk["operator"]).status_code == 400


def _jpeg_with_orientation(orientation: int) -> bytes:
    pixels = np.zeros((32, 64, 3), dtype=np.uint8)
    pixels[:, :32] = (255, 0, 0)
    pixels[:16, 32:] = (0, 255, 0)
    pixels[16:, 32:] = (0, 0, 255)
    exif = Image.Exif()
    exif[0x0112] = orientation
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, "JPEG", exif=exif.tobytes())
    return buffer.getvalue()


@pytest.mark.parametrize("orientation", range(1, 9))
def test_decode_image_turns_photo_upright(orientation):
    raw = _jpeg_with_orientation(orientation)
    expected = np.array(
        ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    )[:, :, ::-1]

    frame = face_engine.decode_image(raw)

    assert frame is not None
    assert frame.shape == expected.shape
    assert np.abs(frame.astype(int) - expected.astype(int)).mean() < 12


def test_decode_image_keeps_plain_photo_and_rejects_garbage():
    plain = _jpeg_with_orientation(1)
    frame = face_engine.decode_image(plain)
    assert frame is not None
    assert frame.shape == (32, 64, 3)
    assert face_engine.decode_image(b"not-an-image") is None
