"""Decoupled alert publish channels (Android FCM push and user-configured Webhooks)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable

import requests

from . import fcm, feed, firestore_db

logger = logging.getLogger(__name__)


class WebhookDeliveryError(RuntimeError):
    """Raised on transient webhook delivery failures so Pub/Sub retries with backoff."""


def deliver_fcm_channel(
    alert_event: dict[str, Any],
    *,
    db_client: Any = None,
    fcm_sender: Callable[[str, dict], fcm.DeliveryResult] | None = None,
) -> dict[str, Any]:
    """Deliver a matched alert to all registered Android FCM device tokens for the user."""
    user_id = str(alert_event.get("userId") or "").strip()
    alert = alert_event.get("alert")
    if not user_id or not isinstance(alert, dict) or not alert.get("id"):
        raise ValueError("Invalid alert event: missing userId or alert.id")

    alert_id = str(alert["id"])
    delivery_tier = str(alert_event.get("deliveryTier") or alert.get("deliveryTier") or "push")
    if delivery_tier == "inbox_only":
        firestore_db.update_alert_push_status(user_id, alert_id, "inbox_only", client=db_client)
        firestore_db.update_alert_channel_status(user_id, alert_id, "fcm", "inbox_only", client=db_client)
        return {"channel": "fcm", "userId": user_id, "alertId": alert_id, "status": "inbox_only", "sent": 0}

    allowed_channels = alert_event.get("channels")
    if allowed_channels is None:
        allowed_channels = alert.get("channels")
    if isinstance(allowed_channels, list) and allowed_channels and "fcm" not in allowed_channels:
        firestore_db.update_alert_channel_status(user_id, alert_id, "fcm", "skipped_by_rule", client=db_client)
        return {"channel": "fcm", "userId": user_id, "alertId": alert_id, "status": "skipped_by_rule", "sent": 0}

    tokens = firestore_db.list_device_tokens(user_id, client=db_client)
    if not tokens:
        firestore_db.update_alert_push_status(user_id, alert_id, "no_tokens", client=db_client)
        firestore_db.update_alert_channel_status(user_id, alert_id, "fcm", "no_tokens", client=db_client)
        return {"channel": "fcm", "userId": user_id, "alertId": alert_id, "status": "no_tokens", "sent": 0}

    send_fn = fcm_sender or fcm.send_alert_notification
    sent_count = 0
    stale_tokens: list[str] = []
    last_error: str | None = None

    for token in tokens:
        delivery = send_fn(token, alert)
        if delivery.ok:
            sent_count += 1
        elif delivery.unregistered:
            stale_tokens.append(token)
        else:
            last_error = delivery.error
            logger.warning("FCM channel push failed for user=%s alert=%s: %s", user_id, alert_id, delivery.error)

    for stale in stale_tokens:
        firestore_db.unregister_device_token(user_id, stale, client=db_client)

    now_iso = datetime.now(timezone.utc).isoformat()
    if sent_count > 0:
        firestore_db.update_alert_push_status(user_id, alert_id, "sent", sent_at=now_iso, client=db_client)
        firestore_db.update_alert_channel_status(user_id, alert_id, "fcm", "sent", sent_at=now_iso, client=db_client)
        return {"channel": "fcm", "userId": user_id, "alertId": alert_id, "status": "sent", "sent": sent_count}

    firestore_db.update_alert_push_status(user_id, alert_id, "failed", client=db_client)
    firestore_db.update_alert_channel_status(
        user_id,
        alert_id,
        "fcm",
        "failed",
        error=last_error,
        client=db_client,
    )
    return {"channel": "fcm", "userId": user_id, "alertId": alert_id, "status": "failed", "sent": 0}


def build_webhook_payload(alert: dict[str, Any]) -> dict[str, Any]:
    """Build a payload compatible with Slack (`text`), Discord (`content`), and custom webhooks (`alert`)."""
    title = str(alert.get("title") or "News Alert")
    summary = str(alert.get("summary") or "").strip()
    link = str(alert.get("link") or "").strip()
    source = str(alert.get("source") or "").strip()
    urgency = str(alert.get("urgency") or "medium").upper()
    prob = alert.get("matchProbability")
    prob_str = f" ({round(float(prob) * 100)}%)" if isinstance(prob, (int, float)) else ""

    header = f"[{urgency}{prob_str}] {title}"
    parts = [header]
    if source:
        parts.append(f"Source: {source}")
    if summary:
        parts.append(summary)
    if link:
        parts.append(link)
    text_body = "\n".join(parts)

    return {
        "text": text_body,
        "content": text_body[:2000],
        "alert": {
            "id": alert.get("id"),
            "title": title,
            "summary": summary,
            "link": link,
            "source": source,
            "published": alert.get("published"),
            "sentiment": alert.get("sentiment"),
            "score": alert.get("score"),
            "urgency": alert.get("urgency"),
            "matchProbability": alert.get("matchProbability"),
            "prompt": alert.get("prompt"),
            "createdAt": alert.get("createdAt"),
        },
    }


def deliver_webhook_channel(
    alert_event: dict[str, Any],
    *,
    db_client: Any = None,
    http_post: Callable[..., Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Deliver a matched alert to the user's optional webhook URL (Slack/Discord/ntfy/custom)."""
    user_id = str(alert_event.get("userId") or "").strip()
    alert = alert_event.get("alert")
    if not user_id or not isinstance(alert, dict) or not alert.get("id"):
        raise ValueError("Invalid alert event: missing userId or alert.id")

    alert_id = str(alert["id"])
    delivery_tier = str(alert_event.get("deliveryTier") or alert.get("deliveryTier") or "push")
    if delivery_tier == "inbox_only":
        firestore_db.update_alert_channel_status(user_id, alert_id, "webhook", "inbox_only", client=db_client)
        return {"channel": "webhook", "userId": user_id, "alertId": alert_id, "status": "inbox_only"}

    allowed_channels = alert_event.get("channels")
    if allowed_channels is None:
        allowed_channels = alert.get("channels")
    if isinstance(allowed_channels, list) and allowed_channels and "webhook" not in allowed_channels:
        firestore_db.update_alert_channel_status(user_id, alert_id, "webhook", "skipped_by_rule", client=db_client)
        return {"channel": "webhook", "userId": user_id, "alertId": alert_id, "status": "skipped_by_rule"}

    prefs = firestore_db.get_user_preferences(user_id, client=db_client)
    webhook_enabled = bool(prefs.get("webhookEnabled"))
    raw_url = str(prefs.get("webhookUrl") or "").strip()
    if not webhook_enabled or not raw_url:
        return {"channel": "webhook", "userId": user_id, "alertId": alert_id, "status": "skipped"}

    try:
        url = feed.validate_webhook_url(raw_url)
    except ValueError as exc:
        firestore_db.update_alert_channel_status(
            user_id,
            alert_id,
            "webhook",
            "invalid_url",
            error=str(exc),
            client=db_client,
        )
        return {"channel": "webhook", "userId": user_id, "alertId": alert_id, "status": "invalid_url"}

    payload = build_webhook_payload(alert)
    post_fn = http_post or requests.post

    try:
        resp = post_fn(
            url,
            json=payload,
            headers={"Content-Type": "application/json", "User-Agent": "contentfirewall-alerts/1.0"},
            timeout=timeout,
        )
    except Exception as exc:
        err = f"Webhook network error: {type(exc).__name__}"
        firestore_db.update_alert_channel_status(
            user_id,
            alert_id,
            "webhook",
            "retrying",
            error=err,
            client=db_client,
        )
        raise WebhookDeliveryError(err) from exc

    status_code = int(getattr(resp, "status_code", 0))
    if 200 <= status_code < 300:
        now_iso = datetime.now(timezone.utc).isoformat()
        firestore_db.update_alert_channel_status(
            user_id,
            alert_id,
            "webhook",
            "sent",
            sent_at=now_iso,
            client=db_client,
        )
        return {"channel": "webhook", "userId": user_id, "alertId": alert_id, "status": "sent"}

    if status_code >= 500 or status_code == 429:
        err = f"Webhook transient HTTP {status_code}"
        firestore_db.update_alert_channel_status(
            user_id,
            alert_id,
            "webhook",
            "retrying",
            error=err,
            client=db_client,
        )
        raise WebhookDeliveryError(err)

    # Permanent 4xx error — record failed and ack so Pub/Sub does not retry endlessly
    err = f"Webhook permanent HTTP {status_code}"
    firestore_db.update_alert_channel_status(
        user_id,
        alert_id,
        "webhook",
        "failed",
        error=err,
        client=db_client,
    )
    return {"channel": "webhook", "userId": user_id, "alertId": alert_id, "status": "failed"}
