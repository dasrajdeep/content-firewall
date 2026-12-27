import json
from unittest.mock import MagicMock, patch

import pytest
import requests
from fastapi.testclient import TestClient

from contentfirewall import extract, feed, sentiment
from contentfirewall.web import create_app

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Headline A</title><link>https://example.com/a</link>
<pubDate>Mon, 01 Nov 2026 10:00:00 GMT</pubDate><description>&lt;b&gt;Sum&lt;/b&gt;</description>
<source url="https://example.com">Example</source></item>
<item><title>Headline B</title><link>https://example.com/b</link></item>
</channel></rss>"""


def _resp(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.ok = status < 400
    r.text = ""
    r.json.return_value = body
    return r


def test_fetch_entries(tmp_path):
    p = tmp_path / "feed.xml"
    p.write_text(RSS, encoding="utf-8")
    entries = feed.fetch_entries(str(p), limit=1)
    assert len(entries) == 1
    assert entries[0].title == "Headline A"
    assert entries[0].source == "Example"


def test_analyze_ok():
    content = json.dumps({"sentiment": "positive", "score": 0.7, "rationale": "Good news", "summary": "S"})
    with patch("requests.post", return_value=_resp(body={"message": {"content": content}})):
        assert sentiment.analyze("text")["sentiment"] == "positive"


def test_analyze_malformed():
    with patch("requests.post", return_value=_resp(body={"message": {"content": "not json"}})):
        with pytest.raises(sentiment.OllamaError):
            sentiment.analyze("text")


def test_analyze_model_missing():
    with patch("requests.post", return_value=_resp(status=404)):
        with pytest.raises(sentiment.OllamaError, match="ollama pull"):
            sentiment.analyze("text")


def test_analyze_unreachable():
    with patch("requests.post", side_effect=requests.ConnectionError):
        with pytest.raises(sentiment.OllamaError, match="Cannot reach"):
            sentiment.analyze("text")


def test_extract_google_redirect_returns_none():
    r = MagicMock(url="https://news.google.com/consent", content=b"x", text="x")
    with patch("requests.get", return_value=r):
        assert extract.fetch_article("https://news.google.com/rss/articles/x") is None


def test_web_streams_results():
    fake = [{"title": "T", "link": "https://e.com", "sentiment": "neutral", "score": 0.0}]
    with patch("contentfirewall.web.analyze_feed", return_value=iter(fake)):
        client = TestClient(create_app())
        resp = client.get("/api/articles?limit=1")
    assert json.loads(resp.text.strip())["title"] == "T"
    assert client.get("/").status_code == 200


def test_web_rejects_bad_limit():
    assert TestClient(create_app()).get("/api/articles?limit=0").status_code == 422


def test_analyze_with_hint():
    content = json.dumps({"sentiment": "neutral", "score": 0, "rationale": "r", "summary": "s", "matches": True})
    with patch("requests.post", return_value=_resp(body={"message": {"content": content}})) as post:
        out = sentiment.analyze("text", hint="about layoffs")
    assert out["matches"] is True
    assert "matches" in post.call_args.kwargs["json"]["format"]["required"]


def test_pipeline_uses_cache(tmp_path):
    from contentfirewall.cache import ArticleCache
    from contentfirewall.extract import Article
    from contentfirewall.pipeline import analyze_feed

    cache = ArticleCache(tmp_path / "c.sqlite3")
    entries = [feed.Entry("T", "https://e.com/a", "", "", "sum")]
    ok = {"sentiment": "neutral", "score": 0.0, "rationale": "r", "summary": "s"}
    with patch("contentfirewall.feed.fetch_entries", return_value=entries), \
         patch("contentfirewall.extract.fetch_article", return_value=Article("body", "https://e.com/i.jpg")) as get, \
            patch("contentfirewall.sentiment.service_available", return_value=True), \
         patch("contentfirewall.sentiment.analyze", return_value=ok):
        list(analyze_feed(cache=cache))
        results = list(analyze_feed(cache=cache))
    assert get.call_count == 1
    assert results[0]["image"] == "https://e.com/i.jpg"


def test_cache_expires_failures(tmp_path):
    from contentfirewall import cache as cache_mod

    c = cache_mod.ArticleCache(tmp_path / "c.sqlite3")
    c.put("l", None)
    assert c.get("l") == (True, None)
    with patch("time.time", return_value=__import__("time").time() + cache_mod.MISS_TTL + 1):
        assert c.get("l") == (False, None)


def test_feed_url_for_region():
    assert feed.feed_url_for("in") == "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en"
    for bad in (None, "", "India", "1N", "é1"):
        assert feed.feed_url_for(bad) == feed.DEFAULT_FEED_URL


def test_web_uses_client_region():
    with patch("contentfirewall.web.analyze_feed", return_value=iter([])) as af:
        client = TestClient(create_app())
        client.get("/api/articles?region=IN")
        client.get("/api/articles")
        assert client.get("/api/articles?region=India").status_code == 422
    assert af.call_args_list[0].args[1].endswith("ceid=IN:en")
    assert af.call_args_list[1].args[1] == feed.DEFAULT_FEED_URL


def test_explicit_feed_url_beats_region():
    with patch("contentfirewall.web.analyze_feed", return_value=iter([])) as af:
        TestClient(create_app(feed_url="https://example.com/rss")).get("/api/articles?region=IN")
    assert af.call_args.args[1] == "https://example.com/rss"
