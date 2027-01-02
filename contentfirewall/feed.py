from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
import hashlib
import ipaddress
import logging
from urllib.parse import urlparse

import feedparser

DEFAULT_FEED_URL = "https://news.google.com/rss"
FEEDS = {
    "google": ("Google News", DEFAULT_FEED_URL),
}

MAX_CUSTOM_FEEDS = 25
MAX_CUSTOM_FEED_NAME_LEN = 80
MAX_CUSTOM_FEED_URL_LEN = 500
_BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "metadata"}


def custom_feed_id_for(url: str) -> str:
    return "custom_" + hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:12]


def validate_custom_feed_url(raw_url: str) -> str:
    """Validate and normalize a user-configured RSS feed URL (blocking local/internal hosts)."""
    if not isinstance(raw_url, str):
        raise ValueError("Feed URL must be a string")
    url = raw_url.strip()
    if not url or len(url) > MAX_CUSTOM_FEED_URL_LEN:
        raise ValueError(f"Feed URL must be 1-{MAX_CUSTOM_FEED_URL_LEN} characters")
    if any(ch.isspace() for ch in url):
        raise ValueError("Feed URL cannot contain whitespace")

    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("Feed URL must be a valid http:// or https:// URL")

    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTS or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("Local or internal feed URLs are not allowed")

    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise ValueError("Private or loopback IP addresses are not allowed")
    except ValueError as exc:
        if "not allowed" in str(exc):
            raise

    return url


def validate_webhook_url(raw_url: str) -> str:
    """Validate a user-configured alert webhook URL (SSRF-safe and non-government)."""
    from . import extract

    url = validate_custom_feed_url(raw_url)
    if extract.is_government_url(url):
        raise ValueError("Government domains cannot be used as webhook destinations")
    return url


def normalize_custom_feeds(raw_feeds: object) -> list[dict[str, str]]:
    """Validate, deduplicate, and normalize a list of user-defined custom RSS feeds."""
    if raw_feeds is None:
        return []
    if not isinstance(raw_feeds, list):
        raise ValueError("customFeeds must be a list")

    cleaned: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for item in raw_feeds:
        if not isinstance(item, dict):
            raise ValueError("Each custom feed must be an object with 'name' and 'url'")
        url = validate_custom_feed_url(item.get("url", ""))
        if url in seen_urls:
            continue
        seen_urls.add(url)
        raw_name = str(item.get("name") or "").strip()
        fallback_name = urlparse(url).hostname or "Custom Feed"
        name = (raw_name or fallback_name)[:MAX_CUSTOM_FEED_NAME_LEN]
        cleaned.append(
            {
                "id": custom_feed_id_for(url),
                "name": name,
                "url": url,
            }
        )
        if len(cleaned) >= MAX_CUSTOM_FEEDS:
            break
    return cleaned


def feed_url_for(region: str | None) -> str:
    """Regional edition for an ISO 3166 country code; without one Google picks by the server's IP."""
    if region and len(region) == 2 and region.isascii() and region.isalpha():
        cc = region.upper()
        return f"{DEFAULT_FEED_URL}?hl=en-{cc}&gl={cc}&ceid={cc}:en"
    return DEFAULT_FEED_URL


@dataclass
class Entry:
    title: str
    link: str
    published: str
    source: str
    summary: str


def fetch_entries(url: str = DEFAULT_FEED_URL, limit: int = 10, offset: int = 0) -> list[Entry]:
    agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    try:
        import requests
        resp = requests.get(url, headers={"User-Agent": agent}, timeout=15)
        parsed = feedparser.parse(resp.content)
    except Exception:
        parsed = feedparser.parse(url, agent=agent)

    if parsed.bozo and not parsed.entries:
        raise RuntimeError(f"Could not read feed {url}: {parsed.bozo_exception}")
    entries = []
    for e in parsed.entries[offset : offset + limit]:
        source = e.get("source") or {}
        entries.append(
            Entry(
                title=e.get("title", ""),
                link=e.get("link", ""),
                published=e.get("published", ""),
                source=source.get("title", "") if hasattr(source, "get") else "",
                summary=e.get("summary", ""),
            )
        )
    return entries


def fetch_merged_entries(sources: list[tuple[str, str]], limit: int, offset: int) -> list[Entry]:
    if not sources:
        return []
    feeds = []
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        futures = [(name, pool.submit(fetch_entries, url, limit + offset)) for name, url in sources]
        for name, future in futures:
            try:
                entries = future.result()
                feeds.append([Entry(entry.title, entry.link, entry.published, entry.source or name, entry.summary) for entry in entries])
            except Exception as exc:
                logging.getLogger(__name__).warning("Feed %s failed: %s", name, type(exc).__name__)
    if not feeds:
        raise RuntimeError("Unable to fetch any selected feeds")
    merged = []
    seen = set()
    for index in range(max((len(entries) for entries in feeds), default=0)):
        for entries in feeds:
            if index < len(entries) and entries[index].link and entries[index].link not in seen:
                seen.add(entries[index].link)
                merged.append(entries[index])
    return merged[offset:offset + limit]
