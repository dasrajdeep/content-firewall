from concurrent.futures import ThreadPoolExecutor
from threading import Event

from contentfirewall.cache import SessionArticleCache
from contentfirewall.extract import Article


def test_cache_shares_fetch_and_caches_missing_articles():
    cache = SessionArticleCache()
    calls = []
    def fetch(link):
        calls.append(link)
        return None
    assert cache.get_or_fetch("url", fetch) == (False, None)
    assert cache.get_or_fetch("url", fetch) == (True, None)
    assert calls == ["url"]
    assert SessionArticleCache().get_or_fetch("url", fetch) == (False, None)


def test_concurrent_requests_for_same_article_share_fetch():
    cache = SessionArticleCache()
    started = Event()
    release = Event()
    calls = []
    article = Article("body")
    def fetch(link):
        calls.append(link)
        started.set()
        assert release.wait(5)
        return article
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(cache.get_or_fetch, "url", fetch)
        assert started.wait(5)
        second = pool.submit(cache.get_or_fetch, "url", fetch)
        release.set()
        outcomes = [first.result(), second.result()]
    assert sorted(hit for hit, _ in outcomes) == [False, True]
    assert all(value == article for _, value in outcomes)
    assert calls == ["url"]


def test_backend_reuses_articles_until_recreated():
    import json
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from contentfirewall import feed
    from contentfirewall.web import create_app

    entry = feed.Entry("Title", "https://example.com/article", "", "", "summary")
    analysis = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason"}
    with patch("contentfirewall.feed.fetch_entries", return_value=[entry]), \
         patch("contentfirewall.extract.fetch_article", return_value=Article("body")) as fetch, \
         patch("contentfirewall.openai_provider.analyze", return_value=analysis) as analyze:
        client = TestClient(create_app(provider="openai"))
        first = json.loads(client.get("/api/articles?hint=one&use_cache=false").text)
        second = json.loads(client.get("/api/articles?hint=two&use_cache=false").text)
        restarted = TestClient(create_app(provider="openai"))
        third = json.loads(restarted.get("/api/articles?hint=three").text)
    assert [first["cached"], second["cached"], third["cached"]] == [False, True, False]
    assert fetch.call_count == 2
    assert {call.args[2] for call in analyze.call_args_list} == {"one", "two", "three"}