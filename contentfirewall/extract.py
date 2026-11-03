import json
import re
from dataclasses import dataclass
from urllib.parse import quote, urlparse, urljoin

import requests
import trafilatura

MAX_CHARS = 6000
MAX_BYTES = 2_000_000
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; contentfirewall/0.1)"}
BATCH_URL = "https://news.google.com/_/DotsSplashUi/data/batchexecute"


def _is_google_news(url: str) -> bool:
    return urlparse(url).hostname == "news.google.com"


def resolve_google_news_url(link: str, timeout: float = 10) -> str | None:
    """Google News links are JS-redirect pages, so decode the publisher URL via its batchexecute endpoint."""
    try:
        page = requests.get(link, headers=HEADERS, timeout=timeout)
        page.raise_for_status()
        attrs = {
            k: m.group(1)
            for k in ("id", "ts", "sg")
            if (m := re.search(rf'data-n-a-{k}="([^"]*)"', page.text))
        }
        if len(attrs) != 3:
            return None
        inner = (
            '["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
            f'"X","X",1,[1,1,1],1,1,null,0,0,null,0],"{attrs["id"]}",{attrs["ts"]},"{attrs["sg"]}"]'
        )
        body = "f.req=" + quote(json.dumps([[["Fbv4je", inner]]]))
        resp = requests.post(
            BATCH_URL,
            data=body,
            headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
            timeout=timeout,
        )
        resp.raise_for_status()
        outer = json.loads(resp.text.split("\n\n", 1)[1])
        url = json.loads(outer[0][2])[1]
    except (requests.RequestException, ValueError, IndexError, KeyError, TypeError):
        return None
    return url if isinstance(url, str) and url.startswith(("http://", "https://")) else None


@dataclass
class Article:
    text: str
    image: str | None = None


def fetch_article(link: str, timeout: float = 10) -> Article | None:
    """Return the article body and lead image, or None if the page can't be resolved or parsed."""
    if _is_google_news(link):
        link = resolve_google_news_url(link, timeout)
        if not link:
            return None
    try:
        resp = requests.get(link, headers=HEADERS, timeout=timeout, allow_redirects=True)
        resp.raise_for_status()
    except requests.RequestException:
        return None
    if _is_google_news(resp.url) or len(resp.content) > MAX_BYTES:
        return None
    text = trafilatura.extract(resp.text)
    if not text:
        return None
    meta = trafilatura.extract_metadata(resp.text)
    image = meta.image if meta and meta.image else None
    if image:
        image = urljoin(resp.url, image)
        if not image.startswith(("http://", "https://")):
            image = None
    return Article(text[:MAX_CHARS], image)
