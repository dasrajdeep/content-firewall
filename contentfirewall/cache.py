import sqlite3
import time
from threading import Lock
from pathlib import Path
from collections.abc import Callable

from .extract import Article

DEFAULT_PATH = Path.home() / ".cache" / "contentfirewall" / "articles.sqlite3"
TEXT_TTL = 7 * 24 * 3600
# Failures expire sooner so paywalled or flaky pages get retried.
MISS_TTL = 3600


class SessionArticleCache:
    def __init__(self):
        self._articles: dict[str, Article | None] = {}
        self._locks: dict[str, Lock] = {}
        self._guard = Lock()

    def get_or_fetch(self, link: str, fetch: Callable[[str], Article | None]) -> tuple[bool, Article | None]:
        with self._guard:
            lock = self._locks.setdefault(link, Lock())
        with lock:
            with self._guard:
                if link in self._articles:
                    return True, self._articles[link]
            article = fetch(link)
            with self._guard:
                self._articles[link] = article
            return False, article


class ArticleCache:
    def __init__(self, path: Path = DEFAULT_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS articles (link TEXT PRIMARY KEY, text TEXT, fetched_at REAL NOT NULL)"
            )
            # Databases created before images were cached lack this column.
            if "image" not in [r[1] for r in db.execute("PRAGMA table_info(articles)")]:
                db.execute("ALTER TABLE articles ADD COLUMN image TEXT")

    def _connect(self) -> sqlite3.Connection:
        # One connection per call keeps this safe to use from worker threads.
        return sqlite3.connect(self.path, timeout=10)

    def get(self, link: str) -> tuple[bool, Article | None]:
        """Return (hit, article); article is None for a cached failed fetch."""
        with self._connect() as db:
            row = db.execute("SELECT text, image, fetched_at FROM articles WHERE link = ?", (link,)).fetchone()
        if row is None:
            return False, None
        text, image, fetched_at = row
        if time.time() - fetched_at > (TEXT_TTL if text else MISS_TTL):
            return False, None
        # Rows from before images were cached have image NULL; refetch them.
        if text and image is None:
            return False, None
        return True, Article(text, image or None) if text else None

    def put(self, link: str, article: Article | None) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO articles (link, text, image, fetched_at) VALUES (?, ?, ?, ?)",
                (link, article.text if article else None, (article.image or "") if article else None, time.time()),
            )
