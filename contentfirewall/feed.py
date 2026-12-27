from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
import logging

import feedparser

DEFAULT_FEED_URL = "https://news.google.com/rss"
FEEDS = {
    "google": ("Google News", DEFAULT_FEED_URL),
    "cbs": ("CBS News", "https://www.cbsnews.com/feeds/rss/main.rss"),
    "nbc": ("NBC News", "https://feeds.nbcnews.com/nbcnews/public/news"),
    "vox": ("Vox", "https://www.vox.com/rss/index.xml"),
    "business_insider": ("Business Insider", "https://feeds.businessinsider.com/custom/all"),
    "new_yorker": ("The New Yorker", "https://www.newyorker.com/feed/rss"),
}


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
