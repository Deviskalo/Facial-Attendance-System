"""Automatic Cloudflare quick tunnel for the mobile API."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import database as db
from backend import face_engine
from backend import mobile_discovery
from backend.mobile_tunnel import (
    CloudflareQuickTunnel,
    extract_quick_tunnel_url,
    is_quick_tunnel_host,
    tunnel_command,
)
from backend.serve import tunnel_enabled


def test_extracts_quick_tunnel_url_from_cloudflared_output():
    log = (
        "2026-12-15T12:00:00Z INF +--------------------------------------------------------------------------------------------+\n"
        "2026-12-15T12:00:00Z INF |  https://quiet-river-demo-1234.trycloudflare.com                                            |\n"
    )
    assert (
        extract_quick_tunnel_url(log)
        == "https://quiet-river-demo-1234.trycloudflare.com"
    )
    assert extract_quick_tunnel_url("https://example.com") is None
    assert extract_quick_tunnel_url("") is None
    assert (
        extract_quick_tunnel_url(
            "ERR failed to request quick Tunnel: Post "
            "\"https://api.trycloudflare.com/tunnel\": dial tcp: timeout"
        )
        is None
    )
    assert extract_quick_tunnel_url("https://api.trycloudflare.com") is None


def test_tunnel_host_checks_only_quick_tunnel_names():
    assert is_quick_tunnel_host("quiet-river-demo-1234.trycloudflare.com")
    assert not is_quick_tunnel_host("trycloudflare.com")
    assert not is_quick_tunnel_host("attendance.example.trycloudflare.com.evil.test")
    assert not is_quick_tunnel_host("attendance-host.local")


def test_tunnel_command_points_cloudflared_at_localhost():
    command = tunnel_command("http://127.0.0.1:8000", "cloudflared")

    assert command[:3] == ["cloudflared", "tunnel", "--url"]
    assert "http://127.0.0.1:8000" in command
    assert "--no-autoupdate" in command


def test_tunnel_is_on_by_default_and_off_with_tls_or_setting():
    assert tunnel_enabled({"host": "0.0.0.0", "port": 8000}, {}) is True
    assert (
        tunnel_enabled(
            {"host": "0.0.0.0", "port": 8000}, {"MOBILE_TUNNEL": "off"}
        )
        is False
    )
    assert (
        tunnel_enabled(
            {"host": "0.0.0.0", "port": 8443, "ssl_certfile": "cert.pem"},
            {},
        )
        is False
    )


def test_discovery_record_carries_the_tunnel_url():
    properties = mobile_discovery.discovery_properties(
        "attendance-host.local.",
        443,
        "https://quiet-river-demo-1234.trycloudflare.com/",
    )

    assert properties[b"api"] == b"1"
    assert properties[b"scheme"] == b"https"
    assert (
        properties[b"url"]
        == b"https://quiet-river-demo-1234.trycloudflare.com"
    )
    assert b"url" not in mobile_discovery.discovery_properties(
        "attendance-host.local.", 8443
    )


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://quiet-river-demo-1234.trycloudflare.com",
        "https://evil.example",
        "https://quiet-river-demo-1234.trycloudflare.com/other",
        "https://user:pass@quiet-river-demo-1234.trycloudflare.com",
    ],
)
def test_discovery_rejects_bad_tunnel_urls(bad_url):
    with pytest.raises(ValueError, match="trycloudflare.com"):
        mobile_discovery.normalize_quick_tunnel_url(bad_url)


def test_public_tunnel_reaches_only_the_mobile_api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "mobile-tunnel.db"))
    monkeypatch.setattr(face_engine, "EMBEDDINGS_PATH", tmp_path / "embeddings.npy")
    monkeypatch.setattr(face_engine, "EMBEDDING_IDS_PATH", tmp_path / "ids.json")
    monkeypatch.setenv("MOBILE_API_ALLOW_HTTP", "1")
    db.init_db()
    db.set_setting("automatic_backups_enabled", "false")

    from backend import main

    with TestClient(main.app) as client:
        tunnel_headers = {"host": "quiet-river-demo-1234.trycloudflare.com"}
        health = client.get("/api/v1/mobile/health", headers=tunnel_headers)
        assert health.status_code == 200
        assert health.json()["server_name"] == "Face Attendance Host"

        for path in ("/", "/download", "/admin/login", "/kiosk"):
            assert client.get(path, headers=tunnel_headers).status_code == 404
        assert (
            client.get(
                "/api/v1/mobile/../admin/login", headers=tunnel_headers
            ).status_code
            == 404
        )
        # The same pages stay available on the school network.
        assert client.get("/download").status_code == 200


def test_cloudflared_missing_fails_with_a_clear_message(tmp_path):
    tunnel = CloudflareQuickTunnel(
        "http://127.0.0.1:8000", binary=str(tmp_path / "missing-cloudflared")
    )
    with pytest.raises(RuntimeError, match="cloudflared"):
        import asyncio

        asyncio.run(tunnel.start())
