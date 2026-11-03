from dataclasses import dataclass

import feedparser

DEFAULT_FEED_URL = "https://news.google.com/rss"


@dataclass
class Entry:
    title: str
    link: str
    published: str
    source: str
    summary: str


def fetch_entries(url: str = DEFAULT_FEED_URL, limit: int = 10, offset: int = 0) -> list[Entry]:
    parsed = feedparser.parse(url)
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
