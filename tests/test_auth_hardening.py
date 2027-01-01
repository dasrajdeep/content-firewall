import sys
import types
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from contentfirewall import alerts_service, auth, web


def _install_fake_google_id_token(monkeypatch: pytest.MonkeyPatch, return_value: dict):
    mock_verify = MagicMock(return_value=return_value)
    fake_id_token = types.ModuleType("google.oauth2.id_token")
    fake_id_token.verify_oauth2_token = mock_verify
    fake_oauth2 = types.ModuleType("google.oauth2")
    fake_oauth2.id_token = fake_id_token
    fake_requests = types.ModuleType("google.auth.transport.requests")
    fake_requests.Request = MagicMock()
    fake_transport = types.ModuleType("google.auth.transport")
    fake_transport.requests = fake_requests
    fake_auth = types.ModuleType("google.auth")
    fake_auth.transport = fake_transport
    fake_google = types.ModuleType("google")
    fake_google.oauth2 = fake_oauth2
    fake_google.auth = fake_auth

    for name, mod in {
        "google": fake_google,
        "google.oauth2": fake_oauth2,
        "google.oauth2.id_token": fake_id_token,
        "google.auth": fake_auth,
        "google.auth.transport": fake_transport,
        "google.auth.transport.requests": fake_requests,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return mock_verify


def test_main_api_locks_down_all_routes_and_disables_docs():
    app = web.create_app(provider="openai")
    client = TestClient(app)

    for path in ("/", "/api/feeds", "/api/preferences", "/api/alerts", "/api/articles"):
        assert client.get(path).status_code == 401
    assert client.put("/api/preferences", json={}).status_code == 401
    assert client.post("/api/devices/fcm-token", json={"token": "t"}).status_code == 401
    assert client.post("/api/alerts/read-all").status_code == 401

    for docs_path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(docs_path).status_code == 404


def test_auth_fails_closed_when_client_id_or_allowed_users_missing(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    empty_cfg = tmp_path / "cloud.config"
    empty_cfg.write_text("", encoding="utf-8")
    monkeypatch.setenv("CLOUD_CONFIG_PATH", str(empty_cfg))
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALLOWED_USERS", raising=False)

    with pytest.raises(HTTPException) as exc1:
        auth.verify_google_id_token("Bearer tok")
    assert exc1.value.status_code == 503

    monkeypatch.setenv("GOOGLE_CLIENT_ID", "client-123")
    with pytest.raises(HTTPException) as exc2:
        auth.verify_google_id_token("Bearer tok")
    assert exc2.value.status_code == 503


def test_auth_rejects_unverified_email(tmp_path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "cloud.config"
    cfg.write_text("GOOGLE_CLIENT_ID=cid\nALLOWED_USERS=user@example.com\n", encoding="utf-8")
    monkeypatch.setenv("CLOUD_CONFIG_PATH", str(cfg))
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALLOWED_USERS", raising=False)

    _install_fake_google_id_token(
        monkeypatch,
        {"sub": "1", "email": "user@example.com", "email_verified": False},
    )
    with pytest.raises(HTTPException) as exc:
        auth.verify_google_id_token("Bearer tok")
    assert exc.value.status_code == 401


def test_alerts_worker_enforces_oidc_invoker_when_enabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ALLOWED_INVOKER_EMAILS", "sa@proj.iam.gserviceaccount.com")
    monkeypatch.delenv("ALERTS_OIDC_AUDIENCES", raising=False)

    app = alerts_service.create_alerts_app(provider="openai", require_auth=True)
    client = TestClient(app)

    # Docs disabled
    for docs_path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(docs_path).status_code == 404

    # Missing token -> 401
    assert client.get("/").status_code == 401
    assert client.post("/tasks/evaluate-all", json={}).status_code == 401

    # Unauthorized invoker email -> 403
    _install_fake_google_id_token(
        monkeypatch,
        {
            "iss": "https://accounts.google.com",
            "sub": "999",
            "email": "attacker@gmail.com",
            "email_verified": True,
        },
    )
    assert client.get("/", headers={"Authorization": "Bearer fake"}).status_code == 403

    # Authorized service account -> 200
    _install_fake_google_id_token(
        monkeypatch,
        {
            "iss": "https://accounts.google.com",
            "sub": "123",
            "email": "sa@proj.iam.gserviceaccount.com",
            "email_verified": True,
        },
    )
    res = client.get("/", headers={"Authorization": "Bearer valid-oidc"})
    assert res.status_code == 200
    assert res.json()["service"] == "contentfirewall-alerts"
