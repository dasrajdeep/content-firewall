import os
import json
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from . import acl, alerts, feed, sentiment
from .auth import AuthenticatedUser, require_authenticated_user, verify_google_id_token
from .cache import ArticleCache, SessionArticleCache
from .firestore_db import (
    get_user_preferences,
    list_user_alerts,
    mark_alert_read,
    mark_all_alerts_read,
    register_device_token,
    save_user_preferences,
    unregister_device_token,
)
from .pipeline import analyze_feed, select_provider


def create_app(
    model: str | None = None,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    feed_url: str | None = None,
    cache: ArticleCache | SessionArticleCache | None = None,
    provider: str | None = None,
) -> FastAPI:
    selected_provider = provider or os.environ.get("PROVIDER", "openai")
    selected_provider, model = select_provider(selected_provider, model, ollama_url)
    cache = cache if cache is not None else SessionArticleCache()
    app = FastAPI(
        title="contentfirewall",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(require_authenticated_user)],
    )

    @app.get("/api/feeds")
    def available_feeds(user: AuthenticatedUser = Depends(require_authenticated_user)):
        catalog = [{"id": key, "name": name, "custom": False} for key, (name, _) in feed.FEEDS.items()]
        if feed_url:
            catalog.append({"id": "custom", "name": "Server-configured feed", "custom": False})
        user_prefs = get_user_preferences(user.user_id)
        for item in user_prefs.get("customFeeds") or []:
            if isinstance(item, dict) and item.get("id") and item.get("url"):
                catalog.append(
                    {
                        "id": item["id"],
                        "name": item.get("name") or item["url"],
                        "url": item["url"],
                        "custom": True,
                    }
                )
        return {"feeds": catalog, "default": ["custom" if feed_url else "google"]}

    @app.get("/api/preferences")
    def get_preferences(user: AuthenticatedUser = Depends(require_authenticated_user)):
        return get_user_preferences(user.user_id)

    @app.put("/api/preferences")
    async def update_preferences(
        request: Request,
        user: AuthenticatedUser = Depends(require_authenticated_user),
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected JSON object")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid preferences payload: {str(exc)}")

        prev_prefs = get_user_preferences(user.user_id)
        try:
            saved = save_user_preferences(
                user_id=user.user_id,
                preferences=body,
                email=user.email,
                display_name=user.display_name,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        triggered = False
        if alerts.should_trigger_alert_evaluation(prev_prefs, saved):
            triggered = alerts.enqueue_user_alert_evaluation(
                user.user_id,
                trigger="settings_updated",
            )

        return {**saved, "alertEvaluationTriggered": triggered}

    @app.post("/api/devices/fcm-token")
    async def register_fcm_token(
        request: Request,
        user: AuthenticatedUser = Depends(require_authenticated_user),
    ):
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("Expected JSON object")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid device token payload: {str(exc)}")

        token = str(body.get("token") or "").strip()
        if not token:
            raise HTTPException(status_code=400, detail="Missing required field: token")
        platform = str(body.get("platform") or "android").strip() or "android"

        record = register_device_token(user.user_id, token, platform=platform)
        return {"status": "registered", "id": record["id"]}

    @app.delete("/api/devices/fcm-token")
    async def delete_fcm_token(
        request: Request,
        token: str | None = Query(None),
        user: AuthenticatedUser = Depends(require_authenticated_user),
    ):
        resolved_token = (token or "").strip()
        if not resolved_token:
            try:
                raw = await request.body()
                if raw:
                    body = await request.json()
                    if isinstance(body, dict):
                        resolved_token = str(body.get("token") or "").strip()
            except Exception:
                pass
        if not resolved_token:
            raise HTTPException(status_code=400, detail="Missing required field: token")

        unregister_device_token(user.user_id, resolved_token)
        return {"status": "unregistered"}

    @app.get("/api/alerts")
    def get_alerts(
        limit: int = Query(50, ge=1, le=100),
        unreadOnly: bool = Query(False),
        user: AuthenticatedUser = Depends(require_authenticated_user),
    ):
        items = list_user_alerts(user.user_id, limit=limit, unread_only=unreadOnly)
        unread_count = sum(1 for item in items if not item.get("read", False))
        return {"alerts": items, "unreadCount": unread_count}

    @app.post("/api/alerts/read-all")
    def read_all_alerts(user: AuthenticatedUser = Depends(require_authenticated_user)):
        updated_count = mark_all_alerts_read(user.user_id)
        return {"status": "ok", "updatedCount": updated_count}

    @app.post("/api/alerts/{alert_id}/read")
    def read_alert(
        alert_id: str,
        user: AuthenticatedUser = Depends(require_authenticated_user),
    ):
        updated = mark_alert_read(user.user_id, alert_id)
        return {"status": "ok", "id": alert_id, "updated": updated}

    @app.get("/api/articles")
    def articles(
        limit: int = Query(10, ge=1, le=50),
        offset: int = Query(0, ge=0, le=1000),
        hint: str | None = Query(None, max_length=500),
        region: str | None = Query(None, pattern="^[A-Za-z]{2}$"),
        feeds: str | None = Query(None, max_length=500),
        user: AuthenticatedUser = Depends(require_authenticated_user),
    ):
        raw_hint = (hint or "").strip() or None

        # Apply unified ACL Filtering Rules (consolidating personalization & alerting)
        user_prefs = get_user_preferences(user.user_id)
        filtering_rules, default_rule_action = acl.effective_filtering_policy(user_prefs)
        hint = raw_hint
        # An explicit --feed-url wins; otherwise use the client's regional edition.
        url = feed_url or feed.feed_url_for(region)
        custom_feed_map = {
            str(item["id"]): (str(item.get("name") or "Custom Feed"), str(item["url"]))
            for item in (user_prefs.get("customFeeds") or [])
            if isinstance(item, dict) and item.get("id") and item.get("url")
        }
        feed_id_to_url = {"google": url}
        for cf_id, (_, cf_url) in custom_feed_map.items():
            feed_id_to_url[cf_id] = cf_url
        sources = None
        if feeds is not None:
            ids = list(dict.fromkeys(feeds.split(",")))
            if not ids or any(
                item not in feed.FEEDS
                and item not in custom_feed_map
                and not (item == "custom" and feed_url)
                for item in ids
            ):
                raise HTTPException(status_code=400, detail="Select at least one valid feed")
            sources = []
            for item in ids:
                if item == "custom":
                    sources.append(("Server-configured feed", feed_url))
                elif item == "google":
                    sources.append((feed.FEEDS["google"][0], feed.feed_url_for(region)))
                elif item in feed.FEEDS:
                    sources.append(feed.FEEDS[item])
                else:
                    sources.append(custom_feed_map[item])

        def stream():
            try:
                kwargs: dict[str, Any] = {
                    "provider": selected_provider,
                    "filtering_rules": filtering_rules,
                    "default_rule_action": default_rule_action,
                    "feed_id_to_url": feed_id_to_url,
                }
                if sources is not None:
                    kwargs["feed_sources"] = sources
                # Send an immediate heartbeat comment so client connections never idle or abort while scraping
                yield ": heartbeat\n"
                for r in analyze_feed(limit, url, model, ollama_url, hint, cache, offset, **kwargs):
                    yield json.dumps(r, ensure_ascii=False) + "\n"
            except RuntimeError as e:
                yield json.dumps({"fatal": str(e)}) + "\n"

        return StreamingResponse(
            stream(),
            media_type="application/x-ndjson",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    @app.get("/")
    def health(_: AuthenticatedUser = Depends(require_authenticated_user)):
        return {"status": "ok", "service": "contentfirewall-api"}

    return app


app = create_app()
