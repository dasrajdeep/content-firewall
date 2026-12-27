import argparse
import hashlib
import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

from contentfirewall import extract, feed
from contentfirewall.pipeline import _prepare_entry

SOURCES = {
    "google_news": "https://news.google.com/rss",
    "cbs_news": "https://www.cbsnews.com/feeds/rss/main.rss",
    "nbc_news": "https://feeds.nbcnews.com/nbcnews/public/news",
    "vox": "https://www.vox.com/rss/index.xml",
    "business_insider": "https://feeds.businessinsider.com/custom/all",
    "new_yorker": "https://www.newyorker.com/feed/rss",
}


def read_feed(url: str) -> list[feed.Entry]:
    response = requests.get(url, headers=extract.HEADERS, timeout=20)
    response.raise_for_status()
    return feed.fetch_entries(response.content, limit=500)


def sample_entries(feeds: dict[str, list[feed.Entry]], limit: int, seed: int) -> list[tuple[str, feed.Entry]]:
    rng = random.Random(seed)
    queues = {}
    for source, entries in feeds.items():
        queues[source] = list(entries)
        rng.shuffle(queues[source])
    selected = []
    seen = set()
    while len(selected) < limit and any(queues.values()):
        for source, entries in queues.items():
            while entries:
                entry = entries.pop()
                parsed = urlparse(entry.link)
                if parsed.scheme in ("http", "https") and parsed.netloc and entry.link not in seen:
                    seen.add(entry.link)
                    selected.append((source, entry))
                    break
            if len(selected) == limit:
                break
    return selected


def make_record(source: str, entry: feed.Entry) -> dict:
    article = extract.fetch_article(entry.link)
    metadata, text = _prepare_entry(entry, article, 0, False)
    return {
        "id": hashlib.sha256(entry.link.encode("utf-8")).hexdigest(),
        "feed_name": source,
        "feed_url": SOURCES[source],
        "title": entry.title,
        "url": entry.link,
        "publisher": entry.source or source,
        "published": entry.published,
        "rss_summary": entry.summary,
        "text": text,
        "text_source": metadata["text_source"],
        "image_url": metadata["image"],
        "text_max_chars": extract.MAX_CHARS if article else None,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }


def collect(limit: int, seed: int, workers: int) -> tuple[list[dict], dict[str, str]]:
    feeds = {}
    failures = {}
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        futures = {source: pool.submit(read_feed, url) for source, url in SOURCES.items()}
        for source, future in futures.items():
            try:
                feeds[source] = future.result()
            except Exception as exc:
                failures[source] = f"{type(exc).__name__}: {exc}"
                feeds[source] = []
            print(f"{source}: {len(feeds[source])} entries", flush=True)
    selected = sample_entries(feeds, limit, seed)
    records = [None] * len(selected)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(make_record, source, entry): index for index, (source, entry) in enumerate(selected)}
        for completed, future in enumerate(as_completed(futures), 1):
            index = futures[future]
            try:
                records[index] = future.result()
            except Exception as exc:
                source, entry = selected[index]
                failures[f"article:{entry.link}"] = f"{type(exc).__name__}: {exc}"
                metadata, text = _prepare_entry(entry, None, 0, False)
                records[index] = {
                    "id": hashlib.sha256(entry.link.encode("utf-8")).hexdigest(),
                    "feed_name": source, "feed_url": SOURCES[source], "title": entry.title,
                    "url": entry.link, "publisher": entry.source or source, "published": entry.published,
                    "rss_summary": entry.summary, "text": text, "text_source": metadata["text_source"],
                    "image_url": None, "text_max_chars": None,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "extraction_error": type(exc).__name__,
                }
            if completed % 10 == 0 or completed == len(selected):
                print(f"Fetched {completed}/{len(selected)} articles", flush=True)
    return records, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect RSS articles as JSONL for LLM benchmarks.")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "data" / "articles.jsonl")
    args = parser.parse_args(argv)
    if args.limit < 1 or not 1 <= args.workers <= 16:
        parser.error("--limit must be positive and --workers must be between 1 and 16")
    if args.out.exists():
        parser.error(f"output already exists: {args.out}")
    records, failures = collect(args.limit, args.seed, args.workers)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as output:
        for record in records:
            output.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"Wrote {len(records)} articles to {args.out}")
    print(f"Sources: {dict(Counter(record['feed_name'] for record in records))}")
    print(f"Text sources: {dict(Counter(record['text_source'] for record in records))}")
    for source, error in failures.items():
        print(f"Failed {source}: {error}")
    if len(records) < args.limit:
        print(f"Only {len(records)} unique entries were available; requested {args.limit}.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())