import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from contentfirewall import auth, cloud_config, firestore_db


def test_load_cloud_config_parses_values_and_strips_quotes(tmp_path: Path):
    cfg = tmp_path / "cloud.config"
    cfg.write_text(
        "\n".join(
            [
                "# Comment line",
                "",
                "GCP_PROJECT=",
                "GCP_REGION=us-central1",
                'ALLOWED_USERS="alice@example.com,bob@example.com"',
                "GOOGLE_CLIENT_ID='client-123.apps.googleusercontent.com'",
                "FIRESTORE_DATABASE = custom-db",
            ]
        ),
        encoding="utf-8",
    )

    parsed = cloud_config.load_cloud_config(cfg)
    assert parsed["GCP_PROJECT"] == ""
    assert parsed["GCP_REGION"] == "us-central1"
    assert parsed["ALLOWED_USERS"] == "alice@example.com,bob@example.com"
    assert parsed["GOOGLE_CLIENT_ID"] == "client-123.apps.googleusercontent.com"
    assert parsed["FIRESTORE_DATABASE"] == "custom-db"


def test_get_cloud_config_env_overrides_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tmp_path / "cloud.config"
    cfg.write_text("FIRESTORE_DATABASE=file-db\nGCP_PROJECT=\n", encoding="utf-8")

    monkeypatch.setenv("CLOUD_CONFIG_PATH", str(cfg))
    monkeypatch.delenv("FIRESTORE_DATABASE", raising=False)
    monkeypatch.delenv("GCP_PROJECT", raising=False)

    assert cloud_config.get_cloud_config("FIRESTORE_DATABASE", "(default)") == "file-db"
    assert cloud_config.get_cloud_config("GCP_PROJECT", "fallback") == "fallback"

    monkeypatch.setenv("FIRESTORE_DATABASE", "env-db")
    assert cloud_config.get_cloud_config("FIRESTORE_DATABASE", "(default)") == "env-db"


def test_auth_reads_allowed_users_and_client_id_from_cloud_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = tmp_path / "cloud.config"
    cfg.write_text(
        "GOOGLE_CLIENT_ID=cfg-client-id\nALLOWED_USERS=allowed@example.com\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CLOUD_CONFIG_PATH", str(cfg))
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("ALLOWED_USERS", raising=False)

    mock_verify = MagicMock(
        return_value={"sub": "u1", "email": "allowed@example.com", "name": "Allowed User"}
    )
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

    user = auth.verify_google_id_token("Bearer fake-jwt")
    assert user is not None
    assert user.email == "allowed@example.com"
    assert mock_verify.call_args.kwargs["audience"] == ["cfg-client-id"]

    mock_verify.return_value = {"sub": "u2", "email": "blocked@example.com", "name": "Blocked"}
    with pytest.raises(HTTPException) as exc_info:
        auth.verify_google_id_token("Bearer fake-jwt")
    assert exc_info.value.status_code == 403


def test_firestore_client_reads_config_without_hardcoded_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = tmp_path / "cloud.config"
    cfg.write_text("GCP_PROJECT=demo-proj\nFIRESTORE_DATABASE=custom-news\n", encoding="utf-8")
    monkeypatch.setenv("CLOUD_CONFIG_PATH", str(cfg))
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("FIRESTORE_DATABASE", raising=False)
    monkeypatch.setattr(firestore_db, "_db_client", None)

    mock_client_cls = MagicMock()
    fake_firestore = types.ModuleType("google.cloud.firestore")
    fake_firestore.Client = mock_client_cls
    fake_cloud = types.ModuleType("google.cloud")
    fake_cloud.firestore = fake_firestore
    fake_google = types.ModuleType("google")
    fake_google.cloud = fake_cloud

    for name, mod in {
        "google": fake_google,
        "google.cloud": fake_cloud,
        "google.cloud.firestore": fake_firestore,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    firestore_db.get_firestore_client()

    mock_client_cls.assert_called_once_with(project="demo-proj", database="custom-news")
    monkeypatch.setattr(firestore_db, "_db_client", None)
