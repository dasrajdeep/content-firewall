import json
from pathlib import Path

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import feed, sentiment
from .cache import ArticleCache
from .pipeline import analyze_feed

STATIC = Path(__file__).parent / "static"


def create_app(
    model: str = sentiment.DEFAULT_MODEL,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    feed_url: str = feed.DEFAULT_FEED_URL,
    cache: ArticleCache | None = None,
) -> FastAPI:
    app = FastAPI(title="contentfirewall")

    @app.get("/api/articles")
    def articles(
        limit: int = Query(10, ge=1, le=50),
        offset: int = Query(0, ge=0, le=1000),
        hint: str | None = Query(None, max_length=500),
        use_cache: bool = True,
    ):
        hint = (hint or "").strip() or None

        def stream():
            try:
                for r in analyze_feed(
                    limit, feed_url, model, ollama_url, hint, cache if use_cache else None, offset
                ):
                    yield json.dumps(r, ensure_ascii=False) + "\n"
            except RuntimeError as e:
                yield json.dumps({"fatal": str(e)}) + "\n"

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
