import html
import re
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

from . import extract, feed, sentiment
from .cache import ArticleCache
from .extract import Article
from .sentiment import OllamaError

FETCH_WORKERS = 8


def _article_text(link: str, cache: ArticleCache | None) -> tuple[Article | None, int, bool]:
    """Return (article, fetch time in ms, served from cache)."""
    start = time.perf_counter()
    if cache:
        hit, article = cache.get(link)
        if hit:
            return article, round((time.perf_counter() - start) * 1000), True
    article = extract.fetch_article(link)
    if cache:
        cache.put(link, article)
    return article, round((time.perf_counter() - start) * 1000), False


def _strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", s)).strip()


def analyze_feed(
    limit: int = 10,
    feed_url: str = feed.DEFAULT_FEED_URL,
    model: str = sentiment.DEFAULT_MODEL,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    hint: str | None = None,
    cache: ArticleCache | None = None,
    offset: int = 0,
) -> Iterator[dict]:
    entries = feed.fetch_entries(feed_url, limit, offset)
    # Downloads run in parallel; model calls stay sequential and results keep feed order.
    pool = ThreadPoolExecutor(max_workers=FETCH_WORKERS)
    try:
        futures = [pool.submit(_article_text, e.link, cache) for e in entries]
        for entry, future in zip(entries, futures):
            article, fetch_ms, cached = future.result()
            yield _analyze_entry(entry, article, model, ollama_url, hint, fetch_ms, cached)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _analyze_entry(
    entry: feed.Entry,
    article: Article | None,
    model: str,
    ollama_url: str,
    hint: str | None,
    fetch_ms: int,
    cached: bool,
) -> dict:
    result = {
        "title": entry.title,
        "link": entry.link,
        "published": entry.published,
        "source": entry.source,
        "text_source": "article",
        "sentiment": None,
        "score": None,
        "rationale": None,
        "summary": None,
        "image": article.image if article else None,
        "matches": None,
        "error": None,
        "fetch_ms": fetch_ms,
        "cached": cached,
        "llm_ms": None,
    }
    if article:
        text = article.text
    else:
        result["text_source"] = "snippet"
        text = f"{entry.title}\n{_strip_tags(entry.summary)}"
    start = time.perf_counter()
    try:
        result.update(sentiment.analyze(text, model, ollama_url, hint))
    except OllamaError as e:
        result["error"] = str(e)
    result["llm_ms"] = round((time.perf_counter() - start) * 1000)
    return result
