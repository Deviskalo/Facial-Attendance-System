from __future__ import annotations

import asyncio
import base64
import binascii
import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import cv2
from fastapi import (
    FastAPI,
    Form,
    File,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from openpyxl import Workbook
from starlette.middleware.sessions import SessionMiddleware

from backend import database as db
from backend import backups
from backend.database import (
    create_kiosk,
    delete_kiosk,
    get_kiosk,
    get_kiosk_settings,
    get_kiosk_status,
    get_kiosk_token_hash,
    list_kiosks,
    set_kiosk_status,
    set_kiosk_token,
    upsert_kiosk_settings,
    update_kiosk,
    update_kiosk_heartbeat,
)
from backend.attendance import evaluate_recognition
from backend.auth import (
    ADMIN_PASSWORD_KEY,
    admin_password_configured,
    check_admin_password,
    is_admin,
    load_or_create_session_secret,
    require_admin_redirect,
    hash_password,
    set_admin_password,
    verify_password,
)
from backend.config import (
    DESKTOP_MODE,
    FACES_DIR,
    MATERIALS_DIR,
    POSE_INSTRUCTIONS,
    POSE_LABELS,
    ROOT_DIR,
    ensure_directories,
)
from backend.face_engine import (
    analyze_frame,
    crop_face,
    decode_image,
    find_duplicate,
    is_face_engine_ready,
    match_embedding,
    preview_matches,
    rebuild_match_cache,
)
from backend.mobile_auth import (
    ACCESS_TOKEN_LIFETIME,
    authenticate_bearer_token,
    authenticate_mobile_user,
    check_login_rate_limit,
    clear_login_failures,
    issue_access_token,
    mobile_user_payload,
    record_login_failure,
    require_mobile_role,
    require_secure_mobile_transport,
    token_hash,
    utc_timestamp,
)
from backend.mobile_discovery import close_local_mobile_discovery, start_local_mobile_discovery
from backend.mobile_tunnel import CloudflareQuickTunnel, is_quick_tunnel_host

ensure_directories()
db.init_db()
rebuild_match_cache()

logger = logging.getLogger(__name__)
backup_operation_lock = asyncio.Lock()
_backup_export_tickets: dict[str, tuple[Path, float]] = {}
_backup_export_tickets_lock = threading.Lock()


def _backup_preferences() -> tuple[bool, int, int, str]:
    settings = db.get_all_settings()
    enabled = settings.get("automatic_backups_enabled", "true").lower() == "true"
    interval_hours = int(settings.get("backup_interval_hours", "24"))
    retention_count = int(settings.get("backup_retention_count", "14"))
    directory = settings.get("backup_directory") or str(backups.BACKUPS_DIR)
    return enabled, interval_hours, retention_count, directory


def consume_desktop_backup_export(ticket: str) -> Path:
    if not DESKTOP_MODE:
        raise RuntimeError("Desktop backup export is not available.")

    now = time.monotonic()
    with _backup_export_tickets_lock:
        expired = [
            key for key, (_, expires_at) in _backup_export_tickets.items()
            if expires_at <= now
        ]
        for key in expired:
            del _backup_export_tickets[key]
        export = _backup_export_tickets.pop(ticket, None)

    if export is None:
        raise ValueError("This backup export request has expired. Please try again.")
    archive, _ = export
    if not archive.is_file():
        raise FileNotFoundError("The backup archive is no longer available.")
    return archive


async def _automatic_backup_loop() -> None:
    while True:
        try:
            enabled, interval_hours, retention_count, directory = _backup_preferences()
            if not enabled:
                await asyncio.sleep(60)
                continue
            latest = backups.latest_backup(directory)
            due = latest is None or (
                datetime.now().timestamp() - latest.stat().st_mtime
                >= interval_hours * 60 * 60
            )
            if due:
                async with backup_operation_lock:
                    archive = await asyncio.to_thread(backups.create_backup, directory)
                    await asyncio.to_thread(
                        backups.prune_backups, directory, retention_count
                    )
                logger.info("Created automatic local backup: %s", archive)
                continue
            remaining = interval_hours * 60 * 60 - (
                datetime.now().timestamp() - latest.stat().st_mtime
            )
            await asyncio.sleep(min(60, max(1, remaining)))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Automatic local backup failed; retrying in 60 seconds.")
            await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.debug("Starting automatic backups for %s.", app.title)
    discovery = None
    tunnel: CloudflareQuickTunnel | None = None
    if os.environ.get("MOBILE_TLS_ENABLED") == "1":
        try:
            discovery = await start_local_mobile_discovery()
        except Exception:
            logger.exception(
                "Could not advertise the local HTTPS mobile service. "
                "The server is running, but automatic app discovery is unavailable."
            )
    elif os.environ.get("MOBILE_TUNNEL_ENABLED") == "1":
        target = os.environ.get("MOBILE_TUNNEL_TARGET", "").strip()
        if target:
            try:
                tunnel = CloudflareQuickTunnel(target)
                tunnel_url = await tunnel.start()
                print(f"Mobile tunnel {tunnel_url}", flush=True)
                try:
                    discovery = await start_local_mobile_discovery(
                        tunnel_url=tunnel_url
                    )
                except Exception:
                    logger.exception(
                        "Could not advertise the mobile tunnel on this Wi-Fi. "
                        "The tunnel is running, but the app cannot find it automatically."
                    )
            except Exception as exc:
                logger.exception("Could not start the Cloudflare mobile tunnel.")
                print(
                    "Mobile HTTPS tunnel unavailable. "
                    f"The server is still running on this network. ({exc})",
                    flush=True,
                )
    backup_task = asyncio.create_task(_automatic_backup_loop())
    try:
        yield
    finally:
        backup_task.cancel()
        try:
            await backup_task
        except asyncio.CancelledError:
            pass
        await close_local_mobile_discovery(discovery)
        if tunnel is not None:
            await tunnel.stop()


app = FastAPI(
    title="Face Attendance Kiosk", docs_url=None, redoc_url=None, lifespan=lifespan
)
app.add_middleware(
    SessionMiddleware,
    secret_key=load_or_create_session_secret(),
    session_cookie="kiosk_admin",
    https_only=os.environ.get("SESSION_COOKIE_SECURE") == "1",
    same_site="lax",
    max_age=60 * 60 * 12,
)


@app.middleware("http")
async def restrict_public_tunnel(request: Request, call_next):
    """A public Cloudflare tunnel may only reach the mobile API."""
    if is_quick_tunnel_host(request.url.hostname):
        path = request.url.path
        if (
            not path.startswith("/api/v1/mobile/")
            or ".." in path.split("/")
            or "\\" in path
        ):
            return JSONResponse({"detail": "Not found."}, status_code=404)
    return await call_next(request)

templates = Jinja2Templates(directory=str(ROOT_DIR / "frontend" / "templates"))
app.mount("/static", StaticFiles(directory=str(ROOT_DIR / "frontend" / "static")), name="static")


class ActivityHub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.recent: list[dict[str, Any]] = []

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)
        await ws.send_json({"type": "history", "events": self.recent[-50:]})

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def broadcast(self, event: dict[str, Any]) -> None:
        event = {**event, "ts": event.get("ts") or datetime.now().isoformat(sep=" ", timespec="seconds")}
        self.recent.append(event)
        self.recent = self.recent[-200:]
        stale = []
        for client in list(self.clients):
            try:
                await client.send_json({"type": "event", "event": event})
            except Exception:
                stale.append(client)
        for client in stale:
            self.clients.discard(client)


hub = ActivityHub()
_last_unknown_broadcast = 0.0


def _render(
    request: Request,
    name: str,
    extra: Optional[dict[str, Any]] = None,
    status_code: int = 200,
) -> HTMLResponse:
    ctx = extra or {}
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def _deny_api(request: Request) -> Optional[JSONResponse]:
    if not is_admin(request):
        return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return None


def _security_headers(response: JSONResponse) -> JSONResponse:
    """Add security headers to every JSON API response."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    return response


def _mobile_admin_csrf_token(request: Request) -> str:
    token = request.session.get("mobile_user_csrf")
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        request.session["mobile_user_csrf"] = token
    return token


def _verify_mobile_admin_csrf(request: Request, supplied: str) -> None:
    expected = request.session.get("mobile_user_csrf")
    if not isinstance(expected, str) or not secrets.compare_digest(expected, supplied):
        raise HTTPException(status_code=403, detail="Invalid form security token.")


def _decode_data_url(image: str) -> bytes:
    if "," in image:
        image = image.split(",", 1)[1]
    return base64.b64decode(image)


def _face_payload(faces: list, color: str, extra: Optional[dict] = None) -> list[dict]:
    packed = []
    for face in faces:
        item = {"bbox": face["bbox"], "color": color, **(extra or {})}
        packed.append(item)
    return packed


def _public_settings() -> dict[str, str]:
    data = db.get_all_settings()
    data.pop(ADMIN_PASSWORD_KEY, None)
    return data


def _clean_kiosk_settings_payload(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Settings must be a JSON object.")
    cleaned: dict[str, Any] = {}
    if "camera_device" in data:
        device = str(data.get("camera_device") or "").strip()
        if len(device) > 200:
            raise HTTPException(400, "Camera device must be 200 characters or fewer.")
        cleaned["camera_device"] = device or None
    if "camera_source" in data:
        source = str(data.get("camera_source") or "").strip().lower()
        if source not in {"", "device", "url"}:
            raise HTTPException(
                400,
                "Choose the system camera setting, a device camera, or a network camera URL.",
            )
        cleaned["camera_source"] = source or None
    if "camera_url" in data:
        url = str(data.get("camera_url") or "").strip()
        if len(url) > 500:
            raise HTTPException(400, "Camera URL must be 500 characters or fewer.")
        cleaned["camera_url"] = _normalize_camera_url(url) or None
    if (
        cleaned.get("camera_source") == "url"
        and "camera_url" in cleaned
        and not cleaned.get("camera_url")
    ):
        raise HTTPException(400, "Enter the network camera URL for this kiosk.")
    if "camera_resolution" in data:
        resolution = str(data.get("camera_resolution") or "640x480").strip()
        if resolution not in {"640x480", "1280x720", "1920x1080"}:
            raise HTTPException(400, "Choose 640x480, 1280x720, or 1920x1080.")
        cleaned["camera_resolution"] = resolution
    if "camera_fps" in data:
        try:
            fps = int(data.get("camera_fps"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "Frames per second must be a whole number.") from exc
        if not 1 <= fps <= 60:
            raise HTTPException(400, "Frames per second must be between 1 and 60.")
        cleaned["camera_fps"] = fps
    if "audio_enabled" in data:
        try:
            audio = int(data.get("audio_enabled"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "Audio must be on or off.") from exc
        if audio not in (0, 1):
            raise HTTPException(400, "Audio must be on or off.")
        cleaned["audio_enabled"] = audio
    if "welcome_message" in data:
        message = str(data.get("welcome_message") or "").strip()
        if len(message) > 200:
            raise HTTPException(400, "Welcome message must be 200 characters or fewer.")
        cleaned["welcome_message"] = message
    return cleaned


def _normalize_camera_url(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(
            400, "Camera URL must be a valid http:// or https:// address."
        )
    return url


def _kiosk_camera_settings(kiosk_id: Optional[int] = None) -> dict[str, Any]:
    settings = db.get_all_settings()
    merged: dict[str, Any] = {
        "camera_enabled": settings.get("camera_enabled", "true"),
        "camera_source": settings.get("camera_source", "device"),
        "camera_device_id": settings.get("camera_device_id", ""),
        "camera_url": settings.get("camera_url", ""),
        "camera_resolution": "1280x720",
        "camera_fps": None,
        "audio_enabled": None,
        "welcome_message": "",
    }
    if kiosk_id is not None:
        kiosk_settings = get_kiosk_settings(kiosk_id) or {}
    else:
        kiosk_settings = {}
    if kiosk_settings.get("is_configured"):
        kiosk_source = str(kiosk_settings.get("camera_source") or "").strip().lower()
        if kiosk_source == "device":
            merged["camera_source"] = "device"
            if kiosk_settings.get("camera_device"):
                merged["camera_device_id"] = kiosk_settings["camera_device"]
        elif kiosk_source == "url":
            merged["camera_source"] = "url"
            if kiosk_settings.get("camera_url"):
                merged["camera_url"] = kiosk_settings["camera_url"]
        if kiosk_settings.get("camera_resolution"):
            merged["camera_resolution"] = kiosk_settings["camera_resolution"]
        if kiosk_settings.get("camera_fps") is not None:
            merged["camera_fps"] = kiosk_settings["camera_fps"]
        if kiosk_settings.get("audio_enabled") is not None:
            merged["audio_enabled"] = kiosk_settings["audio_enabled"]
        if kiosk_settings.get("welcome_message"):
            merged["welcome_message"] = kiosk_settings["welcome_message"]
    return merged


async def _require_ws_admin(ws: WebSocket) -> bool:
    try:
        admin = bool(ws.session.get("admin"))
    except Exception:
        admin = False
    if not admin:
        await ws.close(code=1008)
        return False
    return True


def _hash_kiosk_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _kiosk_token_matches(kiosk_id: int, token: str) -> bool:
    if not token or len(token) > 512:
        return False
    stored = get_kiosk_token_hash(kiosk_id)
    kiosk = get_kiosk(kiosk_id)
    if not stored or not kiosk or not kiosk.get("is_active"):
        return False
    return secrets.compare_digest(stored, _hash_kiosk_token(token))


async def _authenticate_kiosk_socket(
    ws: WebSocket, kiosk_id: Optional[int]
) -> bool:
    """Allow an admin session, or a kiosk token sent in the first message.

    The token travels in the first socket message, not in the URL, so it does
    not appear in server request logs or browser history.
    """
    try:
        admin = bool(ws.session.get("admin"))
    except Exception:
        admin = False

    if admin:
        await ws.accept()
        await ws.send_json({"type": "auth", "ok": True})
        return True

    if kiosk_id is None:
        await ws.accept()
        await ws.close(code=1008)
        return False

    await ws.accept()
    try:
        first = await asyncio.wait_for(ws.receive_text(), timeout=15)
        payload = json.loads(first)
    except (asyncio.TimeoutError, json.JSONDecodeError, WebSocketDisconnect, RuntimeError):
        await ws.close(code=1008)
        return False

    token = payload.get("token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not _kiosk_token_matches(kiosk_id, token):
        await ws.send_json({"type": "auth", "ok": False})
        await ws.close(code=1008)
        return False

    await ws.send_json({"type": "auth", "ok": True})
    return True


@app.get("/", response_class=HTMLResponse)
async def root(request: Request) -> HTMLResponse:
    return _render(request, "public/home.html")


@app.get("/about", response_class=HTMLResponse)
async def about(request: Request) -> HTMLResponse:
    return _render(request, "public/about.html")


@app.get("/privacy", response_class=HTMLResponse)
async def privacy(request: Request) -> HTMLResponse:
    return _render(request, "public/privacy.html")


@app.get("/terms", response_class=HTMLResponse)
async def terms(request: Request) -> HTMLResponse:
    return _render(request, "public/terms.html")


@app.get("/download", response_class=HTMLResponse)
async def download(request: Request) -> HTMLResponse:
    return _render(request, "public/download.html")


MOBILE_RELEASE_PATH = ROOT_DIR / "mobile" / "latest-build.json"


def _mobile_release_info() -> dict[str, Any]:
    """Return the latest Android APK link for the public download page.

    The link comes from the MOBILE_APK_URL environment variable, or from
    mobile/latest-build.json when that variable is empty. Only HTTPS links
    are accepted.
    """
    data: dict[str, Any] = {}
    try:
        loaded = json.loads(MOBILE_RELEASE_PATH.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded
    except (OSError, ValueError):
        data = {}

    raw_url = os.environ.get("MOBILE_APK_URL") or data.get("download_url") or ""
    url = raw_url.strip() if isinstance(raw_url, str) else ""
    available = url.startswith("https://") and len(url) <= 2000
    return {
        "available": available,
        "download_url": url if available else None,
        "build_id": data.get("build_id") if available else None,
        "built_at": data.get("built_at") if available else None,
        "notes": data.get("notes") if available else None,
        "project_url": "https://expo.dev/accounts/iskalo/projects/face-attendance/builds",
    }


@app.get("/api/v1/mobile/app")
async def mobile_api_app_release() -> dict[str, Any]:
    return _mobile_release_info()


@app.get("/api/v1/mobile/health")
async def mobile_api_health() -> dict[str, Any]:
    return {
        "status": "ok",
        "api_version": "1",
        "server_name": "Face Attendance Host",
        "recognition_ready": is_face_engine_ready(),
    }


@app.post("/api/v1/mobile/auth/login")
async def mobile_api_login(request: Request) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    username = payload.get("username")
    password = payload.get("password")
    if (
        not isinstance(username, str)
        or not 1 <= len(username.strip()) <= 64
        or not isinstance(password, str)
        or not 1 <= len(password) <= 256
    ):
        raise HTTPException(400, "Username or password is invalid.")

    client_host = request.client.host if request.client else "unknown"
    check_login_rate_limit(client_host)
    user = await asyncio.to_thread(
        authenticate_mobile_user, username.strip(), password
    )
    if not user:
        record_login_failure(client_host)
        raise HTTPException(401, "Invalid username or password.")
    clear_login_failures(client_host)

    access_token, expires_at = issue_access_token(user["id"])
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_at": expires_at,
        "expires_in": int(ACCESS_TOKEN_LIFETIME.total_seconds()),
        "user": mobile_user_payload(user),
    }


@app.post("/api/v1/mobile/auth/logout")
async def mobile_api_logout(request: Request) -> dict[str, bool]:
    require_secure_mobile_transport(request)
    _, hashed_token = authenticate_bearer_token(request)
    db.revoke_mobile_access_token(hashed_token, utc_timestamp())
    return {"ok": True}


@app.get("/api/v1/mobile/me")
async def mobile_api_me(request: Request) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    return mobile_user_payload(user)


@app.patch("/api/v1/mobile/me")
async def mobile_api_update_me(request: Request) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    display_name = payload.get("display_name")
    if not isinstance(display_name, str):
        raise HTTPException(400, "display_name is required.")
    display_name = " ".join(display_name.split())
    if not display_name or len(display_name) > 100:
        raise HTTPException(
            400, "Display name is required and must be 100 characters or fewer."
        )

    db.update_mobile_user(user["id"], display_name=display_name)
    updated = db.get_mobile_user(user["id"]) or {**user, "display_name": display_name}
    return mobile_user_payload(updated)


@app.post("/api/v1/mobile/me/password")
async def mobile_api_change_password(request: Request) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    current_password = payload.get("current_password")
    new_password = payload.get("new_password")
    if not isinstance(current_password, str) or not current_password:
        raise HTTPException(400, "current_password is required.")
    if not isinstance(new_password, str) or not 12 <= len(new_password) <= 256:
        raise HTTPException(400, "New password must be 12–256 characters.")
    if current_password == new_password:
        raise HTTPException(400, "Choose a password that differs from the current one.")

    stored = db.get_mobile_user(user["id"])
    if not stored or not verify_password(current_password, stored["password_hash"]):
        raise HTTPException(400, "Current password is not correct.")

    password_hash = await asyncio.to_thread(hash_password, new_password)
    db.update_mobile_user(user["id"], password_hash=password_hash)
    db.revoke_mobile_user_tokens(user["id"], utc_timestamp())
    access_token, expires_at = issue_access_token(user["id"])
    return {
        "ok": True,
        "access_token": access_token,
        "token_type": "bearer",
        "expires_at": expires_at,
    }


@app.get("/api/v1/mobile/classes")
async def mobile_api_classes(request: Request) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    authenticate_bearer_token(request)
    classes = await asyncio.to_thread(db.list_classes)
    return {"items": [{"id": item["id"], "name": item["name"]} for item in classes]}


@app.get("/api/v1/mobile/me/classes")
async def mobile_api_my_classes(request: Request) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    linked_employee_id = user.get("linked_employee_id")
    if not linked_employee_id:
        return {"items": [], "linked_employee_id": None}
    classes = await asyncio.to_thread(db.get_teacher_classes, linked_employee_id)
    return {
        "items": [{"id": item["id"], "name": item["name"]} for item in classes],
        "linked_employee_id": linked_employee_id,
    }


def _validate_mobile_date(value: Optional[str], field: str) -> Optional[str]:
    if value is None:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise HTTPException(400, f"{field} must use YYYY-MM-DD format.") from exc
    if parsed.strftime("%Y-%m-%d") != value:
        raise HTTPException(400, f"{field} must use YYYY-MM-DD format.")
    return value


def _validate_mobile_role(role: Optional[str]) -> Optional[str]:
    if role is None:
        return None
    normalized = role.strip().upper()
    if normalized not in {"STUDENT", "TEACHER", "STAFF", "EMPLOYEE"}:
        raise HTTPException(400, "role must be STUDENT, TEACHER, STAFF, or EMPLOYEE.")
    return normalized


def _validate_mobile_pagination(limit: int, offset: int) -> None:
    if not 1 <= limit <= 100:
        raise HTTPException(400, "limit must be between 1 and 100.")
    if not 0 <= offset <= 100000:
        raise HTTPException(400, "offset must be between 0 and 100000.")


@app.get("/api/v1/mobile/dashboard")
async def mobile_api_dashboard(
    request: Request, date: Optional[str] = None
) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    authenticate_bearer_token(request)
    selected_date = _validate_mobile_date(date, "date") or datetime.now().strftime(
        "%Y-%m-%d"
    )
    return {
        "date": selected_date,
        "metrics": db.dashboard_metrics(selected_date),
        "classes": db.query_daily_class_summary(selected_date),
    }


@app.get("/api/v1/mobile/people")
async def mobile_api_people(
    request: Request,
    role: Optional[str] = None,
    search: Optional[str] = None,
    class_id: Optional[int] = None,
    active_only: bool = True,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    authenticate_bearer_token(request)
    _validate_mobile_pagination(limit, offset)
    normalized_role = _validate_mobile_role(role)
    normalized_search = search.strip() if search and search.strip() else None
    if normalized_search and len(normalized_search) > 100:
        raise HTTPException(400, "search must be 100 characters or fewer.")
    if class_id is not None and class_id < 1:
        raise HTTPException(400, "class_id must be a positive integer.")
    if class_id is not None and normalized_role not in {None, "STUDENT"}:
        raise HTTPException(400, "class_id can only be combined with the STUDENT role.")
    people, total = db.query_mobile_people(
        normalized_role,
        normalized_search,
        class_id,
        active_only,
        limit,
        offset,
    )
    return {"items": people, "total": total, "limit": limit, "offset": offset}


@app.get("/api/v1/mobile/attendance")
async def mobile_api_attendance(
    request: Request,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    person_id: Optional[str] = None,
    role: Optional[str] = None,
    event_type: Optional[str] = None,
    status: Optional[str] = None,
    class_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    authenticate_bearer_token(request)
    _validate_mobile_pagination(limit, offset)
    selected_start = _validate_mobile_date(start_date, "start_date")
    selected_end = _validate_mobile_date(end_date, "end_date")
    if selected_start and selected_end and selected_start > selected_end:
        raise HTTPException(400, "start_date must be on or before end_date.")
    normalized_role = _validate_mobile_role(role)
    if person_id is not None and (not person_id.strip() or len(person_id) > 64):
        raise HTTPException(400, "person_id must be 1–64 characters.")
    if event_type is not None:
        event_type = event_type.upper()
        if event_type not in {"CHECK_IN", "CHECK_OUT"}:
            raise HTTPException(400, "event_type must be CHECK_IN or CHECK_OUT.")
    if status is not None:
        status = status.upper()
        if status not in {"ON_TIME", "LATE", "MANUAL"}:
            raise HTTPException(400, "status must be ON_TIME, LATE, or MANUAL.")
    if class_id is not None and class_id < 1:
        raise HTTPException(400, "class_id must be a positive integer.")
    if class_id is not None and normalized_role not in {None, "STUDENT"}:
        raise HTTPException(400, "class_id can only be combined with the STUDENT role.")
    records, total = db.query_mobile_attendance(
        selected_start,
        selected_end,
        person_id.strip() if person_id else None,
        normalized_role,
        event_type,
        status,
        class_id,
        limit,
        offset,
    )
    return {"items": records, "total": total, "limit": limit, "offset": offset}


@app.post("/api/v1/mobile/attendance")
async def mobile_api_mark_attendance(request: Request) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    require_mobile_role(user, "operator")

    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    emp_id = str(payload.get("employee_id") or "").strip()
    if not emp_id:
        raise HTTPException(400, "employee_id is required.")
    if not db.get_employee(emp_id):
        raise HTTPException(400, "Unknown employee.")

    event_type = str(payload.get("event_type") or "CHECK_IN").upper()
    if event_type not in {"CHECK_IN", "CHECK_OUT"}:
        raise HTTPException(400, "event_type must be CHECK_IN or CHECK_OUT.")

    status = str(payload.get("status") or "MANUAL").upper()
    if status not in {"ON_TIME", "LATE", "MANUAL"}:
        raise HTTPException(400, "status must be ON_TIME, LATE, or MANUAL.")

    confidence = payload.get("confidence")
    if confidence is not None:
        try:
            confidence = float(confidence)
            if not 0.0 <= confidence <= 1.0:
                raise ValueError
        except (ValueError, TypeError):
            raise HTTPException(400, "confidence must be between 0 and 1.")

    record = db.insert_log(emp_id, event_type, status, confidence)
    return {"ok": True, "record": record}


@app.post("/api/v1/mobile/people")
async def mobile_api_create_person(request: Request) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    require_mobile_role(user, "admin")

    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    name = str(payload.get("name") or "").strip()
    department = str(payload.get("department") or "").strip()
    role = str(payload.get("role") or "EMPLOYEE").upper()
    emp_id = str(payload.get("employee_id") or "").strip()
    consent = 1 if str(payload.get("consent_given") or "").lower() in ("1", "true", "yes") else 0

    if not name:
        raise HTTPException(400, "name is required.")
    if role not in {"STUDENT", "TEACHER", "STAFF", "EMPLOYEE"}:
        raise HTTPException(400, "role must be STUDENT, TEACHER, STAFF, or EMPLOYEE.")
    if role != "STUDENT" and not department:
        raise HTTPException(400, "department is required for non-student roles.")

    if not emp_id:
        emp_id = db.next_employee_id()
    if db.get_employee(emp_id):
        raise HTTPException(400, f"Employee ID {emp_id} already exists.")

    person = db.create_employee(emp_id, name, department, role=role, consent_given=consent)
    return {"ok": True, "person": person}


@app.patch("/api/v1/mobile/people/{emp_id}")
async def mobile_api_update_person(request: Request, emp_id: str) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    require_mobile_role(user, "admin")

    if not db.get_employee(emp_id):
        raise HTTPException(404, "Person not found.")

    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    fields = {}
    if "name" in payload:
        name = str(payload["name"]).strip()
        if not name:
            raise HTTPException(400, "name cannot be empty.")
        fields["name"] = name
    if "department" in payload:
        fields["department"] = str(payload["department"]).strip()
    if "role" in payload:
        role = str(payload["role"]).upper()
        if role not in {"STUDENT", "TEACHER", "STAFF", "EMPLOYEE"}:
            raise HTTPException(400, "role must be STUDENT, TEACHER, STAFF, or EMPLOYEE.")
        fields["role"] = role
    if "is_active" in payload:
        fields["is_active"] = 1 if payload["is_active"] else 0
    if "consent_given" in payload:
        fields["consent_given"] = 1 if payload["consent_given"] else 0

    if not fields:
        raise HTTPException(400, "At least one field is required.")

    db.update_employee(emp_id, **fields)
    if "is_active" in fields:
        rebuild_match_cache()
    return {"ok": True, "person": db.get_employee(emp_id)}


@app.post("/api/v1/mobile/attendance/{log_id}/correct")
async def mobile_api_correct_attendance(
    request: Request, log_id: int
) -> dict[str, Any]:
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    require_mobile_role(user, "operator")

    log = db.get_log(log_id)
    if not log:
        raise HTTPException(404, "Attendance record not found.")

    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "A reason is required for attendance corrections.")
    if len(reason) > 500:
        raise HTTPException(400, "Correction reason must be 500 characters or fewer.")

    fields = {}
    for key in ("timestamp", "event_type", "status"):
        if key in payload:
            fields[key] = payload[key]

    if not fields:
        raise HTTPException(400, "At least one attendance field is required.")

    db.update_log(log_id, reason=reason, **fields)
    return {"ok": True}


MOBILE_KIOSK_MAX_IMAGE_BYTES = 6 * 1024 * 1024


@app.post("/api/v1/mobile/kiosk/check-in")
async def mobile_api_kiosk_check_in(request: Request) -> dict[str, Any]:
    """Mark attendance from a phone camera frame.

    A paired kiosk sends frames over a socket. This endpoint gives the mobile
    app the same check-in for one photo, so a busy school can open a second
    kiosk on a phone.
    """
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    require_mobile_role(user, "operator")

    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    image = payload.get("image")
    if not isinstance(image, str) or not image.strip():
        raise HTTPException(400, "image must be a base64 JPEG data URL.")
    try:
        raw = _decode_data_url(image)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(400, "image must be valid base64 data.") from exc
    if not raw or len(raw) > MOBILE_KIOSK_MAX_IMAGE_BYTES:
        raise HTTPException(413, "The photo is too large. Use a smaller frame.")

    frame = await asyncio.to_thread(decode_image, raw)
    if frame is None:
        raise HTTPException(400, "Could not decode the photo.")

    try:
        analysis = await asyncio.to_thread(analyze_frame, frame)
    except Exception as exc:
        logger.exception("Mobile kiosk face analysis failed.")
        raise HTTPException(
            503, "The face engine is not ready on the attendance host."
        ) from exc

    quality = analysis["quality"]
    if quality["face_count"] == 0:
        return {
            "result": "NO_FACE",
            "message": "No face found. Center your face and try again.",
            "quality": quality,
        }
    if quality["face_count"] > 1:
        return {
            "result": "MULTIPLE_FACES",
            "message": "More than one face is in view. Only one person at a time.",
            "quality": quality,
        }

    match = await asyncio.to_thread(
        match_embedding, analysis["faces"][0]["embedding"]
    )
    if not match["matched"]:
        await hub.broadcast(
            {
                "kind": "unknown",
                "name": "Unknown",
                "kiosk_name": "Mobile kiosk",
                "message": "Unrecognized face",
            }
        )
        return {
            "result": "UNKNOWN",
            "message": "Face not recognized. Ask an administrator to enroll you.",
            "confidence": match["confidence"],
            "quality": quality,
        }

    employee = db.get_employee(match["employee_id"])
    name = employee["name"] if employee else match["employee_id"]
    outcome = await asyncio.to_thread(
        evaluate_recognition, match["employee_id"], match["confidence"]
    )

    if outcome["action"] == "ALREADY_MARKED":
        message = f"Already marked — {name}"
        label = None
    elif outcome["action"] == "CHECK_OUT":
        message = f"Goodbye, {name}! Checked out."
        label = "Check-out"
    else:
        label = "On time" if outcome["status"] == "ON_TIME" else "Late"
        message = f"Welcome, {name}! {label}."

    if outcome["logged"]:
        await hub.broadcast(
            {
                "kind": "known",
                "name": name,
                "employee_id": match["employee_id"],
                "kiosk_name": "Mobile kiosk",
                "message": label or outcome["event_type"],
            }
        )

    return {
        "result": outcome["action"],
        "logged": outcome["logged"],
        "name": name,
        "employee_id": match["employee_id"],
        "event_type": outcome["event_type"],
        "status": outcome["status"],
        "message": message,
        "confidence": match["confidence"],
        "quality": quality,
    }


# ---------------------------------------------------------------------------
# Multi-kiosk API
# ---------------------------------------------------------------------------

@app.get("/api/kiosks")
async def api_list_kiosks(request: Request) -> list[dict[str, Any]]:
    if denied := _deny_api(request):
        return denied
    return list_kiosks()


@app.get("/api/kiosks/{kiosk_id}")
async def api_get_kiosk(request: Request, kiosk_id: int) -> dict[str, Any]:
    if denied := _deny_api(request):
        return denied
    kiosk = get_kiosk(kiosk_id)
    if not kiosk:
        raise HTTPException(404, "Kiosk not found.")
    return kiosk


@app.patch("/api/kiosks/{kiosk_id}")
async def api_update_kiosk(request: Request, kiosk_id: int) -> dict[str, Any]:
    if denied := _deny_api(request):
        return denied
    if not get_kiosk(kiosk_id):
        raise HTTPException(404, "Kiosk not found.")
    payload = await request.json()
    update_kiosk(kiosk_id, **payload)
    return get_kiosk(kiosk_id)


@app.delete("/api/kiosks/{kiosk_id}")
async def api_delete_kiosk(request: Request, kiosk_id: int) -> dict[str, bool]:
    if denied := _deny_api(request):
        return denied
    if not get_kiosk(kiosk_id):
        raise HTTPException(404, "Kiosk not found.")
    delete_kiosk(kiosk_id)
    return {"ok": True}


def _bearer_token(request: Request) -> Optional[str]:
    """Read a bearer token from the Authorization header, if present."""
    authorization = request.headers.get("authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer":
        return None
    token = token.strip()
    return token or None


@app.post("/api/kiosks/{kiosk_id}/heartbeat")
async def api_kiosk_heartbeat(request: Request, kiosk_id: int) -> dict[str, str]:
    """Update a kiosk heartbeat. Needs an admin session or this kiosk's token."""
    kiosk = get_kiosk(kiosk_id)
    if not kiosk:
        raise HTTPException(404, "Kiosk not found.")
    token = _bearer_token(request)
    if not is_admin(request) and not (
        token and _kiosk_token_matches(kiosk_id, token)
    ):
        raise HTTPException(401, "Kiosk authentication required.")
    update_kiosk_heartbeat(kiosk_id)
    set_kiosk_status(kiosk_id, "online")
    return {"status": "ok"}


@app.get("/api/kiosks/{kiosk_id}/status")
async def api_get_kiosk_status(
    request: Request, kiosk_id: int
) -> dict[str, Any]:
    if denied := _deny_api(request):
        return denied
    kiosk = get_kiosk(kiosk_id)
    if not kiosk:
        raise HTTPException(404, "Kiosk not found.")
    status = get_kiosk_status(kiosk_id)
    return {"kiosk": kiosk, "status": status}


@app.get("/api/kiosks/{kiosk_id}/settings")
async def api_get_kiosk_settings(
    request: Request, kiosk_id: int
) -> dict[str, Any]:
    if denied := _deny_api(request):
        return denied
    if not get_kiosk(kiosk_id):
        raise HTTPException(404, "Kiosk not found.")
    settings = get_kiosk_settings(kiosk_id)
    return settings or {}


@app.patch("/api/kiosks/{kiosk_id}/settings")
async def api_update_kiosk_settings(
    request: Request, kiosk_id: int
) -> dict[str, Any]:
    if denied := _deny_api(request):
        return denied
    if not get_kiosk(kiosk_id):
        raise HTTPException(404, "Kiosk not found.")
    payload = await request.json()
    cleaned = _clean_kiosk_settings_payload(payload)
    existing = get_kiosk_settings(kiosk_id) or {}
    effective_source = cleaned.get("camera_source", existing.get("camera_source"))
    effective_url = cleaned.get("camera_url", existing.get("camera_url"))
    if effective_source == "url" and not effective_url:
        raise HTTPException(400, "Enter the network camera URL for this kiosk.")
    upsert_kiosk_settings(kiosk_id, is_configured=1, **cleaned)
    return get_kiosk_settings(kiosk_id) or {}


@app.get("/api/kiosks/{kiosk_id}/runtime-settings")
async def api_kiosk_runtime_settings(
    request: Request, kiosk_id: int
) -> dict[str, Any]:
    """Return camera settings for one kiosk. Needs admin session or kiosk token."""
    if not get_kiosk(kiosk_id):
        raise HTTPException(404, "Kiosk not found.")
    token = _bearer_token(request)
    if not is_admin(request) and not (
        token and _kiosk_token_matches(kiosk_id, token)
    ):
        raise HTTPException(401, "Kiosk authentication required.")
    return _kiosk_camera_settings(kiosk_id)


@app.post("/api/kiosks")
async def api_create_kiosk(request: Request) -> dict[str, Any]:
    """Create a kiosk record from the admin panel, ready for pairing."""
    if denied := _deny_api(request):
        return denied
    try:
        payload = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Request body must be valid JSON.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object.")

    name = str(payload.get("name") or "").strip()
    location = str(payload.get("location") or "").strip()
    if not name or not location:
        raise HTTPException(400, "name and location are required.")
    if len(name) > 120 or len(location) > 200:
        raise HTTPException(400, "Use a shorter name or location.")

    return create_kiosk(
        name=name,
        location=location,
        device_id=f"pairing-{secrets.token_hex(8)}",
        camera_device=None,
    )


@app.post("/api/kiosks/{kiosk_id}/token")
async def api_kiosk_create_token(
    request: Request, kiosk_id: int
) -> dict[str, Any]:
    """Make a pairing link for one kiosk. The token is shown once."""
    if denied := _deny_api(request):
        return denied
    kiosk = get_kiosk(kiosk_id)
    if not kiosk:
        raise HTTPException(404, "Kiosk not found.")
    if not kiosk["is_active"]:
        raise HTTPException(400, "This kiosk is inactive.")
    token = secrets.token_urlsafe(32)
    set_kiosk_token(kiosk_id, _hash_kiosk_token(token))
    return {
        "kiosk_id": kiosk_id,
        "token": token,
        "path": f"/kiosk?kiosk={kiosk_id}&token={token}",
    }


@app.delete("/api/kiosks/{kiosk_id}/token")
async def api_kiosk_revoke_token(
    request: Request, kiosk_id: int
) -> dict[str, Any]:
    """Revoke the pairing token so the kiosk must be paired again."""
    if denied := _deny_api(request):
        return denied
    if not get_kiosk(kiosk_id):
        raise HTTPException(404, "Kiosk not found.")
    set_kiosk_token(kiosk_id, None)
    return {"ok": True}


@app.get("/kiosk", response_class=HTMLResponse)
async def kiosk(request: Request, kiosk: Optional[int] = None) -> HTMLResponse:
    kiosk_id = kiosk if kiosk and get_kiosk(kiosk) else None
    camera_settings = _kiosk_camera_settings(kiosk_id)
    return _render(request, "kiosk.html", {"camera_settings": camera_settings})


@app.get("/admin", response_class=HTMLResponse)
async def admin_home(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    metrics = db.dashboard_metrics()
    return _render(
        request,
        "admin/dashboard.html",
        {
            "metrics": metrics,
            "class_summary": db.query_daily_class_summary(),
            "backup_status": backups.backup_status(
                db.get_setting("backup_directory")
            ),
            "backup_settings": _backup_preferences(),
            "active": "dashboard",
        },
    )


@app.get("/admin/setup", response_class=HTMLResponse)
async def admin_setup(request: Request):
    if admin_password_configured():
        return RedirectResponse("/admin/login", status_code=302)
    return _render(request, "admin/setup.html")


@app.post("/admin/setup")
async def admin_setup_post(request: Request, password: str = Form(...), confirm: str = Form(...)):
    if admin_password_configured():
        return RedirectResponse("/admin/login", status_code=302)
    if len(password) < 6:
        return _render(
            request,
            "admin/setup.html",
            {"error": "Password must be at least 6 characters."},
        )
    if password != confirm:
        return _render(request, "admin/setup.html", {"error": "Passwords do not match."})
    set_admin_password(password)
    request.session["admin"] = True
    return RedirectResponse("/admin", status_code=302)


@app.get("/admin/login", response_class=HTMLResponse)
async def admin_login(request: Request):
    if not admin_password_configured():
        return RedirectResponse("/admin/setup", status_code=302)
    if is_admin(request):
        return RedirectResponse("/admin", status_code=302)
    return _render(request, "admin/login.html")


@app.post("/admin/login")
async def admin_login_post(request: Request, password: str = Form(...)):
    if not check_admin_password(password):
        return _render(request, "admin/login.html", {"error": "Invalid password."})
    request.session["admin"] = True
    return RedirectResponse("/admin", status_code=302)


@app.get("/admin/logout")
async def admin_logout(request: Request):
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=302)


@app.get("/admin/people", response_class=HTMLResponse)
async def admin_people(request: Request, role: Optional[str] = None):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    role_filter = (role or "").strip().upper()
    role_paths = {
        "STUDENT": "/students",
        "TEACHER": "/teachers",
        "STAFF": "/staffs",
        "EMPLOYEE": "/employees",
    }
    if role_filter and role_filter not in role_paths:
        raise HTTPException(404, "Role directory not found.")
    return RedirectResponse(role_paths.get(role_filter, "/students"), status_code=307)


async def role_directory(request: Request, role_filter: str):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    role_titles = {
        "STUDENT": "Students",
        "TEACHER": "Teachers",
        "STAFF": "Staff",
        "EMPLOYEE": "Employees",
    }
    people = db.list_people_by_role(role_filter)
    enriched = []
    for p in people:
        classes = (
            db.get_student_classes(p["id"])
            if p["role"].upper() == "STUDENT"
            else db.get_teacher_classes(p["id"])
            if p["role"].upper() in {"TEACHER", "STAFF", "EMPLOYEE"}
            else []
        )
        p_copy = dict(p)
        p_copy["classes"] = ", ".join([c["name"] for c in classes]) if classes else ""
        enriched.append(p_copy)
    return _render(
        request,
        "admin/people.html",
        {
            "people": enriched,
            "active": "people",
            "role_filter": role_filter,
            "page_title": role_titles[role_filter],
            "nav_active": role_filter.lower(),
            "directory_path": f"/{role_filter.lower()}s",
        },
    )


@app.get("/students", response_class=HTMLResponse)
async def student_directory(request: Request):
    return await role_directory(request, "STUDENT")


@app.get("/teachers", response_class=HTMLResponse)
async def teacher_directory(request: Request):
    return await role_directory(request, "TEACHER")


@app.get("/staff", response_class=HTMLResponse, include_in_schema=False)
@app.get("/staffs", response_class=HTMLResponse)
async def staff_directory(request: Request):
    return await role_directory(request, "STAFF")


@app.get("/employees", response_class=HTMLResponse)
async def employee_directory(request: Request):
    return await role_directory(request, "EMPLOYEE")


@app.get("/students/add", response_class=HTMLResponse)
async def add_student(request: Request):
    return await admin_people_add(request, "STUDENT")


@app.get("/teachers/add", response_class=HTMLResponse)
async def add_teacher(request: Request):
    return await admin_people_add(request, "TEACHER")


@app.get("/staff/add", response_class=HTMLResponse, include_in_schema=False)
@app.get("/staffs/add", response_class=HTMLResponse)
async def add_staff(request: Request):
    return await admin_people_add(request, "STAFF")


@app.get("/employees/add", response_class=HTMLResponse)
async def add_employee(request: Request):
    return await admin_people_add(request, "EMPLOYEE")


@app.get('/admin/people/{emp_id}/edit', response_class=HTMLResponse)
async def admin_people_edit(request: Request, emp_id: str):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    person = db.get_employee(emp_id)
    if not person:
        raise HTTPException(404, 'Person not found.')
    classes = db.list_classes()
    role = person["role"].upper()
    assigned = [
        cls["id"]
        for cls in (
            db.get_student_classes(emp_id)
            if role == "STUDENT"
            else db.get_teacher_classes(emp_id)
            if role in {"TEACHER", "STAFF", "EMPLOYEE"}
            else []
        )
    ]
    return _render(
        request,
        'admin/people_edit.html',
        {
            'person': person,
            'classes': classes,
            'assigned_ids': assigned,
            'roles': ["STUDENT", "TEACHER", "STAFF", "EMPLOYEE"],
            'active': 'people',
            'nav_active': role.lower(),
            'directory_path': f"/{role.lower()}s",
        },
    )


@app.post("/admin/people/{emp_id}/edit")
async def admin_people_edit_post(request: Request, emp_id: str):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    person = db.get_employee(emp_id)
    if not person:
        raise HTTPException(404, "Person not found.")
    form = await request.form()
    name = str(form.get("name") or "").strip()
    department = str(form.get("department") or "").strip()
    role = str(form.get("role") or "").strip().upper()
    if not name:
        raise HTTPException(400, "Name is required.")
    if role not in {"STUDENT", "TEACHER", "STAFF", "EMPLOYEE"}:
        raise HTTPException(400, "Choose a valid role.")
    if role != "STUDENT" and not department:
        raise HTTPException(400, "Department is required for staff and employees.")
    if role == "STUDENT" and not department:
        department = "Student"
    try:
        class_ids = [int(value) for value in form.getlist("class_ids")]
    except ValueError as exc:
        raise HTTPException(400, "Invalid class selection.") from exc
    available_class_ids = {cls["id"] for cls in db.list_classes()}
    if len(class_ids) != len(set(class_ids)) or not set(class_ids).issubset(available_class_ids):
        raise HTTPException(400, "One or more selected classes do not exist.")
    was_active = bool(person["is_active"])
    is_active = form.get("is_active") == "1"
    db.update_employee(
        emp_id,
        name=name,
        department=department,
        role=role,
        is_active=int(is_active),
        consent_given=int(form.get("consent_given") == "1"),
    )
    db.set_student_classes(emp_id, class_ids if role == "STUDENT" else [])
    db.set_teacher_classes(
        emp_id,
        class_ids if role in {"TEACHER", "STAFF", "EMPLOYEE"} else [],
    )
    if was_active != is_active:
        rebuild_match_cache()
    return RedirectResponse(f"/admin/people/{emp_id}", status_code=303)


@app.get("/admin/people/add", response_class=HTMLResponse)
async def admin_people_add(request: Request, role: str = "STUDENT"):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    role = role.strip().upper()
    if role not in {"STUDENT", "TEACHER", "EMPLOYEE", "STAFF"}:
        role = "STUDENT"
    return _render(
        request,
        "admin/people_add.html",
        {
            "active": "people",
            "nav_active": role.lower(),
            "poses": [
                {"id": pose, "label": pose.title(), "hint": POSE_INSTRUCTIONS[pose]}
                for pose in POSE_LABELS
            ],
            "next_id": db.next_employee_id(),
            "classes": db.list_classes(),
            "initial_role": role,
        },
    )


@app.get("/admin/people/{emp_id}", response_class=HTMLResponse)
async def admin_person_detail(request: Request, emp_id: str):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    person = db.get_employee(emp_id)
    if not person:
        raise HTTPException(404, "Person not found.")
    role = person["role"].upper()
    classes = (
        db.get_student_classes(emp_id)
        if role == "STUDENT"
        else db.get_teacher_classes(emp_id)
        if role in {"TEACHER", "STAFF", "EMPLOYEE"}
        else []
    )
    return _render(
        request,
        "admin/person_detail.html",
        {
            "person": person,
            "classes": classes,
            "attendance": db.get_employee_attendance(emp_id),
            "active": "people",
            "nav_active": role.lower(),
            "directory_path": f"/{role.lower()}s",
        },
    )


@app.get("/admin/logs", response_class=HTMLResponse)
async def admin_logs(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    return _render(
        request,
        "admin/logs.html",
        {
            "active": "logs",
            "departments": db.departments(),
            "kiosks": db.list_kiosks(),
        },
    )


@app.get("/admin/settings", response_class=HTMLResponse)
async def admin_settings(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    settings = _public_settings()
    return _render(
        request,
        "admin/settings.html",
        {
            "active": "settings",
            "settings": settings,
            "backup_status": backups.backup_status(
                settings.get("backup_directory")
            ),
        },
    )


@app.get("/admin/mobile-users", response_class=HTMLResponse)
async def admin_mobile_users(request: Request, error: Optional[str] = None):
    require_secure_mobile_transport(request)
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    return _render(
        request,
        "admin/mobile_users.html",
        {
            "active": "mobile-users",
            "mobile_users": db.list_mobile_users(),
            "sponsor_candidates": db.list_class_sponsor_candidates(),
            "csrf_token": _mobile_admin_csrf_token(request),
            "error": error,
            "created": request.query_params.get("created") == "1",
        },
    )


@app.post("/admin/mobile-users")
async def admin_mobile_user_create(request: Request):
    require_secure_mobile_transport(request)
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    form = await request.form()
    _verify_mobile_admin_csrf(request, str(form.get("csrf_token") or ""))

    username = str(form.get("username") or "").strip()
    display_name = str(form.get("display_name") or "").strip()
    role = str(form.get("role") or "").strip()
    password = str(form.get("password") or "")
    confirmation = str(form.get("confirm_password") or "")
    linked_employee_id = str(form.get("linked_employee_id") or "").strip() or None
    error = None
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,64}", username):
        error = "Username must be 3–64 letters, numbers, dots, underscores, or hyphens."
    elif not display_name or len(display_name) > 100:
        error = "Display name is required and must be 100 characters or fewer."
    elif role not in {"admin", "operator", "reviewer"}:
        error = "Choose a valid mobile account role."
    elif len(password) < 12 or len(password) > 256:
        error = "Mobile account passwords must be 12–256 characters."
    elif password != confirmation:
        error = "Passwords do not match."
    elif linked_employee_id and not db.get_employee(linked_employee_id):
        error = "Choose a valid linked person."

    if error:
        return await admin_mobile_users(request, error)

    try:
        password_hash = await asyncio.to_thread(hash_password, password)
        db.create_mobile_user(
            username, display_name, password_hash, role,
            linked_employee_id=linked_employee_id,
        )
    except sqlite3.IntegrityError:
        return await admin_mobile_users(request, "That username is already in use.")
    return RedirectResponse("/admin/mobile-users?created=1", status_code=303)


@app.post("/admin/mobile-users/{user_id}/status")
async def admin_mobile_user_status(request: Request, user_id: int):
    require_secure_mobile_transport(request)
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    form = await request.form()
    _verify_mobile_admin_csrf(request, str(form.get("csrf_token") or ""))
    user = db.get_mobile_user(user_id)
    if not user:
        raise HTTPException(404, "Mobile account not found.")
    active = str(form.get("active") or "") == "1"
    db.update_mobile_user(user_id, is_active=int(active))
    if not active:
        db.revoke_mobile_user_tokens(user_id, utc_timestamp())
    return RedirectResponse("/admin/mobile-users", status_code=303)


@app.post("/admin/mobile-users/{user_id}/password")
async def admin_mobile_user_password(request: Request, user_id: int):
    require_secure_mobile_transport(request)
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    form = await request.form()
    _verify_mobile_admin_csrf(request, str(form.get("csrf_token") or ""))
    user = db.get_mobile_user(user_id)
    if not user:
        raise HTTPException(404, "Mobile account not found.")
    password = str(form.get("password") or "")
    confirmation = str(form.get("confirm_password") or "")
    if len(password) < 12 or len(password) > 256:
        return await admin_mobile_users(
            request, "Mobile account passwords must be 12–256 characters."
        )
    if password != confirmation:
        return await admin_mobile_users(request, "Passwords do not match.")
    password_hash = await asyncio.to_thread(hash_password, password)
    db.update_mobile_user(user_id, password_hash=password_hash)
    db.revoke_mobile_user_tokens(user_id, utc_timestamp())
    return RedirectResponse("/admin/mobile-users", status_code=303)


@app.post("/admin/mobile-users/{user_id}/link")
async def admin_mobile_user_link(request: Request, user_id: int):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    form = await request.form()
    _verify_mobile_admin_csrf(request, str(form.get("csrf_token") or ""))
    user = db.get_mobile_user(user_id)
    if not user:
        raise HTTPException(404, "Mobile account not found.")
    linked_employee_id = str(form.get("linked_employee_id") or "").strip() or None
    if linked_employee_id and not db.get_employee(linked_employee_id):
        return await admin_mobile_users(request, "Choose a valid linked person.")
    db.update_mobile_user(user_id, linked_employee_id=linked_employee_id)
    return RedirectResponse("/admin/mobile-users", status_code=303)


@app.get("/admin/kiosks", response_class=HTMLResponse)
async def admin_kiosks(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    kiosks = list_kiosks()
    enriched = []
    for k in kiosks:
        status = get_kiosk_status(k["id"])
        k_copy = dict(k)
        k_copy["status"] = status["status"] if status else "unknown"
        k_copy["last_heartbeat"] = status["last_heartbeat"] if status else None
        k_copy["error_message"] = status["error_message"] if status else None
        enriched.append(k_copy)
    return _render(request, "admin/kiosks.html", {"kiosks": enriched, "active": "kiosks"})


@app.get("/admin/kiosks/{kiosk_id}/settings", response_class=HTMLResponse)
async def admin_kiosk_settings(request: Request, kiosk_id: int):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    kiosk = get_kiosk(kiosk_id)
    if not kiosk:
        raise HTTPException(404, "Kiosk not found.")
    settings = get_kiosk_settings(kiosk_id) or {}
    return _render(
        request,
        "admin/kiosk_settings.html",
        {
            "kiosk": kiosk,
            "settings": settings,
            "active": "kiosks",
            "saved": request.query_params.get("saved") == "1",
            "error": None,
        },
    )


@app.post("/admin/kiosks/{kiosk_id}/settings")
async def admin_kiosk_settings_post(request: Request, kiosk_id: int):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    kiosk = get_kiosk(kiosk_id)
    if not kiosk:
        raise HTTPException(404, "Kiosk not found.")
    form = await request.form()
    form_data = {key: form.get(key) for key in form.keys()}
    try:
        cleaned = _clean_kiosk_settings_payload(form_data)
    except HTTPException as exc:
        return _render(
            request,
            "admin/kiosk_settings.html",
            {
                "kiosk": kiosk,
                "settings": {**(get_kiosk_settings(kiosk_id) or {}), **form_data},
                "active": "kiosks",
                "saved": False,
                "error": str(exc.detail),
            },
            status_code=exc.status_code,
        )
    upsert_kiosk_settings(kiosk_id, is_configured=1, **cleaned)
    return RedirectResponse(
        f"/admin/kiosks/{kiosk_id}/settings?saved=1", status_code=303
    )


@app.get("/admin/classes", response_class=HTMLResponse)
async def admin_classes(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    classes = db.list_classes()
    return _render(request, "admin/classes.html", {"classes": classes, "active": "classes"})


@app.get("/admin/subjects", response_class=HTMLResponse)
async def admin_subjects(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    subjects = db.list_subjects()
    return _render(
        request,
        "admin/subjects.html",
        {"subjects": subjects, "active": "subjects"},
    )


def _clean_subject_payload(data: Any) -> dict[str, str]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Subject details must be a JSON object.")
    name = str(data.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "Subject name is required.")
    if len(name) > 100:
        raise HTTPException(400, "Subject name must be 100 characters or fewer.")
    code = str(data.get("code") or "").strip()
    if len(code) > 20:
        raise HTTPException(400, "Subject code must be 20 characters or fewer.")
    return {"name": name, "code": code}


def _subject_name_exists(name: str, exclude_id: Optional[int] = None) -> bool:
    wanted = name.casefold()
    return any(
        subject["name"].casefold() == wanted and subject["id"] != exclude_id
        for subject in db.list_subjects()
    )


@app.get("/api/subjects")
async def api_list_subjects(request: Request):
    if denied := _deny_api(request):
        return denied
    return db.list_subjects()


@app.post("/api/subjects")
async def api_create_subject(request: Request):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    cleaned = _clean_subject_payload(payload)
    if _subject_name_exists(cleaned["name"]):
        raise HTTPException(400, "A subject with this name already exists.")
    return db.create_subject(cleaned["name"], cleaned["code"])


@app.patch("/api/subjects/{subject_id}")
async def api_update_subject(request: Request, subject_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_subject(subject_id):
        raise HTTPException(404, "Subject not found.")
    payload = await request.json()
    cleaned = _clean_subject_payload(payload)
    if _subject_name_exists(cleaned["name"], exclude_id=subject_id):
        raise HTTPException(400, "A subject with this name already exists.")
    db.update_subject(subject_id, cleaned["name"], cleaned["code"])
    return db.get_subject(subject_id)


@app.delete("/api/subjects/{subject_id}")
async def api_delete_subject(request: Request, subject_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_subject(subject_id):
        raise HTTPException(404, "Subject not found.")
    db.delete_subject(subject_id)
    return {"ok": True}


@app.get("/admin/timetable", response_class=HTMLResponse)
async def admin_timetable(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    return _render(
        request,
        "admin/timetable.html",
        {
            "rooms": db.list_rooms(),
            "periods": db.list_periods(),
            "entries": db.list_timetable_entries(),
            "assignments": db.list_teaching_assignments(),
            "teachers": db.list_teaching_candidates(),
            "days": db.DAY_NAMES,
            "active": "timetable",
        },
    )


@app.get('/admin/assignments', response_class=HTMLResponse)
async def admin_assignments(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    class_id = request.query_params.get('class_id')
    class_id_int = int(class_id) if class_id else None
    assignments = db.list_assignments(class_id=class_id_int)
    return _render(
        request,
        'admin/assignments.html',
        {
            'assignments': assignments,
            'classes': db.list_classes(),
            'subjects': db.list_subjects(),
            'teachers': db.list_teaching_candidates(),
            'active': 'assignments',
            'selected_class': class_id_int,
        },
    )


@app.get('/admin/assignments/{assignment_id}', response_class=HTMLResponse)
async def admin_assignment_detail(request: Request, assignment_id: int):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    assignment = db.get_assignment(assignment_id)
    if not assignment:
        raise HTTPException(404, 'Assignment not found')
    submissions = db.list_submissions(assignment_id)
    # students in the class for quick grading view
    students = db.get_students_in_class(assignment['class_id']) if assignment.get('class_id') else []
    submitted_ids = {s['student_id'] for s in submissions}
    for s in students:
        s['submitted'] = s['id'] in submitted_ids
    return _render(
        request,
        'admin/assignment_detail.html',
        {
            'assignment': assignment,
            'submissions': submissions,
            'students': students,
            'active': 'assignments',
        },
    )


# Assignment APIs
@app.get('/api/assignments')
async def api_list_assignments(
    request: Request,
    class_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
):
    if denied := _deny_api(request):
        return denied
    return db.list_assignments(class_id=class_id, teacher_id=teacher_id)


@app.post('/api/assignments')
async def api_create_assignment(request: Request):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, 'Assignment details must be a JSON object.')
    title = str(payload.get('title') or '').strip()
    if not title:
        raise HTTPException(400, 'Assignment title is required.')
    if len(title) > 200:
        raise HTTPException(400, 'Assignment title must be 200 characters or fewer.')
    description = str(payload.get('description') or '').strip()
    class_id = payload.get('class_id')
    if class_id is not None and class_id != '':
        try:
            class_id = int(class_id)
        except (TypeError, ValueError):
            raise HTTPException(400, 'Choose a valid class.')
        if not any(c['id'] == class_id for c in db.list_classes()):
            raise HTTPException(400, 'Choose a valid class.')
    else:
        class_id = None
    subject_id = payload.get('subject_id')
    if subject_id is not None and subject_id != '':
        try:
            subject_id = int(subject_id)
        except (TypeError, ValueError):
            raise HTTPException(400, 'Choose a valid subject.')
        if not db.get_subject(subject_id):
            raise HTTPException(400, 'Choose a valid subject.')
    else:
        subject_id = None
    teacher_id = str(payload.get('teacher_id') or '').strip() or None
    if teacher_id is not None:
        teacher = db.get_employee(teacher_id)
        if not teacher or str(teacher.get('role') or '').upper() != 'TEACHER':
            raise HTTPException(400, 'Choose a valid teacher.')
    due_date = str(payload.get('due_date') or '').strip() or None
    if due_date:
        try:
            datetime.strptime(due_date, '%Y-%m-%d')
        except ValueError:
            raise HTTPException(400, 'Due date must use YYYY-MM-DD format.')
    created = db.create_assignment(
        title=title,
        description=description,
        class_id=class_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        due_date=due_date,
    )
    return created


@app.get('/api/assignments/{assignment_id}')
async def api_get_assignment(request: Request, assignment_id: int):
    if denied := _deny_api(request):
        return denied
    assignment = db.get_assignment(assignment_id)
    if not assignment:
        raise HTTPException(404, 'Assignment not found.')
    return assignment


@app.patch('/api/assignments/{assignment_id}')
async def api_update_assignment(request: Request, assignment_id: int):
    if denied := _deny_api(request):
        return denied
    assignment = db.get_assignment(assignment_id)
    if not assignment:
        raise HTTPException(404, 'Assignment not found.')
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, 'Assignment details must be a JSON object.')
    fields = {}
    if 'title' in payload:
        title = str(payload.get('title') or '').strip()
        if not title:
            raise HTTPException(400, 'Assignment title is required.')
        fields['title'] = title
    if 'description' in payload:
        fields['description'] = str(payload.get('description') or '').strip()
    if 'class_id' in payload:
        cid = payload.get('class_id')
        if cid is None or cid == '':
            fields['class_id'] = None
        else:
            try:
                cid = int(cid)
            except (TypeError, ValueError):
                raise HTTPException(400, 'Choose a valid class.')
            if not any(c['id'] == cid for c in db.list_classes()):
                raise HTTPException(400, 'Choose a valid class.')
            fields['class_id'] = cid
    if 'subject_id' in payload:
        sid = payload.get('subject_id')
        if sid is None or sid == '':
            fields['subject_id'] = None
        else:
            try:
                sid = int(sid)
            except (TypeError, ValueError):
                raise HTTPException(400, 'Choose a valid subject.')
            if not db.get_subject(sid):
                raise HTTPException(400, 'Choose a valid subject.')
            fields['subject_id'] = sid
    if 'teacher_id' in payload:
        tid = str(payload.get('teacher_id') or '').strip() or None
        if tid is not None:
            teacher = db.get_employee(tid)
            if not teacher or str(teacher.get('role') or '').upper() != 'TEACHER':
                raise HTTPException(400, 'Choose a valid teacher.')
        fields['teacher_id'] = tid
    if 'due_date' in payload:
        dd = str(payload.get('due_date') or '').strip() or None
        if dd:
            try:
                datetime.strptime(dd, '%Y-%m-%d')
            except ValueError:
                raise HTTPException(400, 'Due date must use YYYY-MM-DD format.')
        fields['due_date'] = dd
    db.update_assignment(assignment_id, **fields)
    return db.get_assignment(assignment_id)


@app.delete('/api/assignments/{assignment_id}')
async def api_delete_assignment(request: Request, assignment_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_assignment(assignment_id):
        raise HTTPException(404, 'Assignment not found.')
    db.delete_assignment(assignment_id)
    return {'ok': True}


@app.get('/api/assignments/{assignment_id}/submissions')
async def api_list_submissions(request: Request, assignment_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_assignment(assignment_id):
        raise HTTPException(404, 'Assignment not found.')
    return db.list_submissions(assignment_id)


@app.post('/api/assignments/{assignment_id}/grade')
async def api_grade_submission(request: Request, assignment_id: int):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, 'Grade details must be a JSON object.')
    student_id = str(payload.get('student_id') or '').strip()
    if not student_id:
        raise HTTPException(400, 'Choose a student.')
    subs = db.list_submissions(assignment_id)
    sub = next((s for s in subs if s['student_id'] == student_id), None)
    if not sub:
        raise HTTPException(404, 'Submission not found.')
    grade = payload.get('grade')
    grade = str(grade).strip() if grade is not None else None
    feedback = str(payload.get('feedback') or '').strip()
    status = str(payload.get('status') or 'graded').strip()
    db.grade_submission(sub['id'], grade=grade, feedback=feedback, status=status)
    return {'ok': True}


# Mobile assignment endpoints
@app.get('/api/v1/mobile/assignments')
async def mobile_api_assignments(request: Request):
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    linked = user.get('linked_employee_id')
    if not linked:
        return {'items': []}
    employee = await asyncio.to_thread(db.get_employee, linked)
    emp_role = str((employee or {}).get('role') or '').upper()
    if emp_role == 'STUDENT':
        items = await asyncio.to_thread(db.get_student_assignments, linked)
    else:
        # teachers/admins see assignments they created or for their classes
        items = await asyncio.to_thread(db.list_assignments, teacher_id=linked)
    out = []
    for a in items:
        out.append({
            'id': a['id'],
            'title': a['title'],
            'description': a['description'],
            'class_id': a['class_id'],
            'class_name': a.get('class_name'),
            'subject_name': a.get('subject_name'),
            'due_date': a['due_date'],
            'submission_status': a.get('submission_status'),
            'submitted_at': a.get('submitted_at'),
            'grade': a.get('grade'),
        })
    return {'items': out}


@app.post('/api/v1/mobile/assignments/{assignment_id}/submit')
async def mobile_api_submit_assignment(request: Request, assignment_id: int):
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    linked = user.get('linked_employee_id')
    if not linked:
        raise HTTPException(400, 'No linked employee.')
    assignment = await asyncio.to_thread(db.get_assignment, assignment_id)
    if not assignment:
        raise HTTPException(404, 'Assignment not found.')
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, 'Submission details must be a JSON object.')
    content = str(payload.get('content') or '').strip()
    result = await asyncio.to_thread(db.submit_assignment, assignment_id, linked, content)
    return {'ok': True, 'submission': result}


@app.get('/admin/exams', response_class=HTMLResponse)
async def admin_exams(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    class_id = request.query_params.get('class_id')
    class_id_int = int(class_id) if class_id else None
    exams = db.list_exams(class_id=class_id_int)
    return _render(
        request,
        'admin/exams.html',
        {
            'exams': exams,
            'classes': db.list_classes(),
            'subjects': db.list_subjects(),
            'teachers': db.list_teaching_candidates(),
            'active': 'exams',
            'selected_class': class_id_int,
        },
    )


@app.get('/admin/exams/{exam_id}', response_class=HTMLResponse)
async def admin_exam_detail(request: Request, exam_id: int):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    exam = db.get_exam(exam_id)
    if not exam:
        raise HTTPException(404, 'Exam not found')
    students = db.list_students_in_class_with_scores(exam['class_id'], exam_id) if exam.get('class_id') else []
    return _render(
        request,
        'admin/exam_detail.html',
        {
            'exam': exam,
            'students': students,
            'active': 'exams',
        },
    )


@app.get('/admin/report-cards', response_class=HTMLResponse)
async def admin_report_cards(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    student_id = request.query_params.get('student_id')
    rows = db.get_student_report_card(student_id) if student_id else []
    # group students for selector
    students = []
    for cls in db.list_classes():
        for s in db.get_students_in_class(cls['id']):
            students.append(s)
    students.sort(key=lambda x: x['name'])
    return _render(
        request,
        'admin/report_cards.html',
        {
            'rows': rows,
            'students': students,
            'selected_student': student_id,
            'active': 'exams',
        },
    )


@app.get('/api/exams')
async def api_list_exams(
    request: Request,
    class_id: Optional[int] = None,
    subject_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
):
    if denied := _deny_api(request):
        return denied
    return db.list_exams(class_id=class_id, subject_id=subject_id, teacher_id=teacher_id)


@app.post('/api/exams')
async def api_create_exam(request: Request):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, 'Exam details must be a JSON object.')
    title = str(payload.get('title') or '').strip()
    if not title:
        raise HTTPException(400, 'Exam title is required.')
    class_id = payload.get('class_id')
    if class_id is not None and class_id != '':
        try:
            class_id = int(class_id)
        except (TypeError, ValueError):
            raise HTTPException(400, 'Choose a valid class.')
        if not any(c['id'] == class_id for c in db.list_classes()):
            raise HTTPException(400, 'Choose a valid class.')
    else:
        class_id = None
    subject_id = payload.get('subject_id')
    if subject_id is not None and subject_id != '':
        try:
            subject_id = int(subject_id)
        except (TypeError, ValueError):
            raise HTTPException(400, 'Choose a valid subject.')
        if not db.get_subject(subject_id):
            raise HTTPException(400, 'Choose a valid subject.')
    else:
        subject_id = None
    teacher_id = str(payload.get('teacher_id') or '').strip() or None
    if teacher_id is not None:
        teacher = db.get_employee(teacher_id)
        if not teacher or str(teacher.get('role') or '').upper() != 'TEACHER':
            raise HTTPException(400, 'Choose a valid teacher.')
    exam_date = str(payload.get('exam_date') or '').strip() or None
    if exam_date:
        try:
            datetime.strptime(exam_date, '%Y-%m-%d')
        except ValueError:
            raise HTTPException(400, 'Exam date must use YYYY-MM-DD format.')
    max_score = payload.get('max_score', 100)
    try:
        max_score = float(max_score)
    except (TypeError, ValueError):
        raise HTTPException(400, 'Max score must be a number.')
    if max_score <= 0:
        raise HTTPException(400, 'Max score must be greater than zero.')
    created = db.create_exam(
        title=title,
        class_id=class_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        exam_date=exam_date,
        max_score=max_score,
    )
    return created


@app.get('/api/exams/{exam_id}')
async def api_get_exam(request: Request, exam_id: int):
    if denied := _deny_api(request):
        return denied
    exam = db.get_exam(exam_id)
    if not exam:
        raise HTTPException(404, 'Exam not found.')
    return exam


@app.patch('/api/exams/{exam_id}')
async def api_update_exam(request: Request, exam_id: int):
    if denied := _deny_api(request):
        return denied
    exam = db.get_exam(exam_id)
    if not exam:
        raise HTTPException(404, 'Exam not found.')
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, 'Exam details must be a JSON object.')
    fields = {}
    if 'title' in payload:
        title = str(payload.get('title') or '').strip()
        if not title:
            raise HTTPException(400, 'Exam title is required.')
        fields['title'] = title
    if 'class_id' in payload:
        cid = payload.get('class_id')
        if cid is None or cid == '':
            fields['class_id'] = None
        else:
            try:
                cid = int(cid)
            except (TypeError, ValueError):
                raise HTTPException(400, 'Choose a valid class.')
            if not any(c['id'] == cid for c in db.list_classes()):
                raise HTTPException(400, 'Choose a valid class.')
            fields['class_id'] = cid
    if 'subject_id' in payload:
        sid = payload.get('subject_id')
        if sid is None or sid == '':
            fields['subject_id'] = None
        else:
            try:
                sid = int(sid)
            except (TypeError, ValueError):
                raise HTTPException(400, 'Choose a valid subject.')
            if not db.get_subject(sid):
                raise HTTPException(400, 'Choose a valid subject.')
            fields['subject_id'] = sid
    if 'teacher_id' in payload:
        tid = str(payload.get('teacher_id') or '').strip() or None
        if tid is not None:
            teacher = db.get_employee(tid)
            if not teacher or str(teacher.get('role') or '').upper() != 'TEACHER':
                raise HTTPException(400, 'Choose a valid teacher.')
        fields['teacher_id'] = tid
    if 'exam_date' in payload:
        dd = str(payload.get('exam_date') or '').strip() or None
        if dd:
            try:
                datetime.strptime(dd, '%Y-%m-%d')
            except ValueError:
                raise HTTPException(400, 'Exam date must use YYYY-MM-DD format.')
        fields['exam_date'] = dd
    if 'max_score' in payload:
        try:
            ms = float(payload.get('max_score'))
        except (TypeError, ValueError):
            raise HTTPException(400, 'Max score must be a number.')
        if ms <= 0:
            raise HTTPException(400, 'Max score must be greater than zero.')
        fields['max_score'] = ms
    db.update_exam(exam_id, **fields)
    return db.get_exam(exam_id)


@app.delete('/api/exams/{exam_id}')
async def api_delete_exam(request: Request, exam_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_exam(exam_id):
        raise HTTPException(404, 'Exam not found.')
    db.delete_exam(exam_id)
    return {'ok': True}


@app.get('/api/exams/{exam_id}/scores')
async def api_list_exam_scores(request: Request, exam_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_exam(exam_id):
        raise HTTPException(404, 'Exam not found.')
    return db.list_exam_scores(exam_id)


@app.post('/api/exams/{exam_id}/scores')
async def api_record_exam_scores(request: Request, exam_id: int):
    if denied := _deny_api(request):
        return denied
    exam = db.get_exam(exam_id)
    if not exam:
        raise HTTPException(404, 'Exam not found.')
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, 'Score details must be a JSON object.')
    records = payload.get('records')
    if not isinstance(records, list):
        raise HTTPException(400, 'Provide score records.')
    valid_students = set()
    if exam.get('class_id'):
        valid_students = {s['id'] for s in db.get_students_in_class(exam['class_id'])}
    for item in records:
        if not isinstance(item, dict):
            continue
        sid = str(item.get('student_id') or '').strip()
        if not sid:
            continue
        if valid_students and sid not in valid_students:
            raise HTTPException(400, 'Student is not in this exam\'s class.')
        score = item.get('score')
        if score is not None and score != '':
            try:
                score = float(score)
            except (TypeError, ValueError):
                raise HTTPException(400, 'Score must be a number.')
            if score < 0 or score > exam['max_score']:
                raise HTTPException(400, f'Score must be between 0 and {exam["max_score"]}.')
        else:
            score = None
        remarks = str(item.get('remarks') or '').strip()
        db.record_exam_score(exam_id, sid, score=score, remarks=remarks)
    return {'ok': True}


@app.get('/api/report-cards/export')
async def api_export_report_card(request: Request, student_id: str):
    if denied := _deny_api(request):
        return denied
    rows = db.get_student_report_card(student_id)
    # Build CSV
    import csv
    import io
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['Subject', 'Exam', 'Date', 'Score', 'Max score', 'Teacher', 'Remarks'])
    for r in rows:
        writer.writerow([
            r.get('subject_name') or '',
            r.get('title') or '',
            r.get('exam_date') or '',
            r.get('score') if r.get('score') is not None else '',
            r.get('max_score'),
            r.get('teacher_name') or '',
            r.get('remarks') or '',
        ])
    from fastapi.responses import Response
    return Response(
        content=buf.getvalue(),
        media_type='text/csv',
        headers={'Content-Disposition': f'attachment; filename="report_card_{student_id}.csv"'},
    )


@app.get('/admin/materials', response_class=HTMLResponse)
async def admin_materials(request: Request):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    materials = db.list_learning_materials()
    return _render(
        request,
        'admin/materials.html',
        {
            'materials': materials,
            'classes': db.list_classes(),
            'subjects': db.list_subjects(),
            'teachers': db.list_teaching_candidates(),
            'active': 'materials',
        },
    )


@app.get('/api/materials')
async def api_list_materials(request: Request, class_id: Optional[int] = None):
    if denied := _deny_api(request):
        return denied
    return db.list_learning_materials(class_id=class_id)


@app.post('/api/materials')
async def api_upload_material(
    request: Request,
    title: str = Form(...),
    description: str = Form(''),
    class_id: Optional[int] = Form(None),
    subject_id: Optional[int] = Form(None),
    teacher_id: Optional[str] = Form(None),
    file: UploadFile = File(...),
):
    if denied := _deny_api(request):
        return denied
    title = title.strip()
    if not title:
        raise HTTPException(400, 'Title is required.')
    if class_id is not None:
        if not any(c['id'] == class_id for c in db.list_classes()):
            raise HTTPException(400, 'Choose a valid class.')
    if subject_id is not None:
        if not db.get_subject(subject_id):
            raise HTTPException(400, 'Choose a valid subject.')
    if teacher_id:
        teacher = db.get_employee(teacher_id)
        if not teacher or str(teacher.get('role') or '').upper() != 'TEACHER':
            raise HTTPException(400, 'Choose a valid teacher.')
    else:
        teacher_id = None
    if not file.filename:
        raise HTTPException(400, 'Choose a file.')
    # sanitize filename
    original = file.filename
    safe_name = Path(original).name
    if not safe_name:
        raise HTTPException(400, 'Invalid file name.')
    MATERIALS_DIR.mkdir(parents=True, exist_ok=True)
    import uuid
    stored = f"{uuid.uuid4().hex}_{safe_name}"
    dest = MATERIALS_DIR / stored
    with dest.open('wb') as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
    created = db.create_learning_material(
        title=title,
        description=description.strip(),
        class_id=class_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        original_filename=safe_name,
        stored_path=stored,
    )
    return created


@app.get('/api/materials/{material_id}/download')
async def api_download_material(request: Request, material_id: int):
    if denied := _deny_api(request):
        return denied
    material = db.get_learning_material(material_id)
    if not material:
        raise HTTPException(404, 'Material not found.')
    path = MATERIALS_DIR / material['stored_path']
    if not path.exists():
        raise HTTPException(404, 'File not found.')
    return FileResponse(path, filename=material['original_filename'])


@app.delete('/api/materials/{material_id}')
async def api_delete_material(request: Request, material_id: int):
    if denied := _deny_api(request):
        return denied
    stored = db.delete_learning_material(material_id)
    if stored is None:
        raise HTTPException(404, 'Material not found.')
    path = MATERIALS_DIR / stored
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
    return {'ok': True}


# Mobile endpoints for students
@app.get('/api/v1/mobile/materials')
async def mobile_api_materials(request: Request):
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    linked = user.get('linked_employee_id')
    if not linked:
        return {'items': []}
    employee = await asyncio.to_thread(db.get_employee, linked)
    if not employee or str(employee.get('role') or '').upper() != 'STUDENT':
        return {'items': []}
    items = await asyncio.to_thread(db.get_student_materials, linked)
    out = []
    for m in items:
        out.append({
            'id': m['id'],
            'title': m['title'],
            'description': m['description'],
            'class_name': m.get('class_name'),
            'subject_name': m.get('subject_name'),
            'teacher_name': m.get('teacher_name'),
            'original_filename': m['original_filename'],
            'created_at': m['created_at'],
            'download_url': f"/api/v1/mobile/materials/{m['id']}/download",
        })
    return {'items': out}


@app.get('/api/v1/mobile/materials/{material_id}/download')
async def mobile_api_download_material(request: Request, material_id: int):
    require_secure_mobile_transport(request)
    user, _ = authenticate_bearer_token(request)
    linked = user.get('linked_employee_id')
    if not linked:
        raise HTTPException(400, 'No linked employee.')
    material = await asyncio.to_thread(db.get_learning_material, material_id)
    if not material:
        raise HTTPException(404, 'Material not found.')
    allowed_ids = {m['id'] for m in await asyncio.to_thread(db.get_student_materials, linked)}
    if material_id not in allowed_ids:
        raise HTTPException(403, 'Not allowed.')
    path = MATERIALS_DIR / material['stored_path']
    if not path.exists():
        raise HTTPException(404, 'File not found.')
    return FileResponse(path, filename=material['original_filename'])


def get_portal_session(request: Request) -> Optional[dict[str, Any]]:
    uid = request.session.get('portal_mobile_user_id')
    if not uid:
        return None
    user = db.get_mobile_user(uid)
    if not user or not user.get('is_active'):
        return None
    return user


def require_portal_redirect(request: Request) -> Optional[RedirectResponse]:
    if not get_portal_session(request):
        return RedirectResponse('/portal/login', status_code=302)
    return None


@app.get('/portal/login', response_class=HTMLResponse)
async def portal_login(request: Request):
    if get_portal_session(request):
        return RedirectResponse('/portal', status_code=302)
    return _render(request, 'portal/login.html', {'error': None})


@app.post('/portal/login', response_class=HTMLResponse)
async def portal_login_post(request: Request, username: str = Form(...), password: str = Form(...)):
    user = await asyncio.to_thread(authenticate_mobile_user, username.strip(), password)
    if not user:
        return _render(request, 'portal/login.html', {'error': 'Invalid username or password.'})
    linked = user.get('linked_employee_id')
    if not linked:
        return _render(request, 'portal/login.html', {'error': 'No linked employee account.'})
    employee = await asyncio.to_thread(db.get_employee, linked)
    if not employee:
        return _render(request, 'portal/login.html', {'error': 'Linked employee not found.'})
    request.session['portal_mobile_user_id'] = user['id']
    return RedirectResponse('/portal', status_code=302)


@app.get('/portal/logout')
async def portal_logout(request: Request):
    request.session.pop('portal_mobile_user_id', None)
    return RedirectResponse('/portal/login', status_code=302)


@app.get('/portal', response_class=HTMLResponse)
async def portal_home(request: Request):
    redirect = require_portal_redirect(request)
    if redirect:
        return redirect
    user = get_portal_session(request)
    linked = user.get('linked_employee_id')
    employee = await asyncio.to_thread(db.get_employee, linked)
    role = str((employee or {}).get('role') or '').upper()
    if role == 'TEACHER':
        return RedirectResponse('/portal/teacher', status_code=302)
    if role == 'STUDENT':
        return RedirectResponse('/portal/student', status_code=302)
    return _render(request, 'portal/base.html', {})


@app.get('/portal/teacher', response_class=HTMLResponse)
async def portal_teacher(request: Request):
    redirect = require_portal_redirect(request)
    if redirect:
        return redirect
    user = get_portal_session(request)
    linked = user.get('linked_employee_id')
    teacher = await asyncio.to_thread(db.get_employee, linked)
    if not teacher or str(teacher.get('role') or '').upper() != 'TEACHER':
        return RedirectResponse('/portal', status_code=302)
    sponsored = await asyncio.to_thread(db.get_teacher_classes, linked)
    teaching_classes = await asyncio.to_thread(db.get_teacher_teaching_classes, linked)
    seen = set()
    classes = []
    for cls in sponsored + teaching_classes:
        if cls['id'] in seen:
            continue
        seen.add(cls['id'])
        classes.append(cls)
    assignments = [
        a for a in await asyncio.to_thread(db.list_teaching_assignments)
        if a['teacher_id'] == linked
    ]
    schedule = await asyncio.to_thread(db.get_teacher_schedule, linked)
    class_students = {cls['id']: await asyncio.to_thread(db.get_students_in_class, cls['id']) for cls in classes}
    return _render(
        request,
        'portal/teacher.html',
        {
            'teacher': teacher,
            'classes': classes,
            'assignments': assignments,
            'schedule': schedule,
            'class_students': class_students,
            'days': db.DAY_NAMES,
        },
    )


@app.get('/portal/student', response_class=HTMLResponse)
async def portal_student(request: Request):
    redirect = require_portal_redirect(request)
    if redirect:
        return redirect
    user = get_portal_session(request)
    linked = user.get('linked_employee_id')
    student = await asyncio.to_thread(db.get_employee, linked)
    if not student or str(student.get('role') or '').upper() != 'STUDENT':
        return RedirectResponse('/portal', status_code=302)
    assignments = await asyncio.to_thread(db.get_student_assignments, linked)
    materials = await asyncio.to_thread(db.get_student_materials, linked)
    report = await asyncio.to_thread(db.get_student_report_card, linked)
    return _render(
        request,
        'portal/student.html',
        {
            'student': student,
            'assignments': assignments,
            'materials': materials,
            'report': report,
        },
    )


@app.get('/portal/materials/{material_id}/download')
async def portal_download_material(request: Request, material_id: int):
    redirect = require_portal_redirect(request)
    if redirect:
        return redirect
    user = get_portal_session(request)
    linked = user.get('linked_employee_id')
    student = await asyncio.to_thread(db.get_employee, linked)
    if not student or str(student.get('role') or '').upper() != 'STUDENT':
        raise HTTPException(403, 'Students only.')
    material = await asyncio.to_thread(db.get_learning_material, material_id)
    if not material:
        raise HTTPException(404, 'Material not found.')
    allowed_ids = {m['id'] for m in await asyncio.to_thread(db.get_student_materials, linked)}
    if material_id not in allowed_ids:
        raise HTTPException(403, 'Not allowed.')
    path = MATERIALS_DIR / material['stored_path']
    if not path.exists():
        raise HTTPException(404, 'File not found.')
    return FileResponse(path, filename=material['original_filename'])


def _clean_room_payload(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Room details must be a JSON object.")
    name = str(data.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "Room name is required.")
    if len(name) > 100:
        raise HTTPException(400, "Room name must be 100 characters or fewer.")
    raw_capacity = data.get("capacity")
    capacity: Optional[int] = None
    if raw_capacity not in (None, ""):
        try:
            capacity = int(raw_capacity)
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "Room capacity must be a whole number.") from exc
        if capacity < 1 or capacity > 10000:
            raise HTTPException(400, "Room capacity must be between 1 and 10000.")
    return {"name": name, "capacity": capacity}


def _room_name_exists(name: str, exclude_id: Optional[int] = None) -> bool:
    wanted = name.casefold()
    return any(
        room["name"].casefold() == wanted and room["id"] != exclude_id
        for room in db.list_rooms()
    )


@app.get("/api/rooms")
async def api_list_rooms(request: Request):
    if denied := _deny_api(request):
        return denied
    return db.list_rooms()


@app.post("/api/rooms")
async def api_create_room(request: Request):
    if denied := _deny_api(request):
        return denied
    cleaned = _clean_room_payload(await request.json())
    if _room_name_exists(cleaned["name"]):
        raise HTTPException(400, "A room with this name already exists.")
    return db.create_room(cleaned["name"], cleaned["capacity"])


@app.patch("/api/rooms/{room_id}")
async def api_update_room(request: Request, room_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_room(room_id):
        raise HTTPException(404, "Room not found.")
    cleaned = _clean_room_payload(await request.json())
    if _room_name_exists(cleaned["name"], exclude_id=room_id):
        raise HTTPException(400, "A room with this name already exists.")
    db.update_room(room_id, cleaned["name"], cleaned["capacity"])
    return db.get_room(room_id)


@app.delete("/api/rooms/{room_id}")
async def api_delete_room(request: Request, room_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_room(room_id):
        raise HTTPException(404, "Room not found.")
    db.delete_room(room_id)
    return {"ok": True}


_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _clean_period_payload(data: Any) -> dict[str, str]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Period details must be a JSON object.")
    label = str(data.get("label") or "").strip()
    if not label:
        raise HTTPException(400, "Period label is required.")
    if len(label) > 50:
        raise HTTPException(400, "Period label must be 50 characters or fewer.")
    start_time = str(data.get("start_time") or "").strip()
    end_time = str(data.get("end_time") or "").strip()
    if not _TIME_PATTERN.match(start_time) or not _TIME_PATTERN.match(end_time):
        raise HTTPException(400, "Use HH:MM times, for example 08:00.")
    if end_time <= start_time:
        raise HTTPException(400, "End time must be after start time.")
    return {"label": label, "start_time": start_time, "end_time": end_time}


def _period_label_exists(label: str, exclude_id: Optional[int] = None) -> bool:
    wanted = label.casefold()
    return any(
        period["label"].casefold() == wanted and period["id"] != exclude_id
        for period in db.list_periods()
    )


def _period_overlaps(
    start_time: str, end_time: str, exclude_id: Optional[int] = None
) -> Optional[dict[str, Any]]:
    for period in db.list_periods():
        if period["id"] == exclude_id:
            continue
        if start_time < period["end_time"] and period["start_time"] < end_time:
            return period
    return None


@app.get("/api/periods")
async def api_list_periods(request: Request):
    if denied := _deny_api(request):
        return denied
    return db.list_periods()


@app.post("/api/periods")
async def api_create_period(request: Request):
    if denied := _deny_api(request):
        return denied
    cleaned = _clean_period_payload(await request.json())
    if _period_label_exists(cleaned["label"]):
        raise HTTPException(400, "A period with this label already exists.")
    conflict = _period_overlaps(
        cleaned["start_time"], cleaned["end_time"]
    )
    if conflict:
        raise HTTPException(
            400,
            f"This period overlaps with {conflict['label']}.",
        )
    return db.create_period(
        cleaned["label"], cleaned["start_time"], cleaned["end_time"]
    )


@app.patch("/api/periods/{period_id}")
async def api_update_period(request: Request, period_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_period(period_id):
        raise HTTPException(404, "Period not found.")
    cleaned = _clean_period_payload(await request.json())
    if _period_label_exists(cleaned["label"], exclude_id=period_id):
        raise HTTPException(400, "A period with this label already exists.")
    conflict = _period_overlaps(
        cleaned["start_time"], cleaned["end_time"], exclude_id=period_id
    )
    if conflict:
        raise HTTPException(
            400,
            f"This period overlaps with {conflict['label']}.",
        )
    db.update_period(
        period_id, cleaned["label"], cleaned["start_time"], cleaned["end_time"]
    )
    return db.get_period(period_id)


@app.delete("/api/periods/{period_id}")
async def api_delete_period(request: Request, period_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_period(period_id):
        raise HTTPException(404, "Period not found.")
    db.delete_period(period_id)
    return {"ok": True}


@app.get("/api/timetable")
async def api_list_timetable(
    request: Request,
    class_id: Optional[int] = None,
    teacher_id: Optional[str] = None,
    room_id: Optional[int] = None,
    day_of_week: Optional[int] = None,
):
    if denied := _deny_api(request):
        return denied
    if day_of_week is not None and day_of_week not in db.DAY_NAMES:
        raise HTTPException(400, "Day of week must be between 1 and 7.")
    return db.list_timetable_entries(
        class_id=class_id,
        teacher_id=teacher_id,
        room_id=room_id,
        day_of_week=day_of_week,
    )


@app.post("/api/timetable")
async def api_create_timetable_entry(request: Request):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, "Lesson details must be a JSON object.")
    try:
        class_id = int(payload.get("class_id"))
        subject_id = int(payload.get("subject_id"))
        room_id = int(payload.get("room_id"))
        period_id = int(payload.get("period_id"))
        day_of_week = int(payload.get("day_of_week"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            400, "Choose a class, subject, room, period, and day."
        ) from exc
    if not any(cls["id"] == class_id for cls in db.list_classes()):
        raise HTTPException(400, "Choose a valid class.")
    if not db.get_subject(subject_id):
        raise HTTPException(400, "Choose a valid subject.")
    teacher_id = str(payload.get("teacher_id") or "").strip()
    teacher = db.get_employee(teacher_id) if teacher_id else None
    if (
        not teacher
        or not teacher.get("is_active")
        or str(teacher.get("role") or "").upper() != "TEACHER"
    ):
        raise HTTPException(400, "Choose an active teacher.")
    if not db.get_room(room_id):
        raise HTTPException(400, "Choose a valid room.")
    if not db.get_period(period_id):
        raise HTTPException(400, "Choose a valid period.")
    if day_of_week not in db.DAY_NAMES:
        raise HTTPException(400, "Day of week must be between 1 and 7.")
    assigned = any(
        item["class_id"] == class_id
        and item["subject_id"] == subject_id
        and item["teacher_id"] == teacher_id
        for item in db.get_class_teaching_assignments(class_id)
    )
    if not assigned:
        raise HTTPException(
            400,
            "Assign this teacher to the subject for this class first.",
        )
    clash = db.find_timetable_clash(
        class_id, teacher_id, room_id, period_id, day_of_week
    )
    if clash:
        raise HTTPException(400, clash)
    try:
        return db.add_timetable_entry(
            class_id, subject_id, teacher_id, room_id, period_id, day_of_week
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            400, "This lesson clashes with another lesson on the timetable."
        ) from exc


@app.delete("/api/timetable/{entry_id}")
async def api_delete_timetable_entry(request: Request, entry_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_timetable_entry(entry_id):
        raise HTTPException(404, "Timetable lesson not found.")
    db.delete_timetable_entry(entry_id)
    return {"ok": True}


@app.get("/api/teachers/{teacher_id}/schedule")
async def api_teacher_schedule(request: Request, teacher_id: str):
    if denied := _deny_api(request):
        return denied
    teacher = db.get_employee(teacher_id)
    if not teacher:
        raise HTTPException(404, "Teacher not found.")
    return db.get_teacher_schedule(teacher_id)


@app.post("/api/classes")
async def api_create_class(request: Request):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "Class name is required.")
    cls = db.create_class(name)
    return cls


@app.patch("/api/classes/{class_id}")
async def api_update_class(request: Request, class_id: int):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "Class name is required.")
    db.update_class(class_id, name)
    return {"ok": True}


@app.delete("/api/classes/{class_id}")
async def api_delete_class(request: Request, class_id: int):
    if denied := _deny_api(request):
        return denied
    # delete class and any associations
    db.delete_class(class_id)
    return {"ok": True}


@app.get("/api/dashboard")
async def api_dashboard(request: Request):
    if denied := _deny_api(request):
        return denied
    return db.dashboard_metrics()


@app.get("/api/employees")
async def api_employees(request: Request):
    if denied := _deny_api(request):
        return denied
    return db.list_employees()


@app.patch("/api/employees/{emp_id}")
async def api_employee_update(request: Request, emp_id: str):
    if denied := _deny_api(request):
        return denied
    if not db.get_employee(emp_id):
        raise HTTPException(404, "Employee not found")
    payload = await request.json()
    fields = {}
    if "name" in payload:
        fields["name"] = str(payload["name"]).strip()
    if "department" in payload:
        fields["department"] = str(payload["department"]).strip()
    if "is_active" in payload:
        fields["is_active"] = 1 if payload["is_active"] else 0
    db.update_employee(emp_id, **fields)
    if "is_active" in fields:
        rebuild_match_cache()
    return db.get_employee(emp_id)


@app.delete("/api/employees/{emp_id}")
async def api_employee_delete(request: Request, emp_id: str):
    if denied := _deny_api(request):
        return denied
    if not db.get_employee(emp_id):
        raise HTTPException(404, "Employee not found")
    db.delete_employee(emp_id)
    face_dir = FACES_DIR / emp_id
    if face_dir.exists():
        for path in face_dir.glob("*"):
            path.unlink()
        face_dir.rmdir()
    rebuild_match_cache()
    return {"ok": True}


@app.get("/media/faces/{emp_id}/{pose}")
async def media_face(request: Request, emp_id: str, pose: str):
    redirect = require_admin_redirect(request)
    if redirect:
        raise HTTPException(401, "Unauthorized")
    path = FACES_DIR / emp_id / f"{pose}.jpg"
    if not path.exists():
        raise HTTPException(404, "Not found")
    return FileResponse(path)


@app.get("/api/logs")
async def api_logs(
    request: Request,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    department: Optional[str] = None,
    status_filter: Optional[str] = None,
    kiosk_id: Optional[int] = None,
):
    if denied := _deny_api(request):
        return denied
    return db.query_logs(
        start_date,
        end_date,
        department or None,
        status_filter or None,
        kiosk_id,
    )


@app.post("/api/logs/manual")
async def api_manual_log(request: Request):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    emp_id = payload.get("employee_id")
    if not emp_id or not db.get_employee(emp_id):
        raise HTTPException(400, "Unknown employee")
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "A reason is required for attendance corrections.")
    if len(reason) > 500:
        raise HTTPException(400, "Correction reason must be 500 characters or fewer.")
    action = payload.get("action")
    day = payload.get("date") or datetime.now().strftime("%Y-%m-%d")
    if action == "absent":
        db.delete_logs_for_employee_on_date(emp_id, day, reason)
        return {"ok": True, "action": "absent"}
    event_type = payload.get("event_type") or "CHECK_IN"
    status_value = payload.get("status") or "MANUAL"
    timestamp = payload.get("timestamp")
    record = db.insert_manual_log(emp_id, event_type, status_value, reason, timestamp)
    return record


@app.get('/admin/classes/{class_id}', response_class=HTMLResponse)
async def admin_class_detail(request: Request, class_id: int):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    cls_row = None
    for c in db.list_classes():
        if c['id'] == class_id:
            cls_row = c
            break
    if not cls_row:
        raise HTTPException(404, 'Class not found')
    students = db.get_students_in_class(class_id)
    sponsors = db.get_class_sponsors(class_id)
    sponsor_ids = {teacher["id"] for teacher in sponsors}
    sponsor_candidates = db.list_class_sponsor_candidates()
    return _render(
        request,
        'admin/class_detail.html',
        {
            'class': cls_row,
            'students': students,
            'sponsors': sponsors,
            'sponsor_candidates': sponsor_candidates,
            'sponsor_ids': sponsor_ids,
            'teaching_assignments': db.get_class_teaching_assignments(class_id),
            'subjects': db.list_subjects(),
            'teaching_candidates': db.list_teaching_candidates(),
            'active': 'classes',
        },
    )


@app.get('/admin/teachers/{teacher_id}/portal', response_class=HTMLResponse)
async def admin_teacher_portal(request: Request, teacher_id: str):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    teacher = db.get_employee(teacher_id)
    if (
        not teacher
        or str(teacher.get('role') or '').upper() != 'TEACHER'
    ):
        raise HTTPException(404, 'Teacher not found')
    sponsored = db.get_teacher_classes(teacher_id)
    teaching_classes = db.get_teacher_teaching_classes(teacher_id)
    # Merge unique classes.
    seen = set()
    classes = []
    for cls in sponsored + teaching_classes:
        if cls['id'] in seen:
            continue
        seen.add(cls['id'])
        classes.append(cls)
    assignments = [
        a for a in db.list_teaching_assignments()
        if a['teacher_id'] == teacher_id
    ]
    schedule = db.get_teacher_schedule(teacher_id)
    # Students per class.
    class_students = {
        cls['id']: db.get_students_in_class(cls['id']) for cls in classes
    }
    return _render(
        request,
        'admin/teacher_portal.html',
        {
            'teacher': teacher,
            'classes': classes,
            'assignments': assignments,
            'schedule': schedule,
            'class_students': class_students,
            'days': db.DAY_NAMES,
            'active': 'teachers',
        },
    )


@app.get("/api/classes/{class_id}/teaching-assignments")
async def api_class_teaching_assignments(request: Request, class_id: int):
    if denied := _deny_api(request):
        return denied
    if not any(cls["id"] == class_id for cls in db.list_classes()):
        raise HTTPException(404, "Class not found.")
    return db.get_class_teaching_assignments(class_id)


@app.post("/api/classes/{class_id}/teaching-assignments")
async def api_add_teaching_assignment(request: Request, class_id: int):
    if denied := _deny_api(request):
        return denied
    if not any(cls["id"] == class_id for cls in db.list_classes()):
        raise HTTPException(404, "Class not found.")
    payload = await request.json()
    try:
        subject_id = int(payload.get("subject_id"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Choose a subject.") from exc
    if not db.get_subject(subject_id):
        raise HTTPException(400, "Choose a valid subject.")
    teacher_id = str(payload.get("teacher_id") or "").strip()
    teacher = db.get_employee(teacher_id) if teacher_id else None
    if (
        not teacher
        or not teacher.get("is_active")
        or str(teacher.get("role") or "").upper() != "TEACHER"
    ):
        raise HTTPException(400, "Choose an active teacher.")
    existing = db.get_class_teaching_assignments(class_id)
    if any(
        item["subject_id"] == subject_id and item["teacher_id"] == teacher_id
        for item in existing
    ):
        raise HTTPException(
            400,
            "This teacher is already assigned to this subject for this class.",
        )
    return db.add_teaching_assignment(class_id, subject_id, teacher_id)


@app.delete("/api/teaching-assignments/{assignment_id}")
async def api_remove_teaching_assignment(request: Request, assignment_id: int):
    if denied := _deny_api(request):
        return denied
    if not db.get_teaching_assignment(assignment_id):
        raise HTTPException(404, "Teaching assignment not found.")
    db.remove_teaching_assignment(assignment_id)
    return {"ok": True}


@app.get('/admin/classes/{class_id}/attendance', response_class=HTMLResponse)
async def admin_class_attendance(request: Request, class_id: int):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    cls_row = None
    for c in db.list_classes():
        if c['id'] == class_id:
            cls_row = c
            break
    if not cls_row:
        raise HTTPException(404, 'Class not found')
    date = request.query_params.get('date') or _today()
    period_id_raw = request.query_params.get('period_id')
    period_id = int(period_id_raw) if period_id_raw else None
    students = db.get_students_in_class(class_id)
    attendance = db.list_class_attendance(class_id, date, period_id)
    by_student = {row['student_id']: row for row in attendance}
    for s in students:
        s['attendance_status'] = by_student.get(s['id'], {}).get('status', '')
        s['attendance_note'] = by_student.get(s['id'], {}).get('note', '')
    return _render(
        request,
        'admin/class_attendance.html',
        {
            'class': cls_row,
            'students': students,
            'date': date,
            'period_id': period_id,
            'periods': db.list_periods(),
            'active': 'classes',
        },
    )


@app.get('/api/classes/{class_id}/attendance')
async def api_get_class_attendance(
    request: Request, class_id: int, date: str, period_id: Optional[int] = None
):
    if denied := _deny_api(request):
        return denied
    if not any(cls['id'] == class_id for cls in db.list_classes()):
        raise HTTPException(404, 'Class not found')
    return db.list_class_attendance(class_id, date, period_id)


@app.post('/api/classes/{class_id}/attendance')
async def api_mark_class_attendance(request: Request, class_id: int):
    if denied := _deny_api(request):
        return denied
    if not any(cls['id'] == class_id for cls in db.list_classes()):
        raise HTTPException(404, 'Class not found')
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(400, 'Attendance details must be a JSON object.')
    date = str(payload.get('date') or '').strip()
    if not date:
        raise HTTPException(400, 'Choose a date.')
    period_id = payload.get('period_id')
    if period_id is not None and period_id != '':
        try:
            period_id = int(period_id)
        except (TypeError, ValueError):
            raise HTTPException(400, 'Choose a valid period.')
        if not db.get_period(period_id):
            raise HTTPException(400, 'Choose a valid period.')
    else:
        period_id = None
    records = payload.get('records')
    if not isinstance(records, list):
        raise HTTPException(400, 'Provide attendance records.')
    valid_students = {s['id'] for s in db.get_students_in_class(class_id)}
    cleaned_records = []
    for item in records:
        if not isinstance(item, dict):
            continue
        sid = str(item.get('student_id') or '').strip()
        status = str(item.get('status') or '').strip()
        if not sid or not status:
            continue
        if sid not in valid_students:
            raise HTTPException(400, 'Student is not in this class.')
        if status not in ('present', 'absent', 'late', 'excused'):
            raise HTTPException(400, 'Status must be present, absent, late, or excused.')
        cleaned_records.append({
            'student_id': sid,
            'status': status,
            'note': str(item.get('note') or '').strip(),
        })
    db.mark_class_attendance(class_id, date, period_id, cleaned_records)
    return {'ok': True, 'count': len(cleaned_records)}


@app.put('/api/classes/{class_id}/sponsors')
async def api_set_class_sponsors(request: Request, class_id: int):
    if denied := _deny_api(request):
        return denied
    if not any(cls["id"] == class_id for cls in db.list_classes()):
        raise HTTPException(404, 'Class not found.')
    payload = await request.json()
    teacher_ids = payload.get("teacher_ids")
    if not isinstance(teacher_ids, list) or any(not isinstance(item, str) for item in teacher_ids):
        raise HTTPException(400, 'teacher_ids must be a list of employee IDs.')
    teacher_ids = list(dict.fromkeys(item.strip() for item in teacher_ids))
    eligible_ids = {teacher["id"] for teacher in db.list_class_sponsor_candidates()}
    invalid_ids = set(teacher_ids) - eligible_ids
    if invalid_ids:
        raise HTTPException(400, 'Sponsors must be active teachers, staff, or employees.')
    db.set_class_sponsors(class_id, teacher_ids)
    return {"ok": True, "sponsors": db.get_class_sponsors(class_id)}


@app.post('/admin/classes/{class_id}/import')
async def admin_class_import(request: Request, class_id: int, file: UploadFile = File(...)):
    redirect = require_admin_redirect(request)
    if redirect:
        return redirect
    # basic CSV import without images — creates employees and assigns them to this class
    content = await file.read()
    try:
        text = content.decode('utf-8')
    except Exception:
        raise HTTPException(400, 'Could not read uploaded file as UTF-8')
    reader = csv.DictReader(io.StringIO(text))
    imported_new = 0
    assigned_existing = 0
    errors: list[str] = []
    max_rows = 2000
    for i, row in enumerate(reader, start=1):
        if i > max_rows:
            errors.append(f'Import aborted: exceeds maximum of {max_rows} rows')
            break
        name = (row.get('name') or '').strip()
        dept = (row.get('department') or '').strip() or 'Unassigned'
        emp_id = (row.get('employee_id') or '').strip()
        role = (row.get('role') or 'STUDENT').upper()
        consent = 1 if str(row.get('consent_given') or '').strip().lower() in ('1', 'true', 'yes') else 0
        if not name:
            errors.append(f'Row {i}: missing name')
            continue
        if emp_id:
            existing = db.get_employee(emp_id)
            if existing:
                try:
                    db.assign_student_to_class(emp_id, class_id)
                    assigned_existing += 1
                except Exception as exc:
                    errors.append(f'Row {i}: could not assign existing {emp_id}: {exc}')
                continue
        # create new employee with a generated ID
        if not emp_id:
            emp_id = db.next_employee_id()
        # ensure emp_id is unique (append suffix if needed)
        base = emp_id
        suffix = 1
        while db.get_employee(emp_id):
            emp_id = f"{base}-{suffix}"
            suffix += 1
        try:
            db.create_employee(emp_id, name, dept, role=role, consent_given=consent)
            db.assign_student_to_class(emp_id, class_id)
            imported_new += 1
        except Exception as exc:
            errors.append(f'Row {i}: {exc}')
    return JSONResponse({'imported_new': imported_new, 'assigned_existing': assigned_existing, 'errors': errors})


@app.post('/api/employees/{emp_id}/classes')
async def api_set_employee_classes(request: Request, emp_id: str):
    if denied := _deny_api(request):
        return denied
    if not db.get_employee(emp_id):
        raise HTTPException(404, 'Employee not found')
    payload = await request.json()
    class_ids = payload.get('class_ids') or []
    try:
        ids = [int(x) for x in class_ids]
    except Exception:
        raise HTTPException(400, 'class_ids must be a list of integers')
    db.set_student_classes(emp_id, ids)
    return {'ok': True}


@app.get("/api/logs/audit")
async def api_log_audit(request: Request):
    if denied := _deny_api(request):
        return denied
    return db.query_log_audit()


@app.get("/api/logs/audit/export")
async def api_export_log_audit(request: Request, fmt: str = "csv"):
    if denied := _deny_api(request):
        return denied
    if fmt not in {"csv", "xlsx"}:
        raise HTTPException(400, "Format must be csv or xlsx.")
    rows = db.query_log_audit(limit=None)
    headers = [
        "changed_at",
        "action",
        "employee_id",
        "name",
        "department",
        "actor",
        "reason",
        "attendance_log_id",
        "before_data",
        "after_data",
    ]
    if fmt == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "Correction history"
        ws.append(headers)
        for row in rows:
            ws.append([row.get(header) for header in headers])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=attendance-corrections.xlsx"},
        )
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=headers, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({header: row.get(header) for header in headers})
    data = io.BytesIO(buf.getvalue().encode("utf-8"))
    return StreamingResponse(
        data,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=attendance-corrections.csv"},
    )


@app.get("/api/logs/kiosk-summary")
async def api_logs_kiosk_summary(
    request: Request,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    department: Optional[str] = None,
    status_filter: Optional[str] = None,
    kiosk_id: Optional[int] = None,
):
    if denied := _deny_api(request):
        return denied
    return db.query_kiosk_attendance_summary(
        start_date,
        end_date,
        department or None,
        status_filter or None,
        kiosk_id,
    )


@app.patch("/api/logs/{log_id}")
async def api_edit_log(request: Request, log_id: int):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "A reason is required for attendance corrections.")
    if len(reason) > 500:
        raise HTTPException(400, "Correction reason must be 500 characters or fewer.")
    fields = {}
    for key in ("timestamp", "event_type", "status"):
        if key in payload:
            fields[key] = payload[key]
    if not fields:
        raise HTTPException(400, "At least one attendance field is required.")
    if not db.get_log(log_id):
        raise HTTPException(404, "Attendance record not found.")
    db.update_log(log_id, reason=reason, **fields)
    return {"ok": True}


@app.get("/api/logs/export")
async def api_export_logs(
    request: Request,
    fmt: str = "csv",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    department: Optional[str] = None,
    status_filter: Optional[str] = None,
    kiosk_id: Optional[int] = None,
):
    if denied := _deny_api(request):
        return denied
    rows = db.query_logs(
        start_date,
        end_date,
        department or None,
        status_filter or None,
        kiosk_id,
    )
    headers = [
        "id",
        "employee_id",
        "name",
        "department",
        "timestamp",
        "event_type",
        "status",
        "confidence_score",
        "kiosk_name",
        "kiosk_location",
    ]
    if fmt == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "Attendance"
        ws.append(headers)
        for row in rows:
            ws.append([row.get(h) for h in headers])
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=attendance.xlsx"},
        )
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=headers, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({h: row.get(h) for h in headers})
    data = io.BytesIO(buf.getvalue().encode("utf-8"))
    return StreamingResponse(
        data,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=attendance.csv"},
    )


@app.get("/api/settings")
async def api_get_settings(request: Request):
    if denied := _deny_api(request):
        return denied
    return _public_settings()


@app.post("/api/settings")
async def api_save_settings(request: Request):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    allowed = {
        "office_start_time",
        "late_margin_minutes",
        "detection_cooldown_seconds",
        "checkout_gap_minutes",
        "matching_threshold",
        "automatic_backups_enabled",
        "backup_interval_hours",
        "backup_retention_count",
        "backup_directory",
        "camera_enabled",
        "camera_source",
        "camera_device_id",
        "camera_url",
    }
    updates = {k: str(v) for k, v in payload.items() if k in allowed}
    if "automatic_backups_enabled" in updates:
        enabled = updates["automatic_backups_enabled"].lower()
        if enabled not in {"true", "false"}:
            raise HTTPException(400, "Automatic backups must be enabled or disabled.")
        updates["automatic_backups_enabled"] = enabled
    if "backup_interval_hours" in updates:
        try:
            interval = int(updates["backup_interval_hours"])
        except ValueError as exc:
            raise HTTPException(400, "Backup interval must be a whole number of hours.") from exc
        if not 1 <= interval <= 720:
            raise HTTPException(400, "Backup interval must be between 1 and 720 hours.")
        updates["backup_interval_hours"] = str(interval)
    if "backup_retention_count" in updates:
        try:
            retention = int(updates["backup_retention_count"])
        except ValueError as exc:
            raise HTTPException(400, "Backup retention must be a whole number.") from exc
        if not 1 <= retention <= 365:
            raise HTTPException(400, "Backup retention must be between 1 and 365 archives.")
        updates["backup_retention_count"] = str(retention)
    if "backup_directory" in updates:
        directory = updates["backup_directory"].strip()
        if not directory or len(directory) > 500:
            raise HTTPException(400, "Enter a backup folder path up to 500 characters.")
        try:
            backups.resolve_backup_directory(directory).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(400, f"Cannot use backup folder: {exc}") from exc
        updates["backup_directory"] = directory
    if "camera_enabled" in updates:
        enabled = updates["camera_enabled"].lower()
        if enabled not in {"true", "false"}:
            raise HTTPException(400, "Camera must be enabled or disabled.")
        updates["camera_enabled"] = enabled
    if "camera_source" in updates:
        source = updates["camera_source"].strip().lower()
        if source not in {"device", "url"}:
            raise HTTPException(400, "Choose a valid camera source.")
        updates["camera_source"] = source
    if "camera_device_id" in updates:
        device_id = updates["camera_device_id"].strip()
        if len(device_id) > 200:
            raise HTTPException(400, "Camera device id must be 200 characters or fewer.")
        updates["camera_device_id"] = device_id
    if "camera_url" in updates:
        url = updates["camera_url"].strip()
        if len(url) > 500:
            raise HTTPException(400, "Camera URL must be 500 characters or fewer.")
        updates["camera_url"] = _normalize_camera_url(url)
    effective_source = updates.get(
        "camera_source", db.get_setting("camera_source") or "device"
    )
    effective_url = updates.get("camera_url", db.get_setting("camera_url") or "")
    if effective_source == "url" and not effective_url:
        raise HTTPException(400, "Enter the network camera URL for the external camera.")
    db.set_settings(updates)
    return _public_settings()


@app.get("/api/backup")
async def api_backup(request: Request):
    if denied := _deny_api(request):
        return denied
    _, _, retention_count, directory = _backup_preferences()
    async with backup_operation_lock:
        archive = await asyncio.to_thread(backups.create_backup, directory)
        await asyncio.to_thread(
            backups.prune_backups, directory, retention_count
        )
    return FileResponse(
        archive,
        media_type="application/zip",
        filename=archive.name,
    )


@app.get("/api/backup/export")
async def api_backup_export(request: Request):
    if not DESKTOP_MODE:
        raise HTTPException(404, "Desktop backup export is not available.")
    if denied := _deny_api(request):
        return denied
    _, _, retention_count, directory = _backup_preferences()
    async with backup_operation_lock:
        archive = await asyncio.to_thread(backups.create_backup, directory)
        await asyncio.to_thread(
            backups.prune_backups, directory, retention_count
        )

    ticket = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _backup_export_tickets_lock:
        expired = [
            key for key, (_, expires_at) in _backup_export_tickets.items()
            if expires_at <= now
        ]
        for key in expired:
            del _backup_export_tickets[key]
        _backup_export_tickets[ticket] = (archive, now + 300)
    return {"ticket": ticket, "filename": archive.name}


@app.post("/api/backup/verify")
async def api_verify_backup(request: Request, file: UploadFile = File(...)):
    if denied := _deny_api(request):
        return denied
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(400, "Select a ZIP backup file.")
    if file.size is not None and file.size > backups.MAX_ARCHIVE_BYTES:
        raise HTTPException(413, "Backup file exceeds the 4 GiB limit.")
    try:
        result = await asyncio.to_thread(backups.verify_backup, file.file)
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        logger.exception("Could not verify the uploaded attendance backup.")
        raise HTTPException(500, f"Could not verify backup: {exc}") from exc
    except Exception as exc:
        logger.exception("Could not verify the uploaded attendance backup.")
        raise HTTPException(500, "Could not verify this backup.") from exc
    finally:
        await file.close()
    return result


@app.post("/api/backup/restore")
async def api_restore_backup(request: Request, file: UploadFile = File(...)):
    if denied := _deny_api(request):
        return denied
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(400, "Select a ZIP backup file.")
    if file.size is not None and file.size > backups.MAX_ARCHIVE_BYTES:
        raise HTTPException(413, "Backup file exceeds the 4 GiB restore limit.")
    _, _, _, directory = _backup_preferences()
    try:
        async with backup_operation_lock:
            safety_backup = await asyncio.to_thread(
                backups.restore_backup, file.file, directory
            )
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:
        logger.exception("Could not restore the uploaded attendance backup.")
        raise HTTPException(500, f"Could not restore backup: {exc}") from exc
    except Exception as exc:
        logger.exception("Could not restore the uploaded attendance backup.")
        raise HTTPException(500, "Restore failed. The pre-restore safety backup was retained.") from exc
    finally:
        await file.close()
    return {
        "ok": True,
        "message": "Backup restored successfully.",
        "safety_backup": safety_backup.name,
        "safety_backup_path": str(safety_backup),
    }


@app.post("/api/preview-match")
async def api_preview_match(request: Request):
    if denied := _deny_api(request):
        return denied
    payload = await request.json()
    raw = _decode_data_url(payload.get("image", ""))
    frame = decode_image(raw)
    if frame is None:
        raise HTTPException(400, "Invalid image")
    analysis = analyze_frame(frame)
    quality = analysis["quality"]
    if quality["face_count"] != 1:
        return {"quality": quality, "matches": []}
    embedding = analysis["faces"][0]["embedding"]
    matches = preview_matches(embedding)
    for item in matches:
        emp = db.get_employee(item["employee_id"])
        item["name"] = emp["name"] if emp else item["employee_id"]
    return {
        "quality": quality,
        "matches": matches,
        "threshold": float(db.get_all_settings().get("matching_threshold", "0.36")),
        "bbox": analysis["faces"][0]["bbox"],
        "frame_size": analysis["frame_size"],
    }


def _jpeg_bytes_from_ws_payload(message: Any) -> Optional[bytes]:
    if isinstance(message, bytes):
        return message
    if isinstance(message, str):
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            return None
        image = payload.get("image")
        if image:
            return _decode_data_url(image)
    return None


async def _kiosk_ws_loop(
    ws: WebSocket,
    kiosk_id: Optional[int],
    kiosk_name: Optional[str],
) -> None:
    global _last_unknown_broadcast
    try:
        while True:
            message = await ws.receive()
            if message.get("type") == "websocket.disconnect":
                break
            raw = message.get("bytes") or None
            if raw is None and message.get("text"):
                raw = _jpeg_bytes_from_ws_payload(message["text"])
            if not raw:
                continue
            frame = decode_image(raw)
            if frame is None:
                await ws.send_json(
                    {"faces": [], "error": "Could not decode frame", "toast": None}
                )
                continue
            try:
                analysis = await asyncio.to_thread(analyze_frame, frame)
            except Exception as exc:
                await ws.send_json(
                    {
                        "faces": [],
                        "error": f"Face engine error: {exc}",
                        "toast": None,
                        "frame_size": [frame.shape[1], frame.shape[0]],
                    }
                )
                continue
            await _handle_analysis(ws, analysis, kiosk_id, kiosk_name)
    except WebSocketDisconnect:
        return


async def _handle_analysis(
    ws: WebSocket,
    analysis: dict[str, Any],
    kiosk_id: Optional[int],
    kiosk_name: Optional[str],
) -> None:
    global _last_unknown_broadcast
    quality = analysis["quality"]
    faces = analysis["faces"]
    toast = None
    color = "yellow"
    extras: dict[str, Any] = {}

    if quality["face_count"] > 1 or (
        quality["face_count"] == 0 and quality["issues"]
    ):
        payload_faces = _face_payload(
            faces,
            "red" if quality["face_count"] > 1 else "yellow",
        )
        if quality["face_count"] > 1 and time.time() - _last_unknown_broadcast > 5:
            _last_unknown_broadcast = time.time()
            await hub.broadcast(
                {
                    "kind": "error",
                    "name": None,
                    "message": "Multiple faces detected",
                }
            )
        await ws.send_json(
            {
                "faces": payload_faces,
                "frame_size": analysis["frame_size"],
                "quality": quality,
                "toast": None,
                "error": (
                    "; ".join(quality["issues"])
                    if quality["face_count"] != 1
                    else None
                ),
            }
        )
        return

    if quality["face_count"] == 1:
        face = faces[0]
        match = await asyncio.to_thread(match_embedding, face["embedding"])
        if match["matched"]:
            color = "green"
            employee = db.get_employee(match["employee_id"])
            extras = {
                "name": employee["name"] if employee else match["employee_id"],
                "employee_id": match["employee_id"],
                "distance": match["distance"],
            }
            result = await asyncio.to_thread(
                evaluate_recognition,
                match["employee_id"],
                match["confidence"],
                kiosk_id=kiosk_id,
            )
            name = extras["name"]
            if result["action"] == "ALREADY_MARKED":
                toast = {"type": "info", "message": f"Already marked — {name}"}
            elif result["action"] == "CHECK_OUT":
                toast = {
                    "type": "success",
                    "message": f"Goodbye, {name}! Status: Checkout",
                }
                await hub.broadcast(
                    {
                        "kind": "known",
                        "name": name,
                        "employee_id": match["employee_id"],
                        "kiosk_id": kiosk_id,
                        "kiosk_name": kiosk_name,
                        "message": "Checkout",
                    }
                )
            else:
                label = "On Time" if result["status"] == "ON_TIME" else "Late"
                toast = {
                    "type": "late" if result["status"] == "LATE" else "success",
                    "message": f"Welcome, {name}! Status: {label}",
                }
                await hub.broadcast(
                    {
                        "kind": "known",
                        "name": name,
                        "employee_id": match["employee_id"],
                        "kiosk_id": kiosk_id,
                        "kiosk_name": kiosk_name,
                        "message": f"Check-in ({label})",
                    }
                )
        else:
            color = "yellow"
            extras = {"name": "Unknown", "distance": match["distance"]}
            if time.time() - _last_unknown_broadcast > 5:
                _last_unknown_broadcast = time.time()
                await hub.broadcast(
                    {
                        "kind": "unknown",
                        "name": "Unknown",
                        "kiosk_id": kiosk_id,
                        "kiosk_name": kiosk_name,
                        "message": "Unrecognized face",
                    }
                )

    await ws.send_json(
        {
            "faces": _face_payload(
                faces,
                color,
                extras,
            ),
            "frame_size": analysis["frame_size"],
            "quality": quality,
            "toast": toast,
            "error": None,
        }
    )


@app.websocket("/ws/kiosk")
async def ws_kiosk(ws: WebSocket) -> None:
    if not await _authenticate_kiosk_socket(ws, None):
        return
    await _kiosk_ws_loop(ws, None, None)


@app.websocket("/ws/kiosk/{kiosk_id}")
async def ws_kiosk_with_id(ws: WebSocket, kiosk_id: int) -> None:
    kiosk = get_kiosk(kiosk_id)
    if not kiosk or not kiosk.get("is_active"):
        await ws.accept()
        await ws.close(code=1008)
        return
    if not await _authenticate_kiosk_socket(ws, kiosk_id):
        return
    update_kiosk_heartbeat(kiosk_id)
    set_kiosk_status(kiosk_id, "online")
    await _kiosk_ws_loop(ws, kiosk_id, kiosk["name"])


@app.websocket("/ws/activity")
async def ws_activity(ws: WebSocket) -> None:
    if not await _require_ws_admin(ws):
        return
    await hub.connect(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(ws)


@app.websocket("/ws/enroll")
async def ws_enroll(ws: WebSocket) -> None:
    if not await _require_ws_admin(ws):
        return
    await ws.accept()
    captured: dict[str, dict[str, Any]] = {}
    try:
        while True:
            raw = await ws.receive_text()
            payload = json.loads(raw)
            action = payload.get("type") or payload.get("action")
            if action == "analyze":
                frame = decode_image(_decode_data_url(payload.get("image", "")))
                if frame is None:
                    await ws.send_json({"ok": False, "type": "analyze", "error": "Invalid image"})
                    continue
                try:
                    analysis = await asyncio.to_thread(analyze_frame, frame)
                except Exception as exc:
                    await ws.send_json({"ok": False, "type": "analyze", "error": str(exc)})
                    continue
                face_info = None
                if analysis["faces"]:
                    face_info = {
                        "bbox": analysis["faces"][0]["bbox"],
                    }
                await ws.send_json(
                    {
                        "ok": True,
                        "type": "analyze",
                        "quality": analysis["quality"],
                        "frame_size": analysis["frame_size"],
                        "face": face_info,
                        "captured": list(captured.keys()),
                    }
                )
            elif action == "capture":
                pose = payload.get("pose")
                if pose not in POSE_LABELS:
                    await ws.send_json({"ok": False, "type": "capture", "error": "Unknown pose"})
                    continue
                frame = decode_image(_decode_data_url(payload.get("image", "")))
                if frame is None:
                    await ws.send_json({"ok": False, "type": "capture", "error": "Invalid image"})
                    continue
                try:
                    analysis = await asyncio.to_thread(analyze_frame, frame)
                except Exception as exc:
                    await ws.send_json({"ok": False, "type": "capture", "error": str(exc)})
                    continue
                quality = analysis["quality"]
                if not quality["ok"] or quality["face_count"] != 1:
                    await ws.send_json(
                        {
                            "ok": False,
                            "type": "capture",
                            "error": "; ".join(quality["issues"]) or "Quality check failed",
                            "quality": quality,
                        }
                    )
                    continue
                embedding = analysis["faces"][0]["embedding"]
                duplicate = await asyncio.to_thread(find_duplicate, embedding)
                if duplicate:
                    emp = db.get_employee(duplicate)
                    label = emp["name"] if emp else duplicate
                    await ws.send_json(
                        {
                            "ok": False,
                            "type": "capture",
                            "error": f"This face already matches enrolled user {label} ({duplicate}).",
                            "duplicate_id": duplicate,
                        }
                    )
                    continue
                crop = crop_face(frame, analysis["faces"][0]["bbox"])
                ok, buf = cv2.imencode(".jpg", crop)
                if not ok:
                    await ws.send_json(
                        {"ok": False, "type": "capture", "error": "Could not encode crop"}
                    )
                    continue
                captured[pose] = {
                    "embedding": embedding,
                    "jpeg": buf.tobytes(),
                }
                await ws.send_json(
                    {
                        "ok": True,
                        "type": "capture",
                        "pose": pose,
                        "captured": list(captured.keys()),
                    }
                )
            elif action == "finalize":
                missing = [p for p in POSE_LABELS if p not in captured]
                if missing:
                    await ws.send_json(
                        {
                            "ok": False,
                            "error": f"Missing poses: {', '.join(missing)}",
                            "captured": list(captured.keys()),
                        }
                    )
                    continue
                name = str(payload.get("name") or "").strip()
                role = str(payload.get("role") or "STUDENT").strip().upper()
                if role not in {"STUDENT", "TEACHER", "EMPLOYEE", "STAFF"}:
                    await ws.send_json({"ok": False, "error": "Choose Student, Teacher, Employee, or Staff."})
                    continue
                department = str(payload.get("department") or "").strip()
                if role == "STUDENT":
                    department = department or "Student"
                elif not department:
                    await ws.send_json({"ok": False, "error": "Department is required for employees and staff."})
                    continue
                emp_id = str(payload.get("employee_id") or "").strip()
                if not emp_id:
                    prefix = {"STUDENT": "STU", "TEACHER": "TEACHER", "EMPLOYEE": "EMP", "STAFF": "STAFF"}[role]
                    emp_id = db.next_person_id(prefix)
                try:
                    consent = 1 if int(payload.get("consent_given") or 0) else 0
                    requested_class_ids = payload.get("class_ids") or []
                    if not isinstance(requested_class_ids, list):
                        raise ValueError
                    class_ids = [int(class_id) for class_id in requested_class_ids]
                except (TypeError, ValueError):
                    await ws.send_json({"ok": False, "error": "Invalid consent or class selection."})
                    continue
                if role != "STUDENT" and class_ids:
                    await ws.send_json({"ok": False, "error": "Only students can be assigned to grade classes."})
                    continue
                available_class_ids = {item["id"] for item in db.list_classes()}
                if any(class_id not in available_class_ids for class_id in class_ids):
                    await ws.send_json({"ok": False, "error": "One or more selected classes no longer exist."})
                    continue
                if not name:
                    await ws.send_json({"ok": False, "error": "Full name is required."})
                    continue
                if db.get_employee(emp_id):
                    await ws.send_json({"ok": False, "error": f"Employee ID {emp_id} already exists."})
                    continue
                for pose, item in captured.items():
                    dup = find_duplicate(item["embedding"])
                    if dup:
                        emp = db.get_employee(dup)
                        label = emp["name"] if emp else dup
                        await ws.send_json(
                            {
                                "ok": False,
                                "error": f"Duplicate face matches {label} ({dup}). Enrollment blocked.",
                            }
                        )
                        captured.clear()
                        break
                else:
                    employee = db.create_employee(emp_id, name, department, role=role, consent_given=consent)
                    face_dir = FACES_DIR / emp_id
                    face_dir.mkdir(parents=True, exist_ok=True)
                    for pose, item in captured.items():
                        (face_dir / f"{pose}.jpg").write_bytes(item["jpeg"])
                        db.add_embedding(emp_id, item["embedding"], pose)
                    if class_ids:
                        db.assign_student_to_classes(emp_id, class_ids)
                    rebuild_match_cache()
                    await ws.send_json({"ok": True, "type": "finalize", "employee": employee})
                    captured.clear()
            else:
                await ws.send_json({"ok": False, "error": f"Unknown action {action}"})
    except WebSocketDisconnect:
        return


if __name__ == "__main__":
    from backend.serve import main as serve

    serve()
