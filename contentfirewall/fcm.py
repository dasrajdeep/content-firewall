"""Firebase Cloud Messaging (FCM) HTTP v1 client using Application Default Credentials."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import requests

from .cloud_config import get_cloud_config

FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
FCM_ENDPOINT_TEMPLATE = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"

_cached_credentials = None


@dataclass
class DeliveryResult:
    token: str
    ok: bool
    message_id: str | None = None
    unregistered: bool = False
    error: str | None = None


def _get_access_token(credentials: Any = None) -> str:
    global _cached_credentials
    from google.auth.transport.requests import Request as GoogleAuthRequest

    creds = credentials or _cached_credentials
    if creds is None:
        import google.auth

        creds, _ = google.auth.default(scopes=[FCM_SCOPE])
        _cached_credentials = creds

    if not creds.valid or not creds.token:
        creds.refresh(GoogleAuthRequest())
    return creds.token


def build_alert_message(token: str, alert: dict) -> dict:
    """Build a high-priority data-only FCM HTTP v1 payload for a news alert."""
    score = alert.get("score")
    score_str = f"{score:.2f}" if isinstance(score, (int, float)) else ""
    match_prob = alert.get("matchProbability")
    prob_str = f"{match_prob:.2f}" if isinstance(match_prob, (int, float)) else ""
    data = {
        "type": "news_alert",
        "alertId": str(alert.get("id") or ""),
        "title": str(alert.get("title") or "")[:200],
        "summary": str(alert.get("summary") or "")[:1000],
        "link": str(alert.get("link") or "")[:1000],
        "source": str(alert.get("source") or "")[:120],
        "sentiment": str(alert.get("sentiment") or ""),
        "score": score_str,
        "urgency": str(alert.get("urgency") or ""),
        "matchProbability": prob_str,
        "ruleName": str(alert.get("ruleName") or "")[:80],
        "rulePriority": str(alert.get("rulePriority") or ""),
        "published": str(alert.get("published") or "")[:120],
        "createdAt": str(alert.get("createdAt") or "")[:64],
    }
    return {
        "message": {
            "token": token,
            "android": {"priority": "HIGH"},
            "data": data,
        }
    }


def _extract_fcm_error(response: requests.Response) -> tuple[str, bool]:
    """Return (error_message, is_unregistered_token)."""
    try:
        body = response.json()
    except Exception:
        return f"HTTP {response.status_code}: {response.text[:300]}", False

    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return f"HTTP {response.status_code}: {str(body)[:300]}", False

    status = str(err.get("status") or "")
    message = str(err.get("message") or f"HTTP {response.status_code}")
    error_codes: set[str] = set()
    for detail in err.get("details") or []:
        if isinstance(detail, dict) and detail.get("errorCode"):
            error_codes.add(str(detail["errorCode"]))

    unregistered = (
        "UNREGISTERED" in error_codes
        or status == "NOT_FOUND"
        or (status == "INVALID_ARGUMENT" and "not a valid fcm registration token" in message.lower())
    )
    code_suffix = f" ({', '.join(sorted(error_codes))})" if error_codes else ""
    return f"{status or response.status_code}: {message}{code_suffix}", unregistered


def send_alert_notification(
    token: str,
    alert: dict,
    *,
    fcm_project_id: str | None = None,
    credentials: Any = None,
    timeout: float = 15.0,
) -> DeliveryResult:
    project_id = (
        fcm_project_id
        or get_cloud_config("FCM_PROJECT_ID")
        or get_cloud_config("GCP_PROJECT")
    )
    if not project_id:
        return DeliveryResult(
            token=token,
            ok=False,
            error="FCM_PROJECT_ID is not configured",
        )

    try:
        access_token = _get_access_token(credentials=credentials)
    except Exception as exc:
        return DeliveryResult(
            token=token,
            ok=False,
            error=f"Failed to acquire FCM credentials: {type(exc).__name__}: {exc}",
        )

    url = FCM_ENDPOINT_TEMPLATE.format(project_id=project_id)
    payload = build_alert_message(token, alert)
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=UTF-8",
    }

    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
    except Exception as exc:
        return DeliveryResult(
            token=token,
            ok=False,
            error=f"FCM network error: {type(exc).__name__}: {exc}",
        )

    if resp.status_code == 200:
        try:
            msg_id = resp.json().get("name")
        except Exception:
            msg_id = None
        return DeliveryResult(token=token, ok=True, message_id=msg_id)

    err_msg, unregistered = _extract_fcm_error(resp)
    return DeliveryResult(
        token=token,
        ok=False,
        unregistered=unregistered,
        error=err_msg,
    )
