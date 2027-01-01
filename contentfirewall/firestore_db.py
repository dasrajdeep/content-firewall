import hashlib
import os
from datetime import datetime, timezone
from typing import Any

from . import feed
from .cloud_config import get_cloud_config

DEFAULT_PREFERENCES = {
    "personalizationEnabled": False,
    "personalizationPrompt": "",
    "selectedFeeds": None,
    "customFeeds": [],
    "batchSize": 5,
    "loadOnStart": False,
    "showDiagnostics": True,
    "debugMode": False,
    "alertsEnabled": False,
    "alertPrompt": "",
    "region": None,
}

_db_client = None


def _hash_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


def _normalize_region(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().upper()
    if len(cleaned) == 2 and cleaned.isascii() and cleaned.isalpha():
        return cleaned
    return None


def _is_already_exists_error(exc: Exception) -> bool:
    return type(exc).__name__ == "AlreadyExists"


def _field_filter(field_path: str, op_string: str, value: Any):
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter
        return FieldFilter(field_path, op_string, value)
    except Exception:
        return None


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

    selected_feeds = preferences.get("selectedFeeds")
    if isinstance(selected_feeds, list):
        selected_feeds = [str(item).strip() for item in selected_feeds if str(item).strip()]
    else:
        selected_feeds = None

    custom_feeds = feed.normalize_custom_feeds(preferences.get("customFeeds", []))

    cleaned_prefs = {
        "personalizationEnabled": bool(preferences.get("personalizationEnabled", False)),
        "personalizationPrompt": str(preferences.get("personalizationPrompt", "")).strip()[:500],
        "selectedFeeds": selected_feeds,
        "customFeeds": custom_feeds,
        "batchSize": max(1, min(50, int(preferences.get("batchSize", 5)))),
        "loadOnStart": bool(preferences.get("loadOnStart", False)),
        "showDiagnostics": bool(preferences.get("showDiagnostics", True)),
        "debugMode": bool(preferences.get("debugMode", False)),
        "alertsEnabled": bool(preferences.get("alertsEnabled", False)),
        "alertPrompt": str(preferences.get("alertPrompt", "")).strip()[:500],
        "region": _normalize_region(preferences.get("region")),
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


def register_device_token(
    user_id: str,
    token: str,
    platform: str = "android",
    client: Any = None,
) -> dict:
    cleaned_token = token.strip()
    if not cleaned_token:
        raise ValueError("FCM token cannot be empty")
    now_iso = datetime.now(timezone.utc).isoformat()
    token_id = _hash_key(cleaned_token)
    record = {
        "token": cleaned_token,
        "platform": (platform or "android").strip().lower()[:32],
        "updatedAt": now_iso,
    }
    db = client or get_firestore_client()
    if db is not None:
        (
            db.collection("users")
            .document(user_id)
            .collection("devices")
            .document(token_id)
            .set(record, merge=True)
        )
    return {"id": token_id, **record}


def unregister_device_token(
    user_id: str,
    token: str,
    client: Any = None,
) -> bool:
    cleaned_token = token.strip()
    if not cleaned_token:
        return False
    db = client or get_firestore_client()
    if db is None:
        return False
    token_id = _hash_key(cleaned_token)
    (
        db.collection("users")
        .document(user_id)
        .collection("devices")
        .document(token_id)
        .delete()
    )
    return True


def list_device_tokens(user_id: str, client: Any = None) -> list[str]:
    db = client or get_firestore_client()
    if db is None:
        return []
    docs = db.collection("users").document(user_id).collection("devices").stream()
    tokens: list[str] = []
    seen: set[str] = set()
    for doc in docs:
        data = doc.to_dict() or {}
        tok = str(data.get("token") or "").strip()
        if tok and tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return tokens


def list_alert_enabled_user_ids(client: Any = None) -> list[str]:
    db = client or get_firestore_client()
    if db is None:
        return []
    users_col = db.collection("users")
    ff = _field_filter("preferences.alertsEnabled", "==", True)
    if ff is not None:
        query = users_col.where(filter=ff)
    else:
        query = users_col.where("preferences.alertsEnabled", "==", True)
    return [doc.id for doc in query.stream()]


def has_evaluated_article(user_id: str, eval_id: str, client: Any = None) -> bool:
    db = client or get_firestore_client()
    if db is None:
        return False
    doc = (
        db.collection("users")
        .document(user_id)
        .collection("evaluated_articles")
        .document(eval_id)
        .get()
    )
    return bool(doc.exists)


def mark_article_evaluated(
    user_id: str,
    eval_id: str,
    link: str,
    prompt_hash: str,
    matched: bool,
    client: Any = None,
    match_probability: float | None = None,
    urgency: str | None = None,
) -> None:
    db = client or get_firestore_client()
    if db is None:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    payload: dict[str, Any] = {
        "link": link,
        "promptHash": prompt_hash,
        "matched": bool(matched),
        "evaluatedAt": now_iso,
    }
    if match_probability is not None:
        payload["matchProbability"] = float(match_probability)
    if urgency is not None:
        payload["urgency"] = str(urgency)
    (
        db.collection("users")
        .document(user_id)
        .collection("evaluated_articles")
        .document(eval_id)
        .set(payload, merge=True)
    )


def create_alert(user_id: str, alert_data: dict, client: Any = None) -> tuple[dict, bool]:
    """Create a user alert idempotently. Returns (record, created)."""
    alert_id = str(alert_data["id"])
    now_iso = alert_data.get("createdAt") or datetime.now(timezone.utc).isoformat()
    record = {
        "id": alert_id,
        "title": str(alert_data.get("title") or ""),
        "link": str(alert_data.get("link") or ""),
        "source": str(alert_data.get("source") or ""),
        "published": str(alert_data.get("published") or ""),
        "summary": alert_data.get("summary"),
        "sentiment": alert_data.get("sentiment"),
        "score": alert_data.get("score"),
        "rationale": alert_data.get("rationale"),
        "image": alert_data.get("image"),
        "prompt": str(alert_data.get("prompt") or ""),
        "promptHash": str(alert_data.get("promptHash") or ""),
        "matchProbability": alert_data.get("matchProbability"),
        "urgency": alert_data.get("urgency"),
        "urgencyScore": alert_data.get("urgencyScore"),
        "deliveryTier": str(alert_data.get("deliveryTier") or "push"),
        "decisionModel": alert_data.get("decisionModel"),
        "createdAt": now_iso,
        "read": bool(alert_data.get("read", False)),
        "pushStatus": str(alert_data.get("pushStatus") or "pending"),
        "pushSentAt": alert_data.get("pushSentAt"),
    }
    db = client or get_firestore_client()
    if db is None:
        return record, True

    doc_ref = db.collection("users").document(user_id).collection("alerts").document(alert_id)
    try:
        doc_ref.create(record)
        return record, True
    except Exception as exc:
        if _is_already_exists_error(exc):
            existing = doc_ref.get()
            return (existing.to_dict() or record), False
        raise


def update_alert_push_status(
    user_id: str,
    alert_id: str,
    status: str,
    sent_at: str | None = None,
    client: Any = None,
) -> None:
    db = client or get_firestore_client()
    if db is None:
        return
    payload: dict[str, Any] = {"pushStatus": status}
    if sent_at is not None:
        payload["pushSentAt"] = sent_at
    (
        db.collection("users")
        .document(user_id)
        .collection("alerts")
        .document(alert_id)
        .set(payload, merge=True)
    )


def update_user_alert_state(user_id: str, state: dict, client: Any = None) -> None:
    db = client or get_firestore_client()
    if db is None:
        return
    db.collection("users").document(user_id).set({"alertState": state}, merge=True)


def list_user_alerts(
    user_id: str,
    limit: int = 50,
    unread_only: bool = False,
    client: Any = None,
) -> list[dict]:
    db = client or get_firestore_client()
    if db is None:
        return []

    clamped_limit = max(1, min(100, int(limit)))
    fetch_limit = min(200, clamped_limit * 3) if unread_only else clamped_limit
    alerts_col = db.collection("users").document(user_id).collection("alerts")
    try:
        from google.cloud import firestore as gc_firestore
        direction = gc_firestore.Query.DESCENDING
    except Exception:
        direction = "DESCENDING"

    docs = alerts_col.order_by("createdAt", direction=direction).limit(fetch_limit).stream()
    items: list[dict] = []
    for doc in docs:
        data = doc.to_dict() or {}
        if "id" not in data:
            data["id"] = doc.id
        if unread_only and data.get("read"):
            continue
        items.append(data)
        if len(items) >= clamped_limit:
            break
    return items


def mark_alert_read(user_id: str, alert_id: str, client: Any = None) -> bool:
    db = client or get_firestore_client()
    if db is None:
        return False
    doc_ref = db.collection("users").document(user_id).collection("alerts").document(alert_id)
    doc = doc_ref.get()
    if not doc.exists:
        return False
    doc_ref.set({"read": True}, merge=True)
    return True


def mark_all_alerts_read(user_id: str, client: Any = None) -> int:
    db = client or get_firestore_client()
    if db is None:
        return 0
    alerts_col = db.collection("users").document(user_id).collection("alerts")
    ff = _field_filter("read", "==", False)
    if ff is not None:
        query = alerts_col.where(filter=ff)
    else:
        query = alerts_col.where("read", "==", False)
    updated = 0
    for doc in query.stream():
        doc.reference.set({"read": True}, merge=True)
        updated += 1
    return updated
