import json
import re
from dataclasses import dataclass
from urllib.parse import quote, urlparse, urljoin

import requests
import trafilatura

MAX_CHARS = 6000
MAX_BYTES = 2_000_000
MAX_REDIRECTS = 5
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; contentfirewall/0.1)"}
BATCH_URL = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
_GOV_SLD_PATTERN = re.compile(r"(?:^|\.)(?:gov|gob|gouv)\.[a-z]{2}$")
_US_STATE_GOV_PATTERN = re.compile(r"(?:^|\.)state\.[a-z]{2}\.us$")


def _is_google_news(url: str) -> bool:
    return urlparse(url).hostname == "news.google.com"


def is_government_url(url: str) -> bool:
    """Return True for government domains that must never be HTML-scraped."""
    if not isinstance(url, str) or not url.strip():
        return False
    host = (urlparse(url.strip()).hostname or "").lower().rstrip(".")
    if not host:
        return False
    if (
        host == "gov"
        or host.endswith(".gov")
        or host == "mil"
        or host.endswith(".mil")
        or host.endswith(".fed.us")
        or host.endswith(".gc.ca")
    ):
        return True
    if _GOV_SLD_PATTERN.search(host) or _US_STATE_GOV_PATTERN.search(host):
        return True
    return False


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
    """Return the article body and lead image, or None if blocked (e.g. government site) or unparseable."""
    if is_government_url(link):
        return None
    if _is_google_news(link):
        link = resolve_google_news_url(link, timeout)
        if not link or is_government_url(link):
            return None

    current_url = link
    resp = None
    try:
        for _ in range(MAX_REDIRECTS + 1):
            if is_government_url(current_url):
                return None
            resp = requests.get(
                current_url,
                headers=HEADERS,
                timeout=timeout,
                allow_redirects=False,
            )
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                next_url = urljoin(current_url, resp.headers["Location"])
                if not next_url.startswith(("http://", "https://")) or is_government_url(next_url):
                    return None
                current_url = next_url
                continue
            resp.raise_for_status()
            break
        else:
            return None
    except requests.RequestException:
        return None

    if resp is None or is_government_url(resp.url) or _is_google_news(resp.url) or len(resp.content) > MAX_BYTES:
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
