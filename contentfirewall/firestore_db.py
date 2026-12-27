import os
from datetime import datetime, timezone
from typing import Any

from .cloud_config import get_cloud_config

DEFAULT_PREFERENCES = {
    "personalizationEnabled": False,
    "personalizationPrompt": "",
    "selectedFeeds": None,
    "batchSize": 5,
    "loadOnStart": False,
    "showDiagnostics": True,
    "debugMode": False,
}

_db_client = None


def get_firestore_client():
    global _db_client
    if _db_client is not None:
        return _db_client

    try:
        from google.cloud import firestore
        database_id = get_cloud_config("FIRESTORE_DATABASE") or "(default)"
        project_id = get_cloud_config("GCP_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT") or None
        _db_client = firestore.Client(project=project_id, database=database_id)
        return _db_client
    except Exception:
        return None


def get_user_preferences(user_id: str, client: Any = None) -> dict:
    db = client or get_firestore_client()
    if db is None:
        return dict(DEFAULT_PREFERENCES)

    doc_ref = db.collection("users").document(user_id)
    doc = doc_ref.get()
    if not doc.exists:
        return dict(DEFAULT_PREFERENCES)

    data = doc.to_dict() or {}
    prefs = data.get("preferences") or {}
    merged = dict(DEFAULT_PREFERENCES)
    merged.update(prefs)
    return merged


def save_user_preferences(
    user_id: str,
    preferences: dict,
    email: str | None = None,
    display_name: str | None = None,
    client: Any = None,
) -> dict:
    db = client or get_firestore_client()
    now_iso = datetime.now(timezone.utc).isoformat()

    cleaned_prefs = {
        "personalizationEnabled": bool(preferences.get("personalizationEnabled", False)),
        "personalizationPrompt": str(preferences.get("personalizationPrompt", "")).strip()[:500],
        "selectedFeeds": preferences.get("selectedFeeds"),
        "batchSize": max(1, min(50, int(preferences.get("batchSize", 5)))),
        "loadOnStart": bool(preferences.get("loadOnStart", False)),
        "showDiagnostics": bool(preferences.get("showDiagnostics", True)),
        "debugMode": bool(preferences.get("debugMode", False)),
    }

    if db is not None:
        doc_ref = db.collection("users").document(user_id)
        payload = {
            "preferences": cleaned_prefs,
            "updatedAt": now_iso,
        }
        if email:
            payload["email"] = email
        if display_name:
            payload["displayName"] = display_name

        doc_ref.set(payload, merge=True)

    return cleaned_prefs
