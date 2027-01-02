"""Pluggable event bus abstraction (GCP Cloud Pub/Sub default, optional Apache Kafka adapter)."""

from __future__ import annotations

import base64
import json
import logging
import os
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

from .cloud_config import get_cloud_config

logger = logging.getLogger(__name__)

DEFAULT_TOPIC_ARTICLES = "contentfirewall-articles"
DEFAULT_TOPIC_ALERTS_MATCHED = "contentfirewall-alerts-matched"


def articles_topic_name() -> str:
    return (get_cloud_config("PUBSUB_TOPIC_ARTICLES") or DEFAULT_TOPIC_ARTICLES).strip()


def alerts_matched_topic_name() -> str:
    return (get_cloud_config("PUBSUB_TOPIC_ALERTS_MATCHED") or DEFAULT_TOPIC_ALERTS_MATCHED).strip()


class EventBus(ABC):
    @abstractmethod
    def publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        key: str | None = None,
        attributes: dict[str, str] | None = None,
    ) -> str:
        """Publish a JSON event payload to a logical topic and return its message ID."""


class InMemoryEventBus(EventBus):
    """In-memory event bus for deterministic unit tests and local debugging."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        key: str | None = None,
        attributes: dict[str, str] | None = None,
    ) -> str:
        msg_id = f"mem-{len(self.events) + 1}"
        self.events.append(
            {
                "id": msg_id,
                "topic": topic,
                "key": key,
                "attributes": dict(attributes or {}),
                "payload": dict(payload),
            }
        )
        return msg_id


class PubSubEventBus(EventBus):
    """Google Cloud Pub/Sub publisher (works with scale-to-zero Cloud Run push subscriptions)."""

    def __init__(self, project_id: str | None = None, publisher: Any = None) -> None:
        self.project_id = (
            project_id
            or get_cloud_config("GCP_PROJECT")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or ""
        ).strip()
        if not self.project_id and publisher is None:
            raise RuntimeError("GCP_PROJECT must be set to use PubSubEventBus")
        self._publisher = publisher

    def _get_publisher(self) -> Any:
        if self._publisher is None:
            from google.cloud import pubsub_v1

            self._publisher = pubsub_v1.PublisherClient()
        return self._publisher

    def publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        key: str | None = None,
        attributes: dict[str, str] | None = None,
    ) -> str:
        publisher = self._get_publisher()
        topic_path = publisher.topic_path(self.project_id, topic)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        attrs = {str(k): str(v) for k, v in (attributes or {}).items()}
        if key:
            attrs.setdefault("eventKey", key)
        attrs.setdefault("publishedAt", datetime.now(timezone.utc).isoformat())
        future = publisher.publish(topic_path, data=data, **attrs)
        return str(future.result(timeout=30))


class KafkaEventBus(EventBus):
    """Optional Apache Kafka producer adapter (requires `pip install contentfirewall[kafka]`)."""

    def __init__(self, bootstrap_servers: str | None = None, producer: Any = None) -> None:
        self.bootstrap_servers = (
            bootstrap_servers or get_cloud_config("KAFKA_BOOTSTRAP_SERVERS") or ""
        ).strip()
        if not self.bootstrap_servers and producer is None:
            raise RuntimeError("KAFKA_BOOTSTRAP_SERVERS must be set to use KafkaEventBus")
        self._producer = producer

    def _get_producer(self) -> Any:
        if self._producer is None:
            from confluent_kafka import Producer

            conf: dict[str, Any] = {"bootstrap.servers": self.bootstrap_servers}
            security_protocol = get_cloud_config("KAFKA_SECURITY_PROTOCOL")
            if security_protocol:
                conf["security.protocol"] = security_protocol
            sasl_mech = get_cloud_config("KAFKA_SASL_MECHANISM")
            if sasl_mech:
                conf["sasl.mechanisms"] = sasl_mech
            sasl_user = get_cloud_config("KAFKA_SASL_USERNAME")
            sasl_pass = get_cloud_config("KAFKA_SASL_PASSWORD")
            if sasl_user and sasl_pass:
                conf["sasl.username"] = sasl_user
                conf["sasl.password"] = sasl_pass
            self._producer = Producer(conf)
        return self._producer

    def publish(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        key: str | None = None,
        attributes: dict[str, str] | None = None,
    ) -> str:
        producer = self._get_producer()
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = [(str(k), str(v).encode("utf-8")) for k, v in (attributes or {}).items()]
        producer.produce(
            topic=topic,
            key=key.encode("utf-8") if key else None,
            value=data,
            headers=headers or None,
        )
        producer.flush(timeout=15)
        return f"kafka:{topic}:{key or 'nokey'}"


_default_bus: EventBus | None = None


def get_event_bus() -> EventBus | None:
    """Return the configured EventBus backend, or None if event bus publishing is disabled."""
    global _default_bus
    backend = (get_cloud_config("EVENT_BUS_BACKEND") or "").strip().lower()
    if not backend or backend == "none":
        return None
    if _default_bus is not None:
        return _default_bus
    if backend == "pubsub":
        try:
            import google.cloud.pubsub_v1  # noqa: F401
        except ImportError:
            return None
        _default_bus = PubSubEventBus()
        return _default_bus
    if backend == "kafka":
        try:
            import confluent_kafka  # noqa: F401
        except ImportError:
            return None
        _default_bus = KafkaEventBus()
        return _default_bus
    raise ValueError(f"Unsupported EVENT_BUS_BACKEND: {backend}")


def decode_pubsub_push_envelope(body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate and base64-decode a Google Cloud Pub/Sub HTTP push message envelope."""
    if not isinstance(body, dict) or not isinstance(body.get("message"), dict):
        raise ValueError("Invalid Pub/Sub push envelope: missing 'message' object")

    message = body["message"]
    raw_b64 = message.get("data")
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        raise ValueError("Invalid Pub/Sub push envelope: missing base64 'message.data'")

    try:
        decoded_bytes = base64.b64decode(raw_b64)
        payload = json.loads(decoded_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Invalid Pub/Sub message data: {exc}") from exc

    if not isinstance(payload, dict):
        raise ValueError("Pub/Sub message payload must decode to a JSON object")

    raw_attrs = message.get("attributes")
    attrs = {str(k): str(v) for k, v in raw_attrs.items()} if isinstance(raw_attrs, dict) else {}
    if message.get("messageId"):
        attrs.setdefault("messageId", str(message["messageId"]))
    return payload, attrs
