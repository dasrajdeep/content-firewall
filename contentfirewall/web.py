import os
import json
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from . import feed, sentiment
from .auth import AuthenticatedUser, require_authenticated_user, verify_google_id_token
from .cache import ArticleCache, SessionArticleCache
from .firestore_db import get_user_preferences, save_user_preferences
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
    app = FastAPI(title="contentfirewall")

    @app.get("/api/feeds")
    def available_feeds(_: AuthenticatedUser = Depends(require_authenticated_user)):
        catalog = [{"id": key, "name": name} for key, (name, _) in feed.FEEDS.items()]
        if feed_url:
            catalog.append({"id": "custom", "name": "Server-configured feed"})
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

        saved = save_user_preferences(
            user_id=user.user_id,
            preferences=body,
            email=user.email,
            display_name=user.display_name,
        )
        return saved

    @app.get("/api/articles")
    def articles(
        limit: int = Query(10, ge=1, le=50),
        offset: int = Query(0, ge=0, le=1000),
        hint: str | None = Query(None, max_length=500),
        region: str | None = Query(None, pattern="^[A-Za-z]{2}$"),
        feeds: str | None = Query(None, max_length=200),
        user: AuthenticatedUser = Depends(require_authenticated_user),
    ):
        raw_hint = (hint or "").strip() or None

        # Apply stored user personalization prompt
        user_prefs = get_user_preferences(user.user_id)
        if user_prefs.get("personalizationEnabled") and user_prefs.get("personalizationPrompt"):
            p_prompt = user_prefs["personalizationPrompt"].strip()
            if p_prompt:
                hint = f"{p_prompt}; specifically: {raw_hint}" if raw_hint else p_prompt
            else:
                hint = raw_hint
        else:
            hint = raw_hint
        # An explicit --feed-url wins; otherwise use the client's regional edition.
        url = feed_url or feed.feed_url_for(region)
        sources = None
        if feeds is not None:
            ids = list(dict.fromkeys(feeds.split(",")))
            if not ids or any(item not in feed.FEEDS and not (item == "custom" and feed_url) for item in ids):
                raise HTTPException(status_code=400, detail="Select at least one valid feed")
            sources = [("Server-configured feed", feed_url) if item == "custom" else
                       (feed.FEEDS[item][0], feed.feed_url_for(region) if item == "google" else feed.FEEDS[item][1])
                       for item in ids]

        def stream():
            try:
                kwargs = {"provider": selected_provider}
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
    def health():
        return {"status": "ok", "service": "contentfirewall-api"}

    return app


app = create_app()
