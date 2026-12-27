import html
import logging
import re
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import extract, feed, gemini, openai_provider, sentiment
from .cache import ArticleCache, SessionArticleCache
from .extract import Article
from .sentiment import OllamaError

FETCH_WORKERS = 8
GEMINI_WORKERS = 4


def select_provider(provider: str, model: str | None, ollama_url: str) -> tuple[str, str]:
    if provider == "gemini":
        return provider, model or gemini.DEFAULT_MODEL
    if provider == "openai":
        return provider, model or openai_provider.DEFAULT_MODEL
    if provider != "ollama":
        raise ValueError(f"Unknown provider: {provider}")
    if sentiment.service_available(ollama_url):
        return provider, model or sentiment.DEFAULT_MODEL
    logging.getLogger(__name__).warning("Ollama is unavailable at %s; selecting Gemini for this process.", ollama_url)
    return "gemini", gemini.DEFAULT_MODEL


def _article_text(link: str, cache: ArticleCache | SessionArticleCache | None) -> tuple[Article | None, int, bool]:
    """Return (article, fetch time in ms, served from cache)."""
    start = time.perf_counter()
    if isinstance(cache, SessionArticleCache):
        hit, article = cache.get_or_fetch(link, extract.fetch_article)
        return article, round((time.perf_counter() - start) * 1000), hit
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
    model: str | None = None,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    hint: str | None = None,
    cache: ArticleCache | SessionArticleCache | None = None,
    offset: int = 0,
    provider: str = "ollama",
    feed_sources: list[tuple[str, str]] | None = None,
) -> Iterator[dict]:
    if provider not in ("ollama", "gemini", "openai"):
        raise ValueError(f"Unknown provider: {provider}")
    default_models = {"ollama": sentiment.DEFAULT_MODEL, "gemini": gemini.DEFAULT_MODEL, "openai": openai_provider.DEFAULT_MODEL}
    model = model or default_models[provider]
    entries = (feed.fetch_merged_entries(feed_sources, limit, offset) if feed_sources is not None
               else feed.fetch_entries(feed_url, limit, offset))
    pool = ThreadPoolExecutor(max_workers=FETCH_WORKERS if provider == "ollama" else GEMINI_WORKERS)
    try:
        if provider in ("gemini", "openai"):
            futures = [pool.submit(_analyze_cloud_entry, entry, model, hint, cache, provider) for entry in entries]
            for future in as_completed(futures):
                yield future.result()
        else:
            futures = [pool.submit(_article_text, entry.link, cache) for entry in entries]
            for entry, future in zip(entries, futures):
                article, fetch_ms, cached = future.result()
                yield _analyze_entry(entry, article, model, ollama_url, hint, fetch_ms, cached)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _prepare_entry(
    entry: feed.Entry,
    article: Article | None,
    fetch_ms: int,
    cached: bool,
) -> tuple[dict, str]:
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
    return result, text


def _analyze_cloud_entry(entry: feed.Entry, model: str, hint: str | None, cache: ArticleCache | SessionArticleCache | None, provider: str) -> dict:
    article, fetch_ms, cached = _article_text(entry.link, cache)
    result, text = _prepare_entry(entry, article, fetch_ms, cached)
    start = time.perf_counter()
    try:
        adapter = gemini if provider == "gemini" else openai_provider
        result.update(adapter.analyze(text, model, hint))
    except (gemini.GeminiError, openai_provider.OpenAIError) as exc:
        result["error"] = str(exc)
    result["llm_ms"] = round((time.perf_counter() - start) * 1000)
    return result


def _analyze_entry(
    entry: feed.Entry,
    article: Article | None,
    model: str,
    ollama_url: str,
    hint: str | None,
    fetch_ms: int,
    cached: bool,
) -> dict:
    result, text = _prepare_entry(entry, article, fetch_ms, cached)
    start = time.perf_counter()
    try:
        result.update(sentiment.analyze(text, model, ollama_url, hint))
    except OllamaError as e:
        result["error"] = str(e)
    result["llm_ms"] = round((time.perf_counter() - start) * 1000)
    return result
