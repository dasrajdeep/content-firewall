"""Dedicated Cloud Run worker FastAPI app for alert evaluation and FCM push delivery."""

from __future__ import annotations

import os
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request

from . import alerts, channels, event_bus, fcm, relay, sentiment
from .auth import require_oidc_invoker
from .cache import ArticleCache, SessionArticleCache
from .cloud_config import get_cloud_config
from .pipeline import select_provider


def _oidc_auth_enabled(explicit: bool | None) -> bool:
    if explicit is not None:
        return explicit
    raw = (get_cloud_config("REQUIRE_OIDC_AUTH") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def create_alerts_app(
    model: str | None = None,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    cache: ArticleCache | SessionArticleCache | None = None,
    provider: str | None = None,
    db_client: Any = None,
    fcm_sender: Callable[[str, dict], fcm.DeliveryResult] | None = None,
    require_auth: bool | None = None,
    bus: event_bus.EventBus | None = None,
    http_post: Callable[..., Any] | None = None,
) -> FastAPI:
    selected_provider = provider or os.environ.get("PROVIDER", "openai")
    selected_provider, resolved_model = select_provider(selected_provider, model, ollama_url)
    article_cache = cache if cache is not None else SessionArticleCache()
    dependencies = [Depends(require_oidc_invoker)] if _oidc_auth_enabled(require_auth) else []
    app = FastAPI(
        title="contentfirewall-alerts",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=dependencies,
    )

    @app.get("/")
    def health():
        return {"status": "ok", "service": "contentfirewall-alerts"}

    @app.post("/tasks/relay-feeds")
    async def relay_feeds_task(request: Request):
        max_per_feed = None
        try:
            raw = await request.body()
            if raw:
                body = await request.json()
                if isinstance(body, dict) and body.get("maxPerFeed"):
                    max_per_feed = int(body["maxPerFeed"])
        except Exception:
            pass

        return relay.relay_all_feeds(
            db_client=db_client,
            bus=bus,
            cache=article_cache,
            max_per_feed=max_per_feed,
        )

    @app.post("/pubsub/articles")
    async def pubsub_articles_push(request: Request):
        try:
            envelope = await request.json()
            payload, _ = event_bus.decode_pubsub_push_envelope(envelope)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid Pub/Sub push message: {exc}")

        return relay.process_ingested_article_event(
            payload,
            provider=selected_provider,
            model=resolved_model,
            ollama_url=ollama_url,
            db_client=db_client,
            bus=bus,
            fcm_sender=fcm_sender,
            http_post=http_post,
        )

    @app.post("/pubsub/channels/fcm")
    async def pubsub_channel_fcm_push(request: Request):
        try:
            envelope = await request.json()
            payload, _ = event_bus.decode_pubsub_push_envelope(envelope)
            return channels.deliver_fcm_channel(
                payload,
                db_client=db_client,
                fcm_sender=fcm_sender,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/pubsub/channels/webhook")
    async def pubsub_channel_webhook_push(request: Request):
        try:
            envelope = await request.json()
            payload, _ = event_bus.decode_pubsub_push_envelope(envelope)
            return channels.deliver_webhook_channel(
                payload,
                db_client=db_client,
                http_post=http_post,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except channels.WebhookDeliveryError as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.post("/tasks/evaluate-user")
    async def evaluate_user_task(request: Request):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected JSON object")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid request payload: {exc}")

        user_id = str(body.get("userId") or "").strip()
        if not user_id:
            raise HTTPException(status_code=400, detail="Missing required field: userId")

        force = bool(body.get("force", False))
        return alerts.evaluate_user_alerts(
            user_id=user_id,
            provider=selected_provider,
            model=resolved_model,
            ollama_url=ollama_url,
            cache=article_cache,
            db_client=db_client,
            fcm_sender=fcm_sender,
            force=force,
            bus=bus,
        )

    @app.post("/tasks/evaluate-all")
    async def evaluate_all_task(request: Request):
        force = False
        try:
            raw = await request.body()
            if raw:
                body = await request.json()
                if isinstance(body, dict):
                    force = bool(body.get("force", False))
        except Exception:
            pass

        return alerts.evaluate_all_users(
            provider=selected_provider,
            model=resolved_model,
            ollama_url=ollama_url,
            cache=article_cache,
            db_client=db_client,
            fcm_sender=fcm_sender,
            force=force,
        )

    return app


app = create_alerts_app()
