from unittest.mock import patch

import pytest
from contentfirewall import feed
from fastapi.testclient import TestClient
from contentfirewall.web import create_app


def test_merge_paginates_after_interleaving_and_deduplication():
    def entry(title, link):
        return feed.Entry(title, link, "", "", "")

    sources = [("One", "url1"), ("Two", "url2")]
    responses = {"url1": [entry("a", "a"), entry("b", "b"), entry("c", "c")],
                 "url2": [entry("duplicate", "a"), entry("d", "d"), entry("e", "e")]}
    with patch("contentfirewall.feed.fetch_entries", side_effect=lambda url, limit: responses[url]):
        results = feed.fetch_merged_entries(sources, 2, 1)
    assert [item.link for item in results] == ["b", "d"]
    assert [item.source for item in results] == ["One", "Two"]


def test_failed_feed_does_not_hide_other_feeds():
    entry = feed.Entry("a", "a", "", "", "")
    def fetch(url, limit):
        if url == "bad":
            raise RuntimeError("unavailable")
        return [entry]
    with patch("contentfirewall.feed.fetch_entries", side_effect=fetch):
        assert feed.fetch_merged_entries([("bad", "bad"), ("good", "good")], 10, 0)[0].source == "good"


def test_all_feeds_failing_reports_error():
    with patch("contentfirewall.feed.fetch_entries", side_effect=RuntimeError("unavailable")):
        with pytest.raises(RuntimeError, match="Unable to fetch any selected feeds"):
            feed.fetch_merged_entries([("bad", "bad")], 10, 0)


def test_page_slices_do_not_duplicate_entries():
    sources = [("One", "url1"), ("Two", "url2")]
    responses = {"url1": [feed.Entry(str(index), f"a{index}", "", "", "") for index in range(5)],
                 "url2": [feed.Entry(str(index), f"b{index}", "", "", "") for index in range(5)]}
    with patch("contentfirewall.feed.fetch_entries", side_effect=lambda url, limit: responses[url][:limit]):
        first = feed.fetch_merged_entries(sources, 3, 0)
        second = feed.fetch_merged_entries(sources, 3, 3)
    assert [entry.link for entry in first + second] == ["a0", "b0", "a1", "b1", "a2", "b2"]


def test_catalog_and_selected_sources_pass_through_to_pipeline():
    with patch("contentfirewall.web.analyze_feed", side_effect=lambda *args, **kwargs: iter([])) as analyze:
        client = TestClient(create_app(provider="openai"))
        catalog = client.get("/api/feeds").json()
        assert len(catalog["feeds"]) == 6 and catalog["default"] == ["google"]
        assert client.get("/api/articles?feeds=google,cbs&region=IN").status_code == 200
        assert client.get("/api/articles?feeds=unknown").status_code == 400
        assert client.get("/api/articles?feeds=").status_code == 400
    sources = analyze.call_args.kwargs["feed_sources"]
    assert sources[0][1].endswith("ceid=IN:en")
    assert sources[1] == feed.FEEDS["cbs"]


def test_custom_feed_remains_available():
    client = TestClient(create_app(provider="openai", feed_url="https://example.com/rss"))
    assert client.get("/api/feeds").json()["default"] == ["custom"]
    with patch("contentfirewall.web.analyze_feed", return_value=iter([])) as analyze:
        assert client.get("/api/articles?feeds=custom,vox").status_code == 200
    assert analyze.call_args.kwargs["feed_sources"][0] == ("Server-configured feed", "https://example.com/rss")