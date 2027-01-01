from unittest.mock import patch

import pytest
from contentfirewall import alerts, feed
from contentfirewall.auth import AuthenticatedUser, require_authenticated_user
from fastapi.testclient import TestClient
from contentfirewall.web import create_app


def _authed_app(**kwargs):
    app = create_app(**kwargs)
    fake_user = AuthenticatedUser(user_id="test_user", email="test@example.com", display_name="Test")
    app.dependency_overrides[require_authenticated_user] = lambda: fake_user
    return app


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
        client = TestClient(_authed_app(provider="openai"))
        catalog = client.get("/api/feeds").json()
        assert len(catalog["feeds"]) == 1
        assert catalog["feeds"][0]["id"] == "google"
        assert catalog["default"] == ["google"]
        assert client.get("/api/articles?feeds=google&region=IN").status_code == 200
        assert client.get("/api/articles?feeds=unknown").status_code == 400
        assert client.get("/api/articles?feeds=").status_code == 400
    sources = analyze.call_args.kwargs["feed_sources"]
    assert len(sources) == 1
    assert sources[0][1].endswith("ceid=IN:en")


def test_custom_feed_remains_available():
    client = TestClient(_authed_app(provider="openai", feed_url="https://example.com/rss"))
    assert client.get("/api/feeds").json()["default"] == ["custom"]
    with patch("contentfirewall.web.analyze_feed", return_value=iter([])) as analyze:
        assert client.get("/api/articles?feeds=custom,google").status_code == 200
    assert analyze.call_args.kwargs["feed_sources"][0] == ("Server-configured feed", "https://example.com/rss")


def test_user_configurable_custom_feeds_end_to_end():
    from tests.test_alerts import FakeFirestore

    db = FakeFirestore()
    client = TestClient(_authed_app(provider="openai"))
    feed_a_url = "https://news.example.com/rss/headlines.xml"
    feed_b_url = "https://updates.example.org/feed/"
    feed_a_id = feed.custom_feed_id_for(feed_a_url)
    feed_b_id = feed.custom_feed_id_for(feed_b_url)

    with patch("contentfirewall.firestore_db.get_firestore_client", return_value=db):
        res = client.put(
            "/api/preferences",
            json={
                "selectedFeeds": ["google", feed_a_id, feed_b_id],
                "customFeeds": [
                    {"name": "Example Headlines", "url": feed_a_url},
                    {"name": "Example Updates", "url": feed_b_url},
                ],
            },
        )
        assert res.status_code == 200
        saved = res.json()
        assert len(saved["customFeeds"]) == 2
        assert saved["customFeeds"][0]["id"] == feed_a_id

        catalog = client.get("/api/feeds").json()["feeds"]
        custom_entries = [item for item in catalog if item.get("custom")]
        assert len(custom_entries) == 2
        assert {item["id"] for item in custom_entries} == {feed_a_id, feed_b_id}

        with patch("contentfirewall.web.analyze_feed", side_effect=lambda *args, **kwargs: iter([])) as analyze:
            art_res = client.get(f"/api/articles?feeds={feed_a_id},{feed_b_id}")
            assert art_res.status_code == 200
        assert analyze.call_args.kwargs["feed_sources"] == [
            ("Example Headlines", feed_a_url),
            ("Example Updates", feed_b_url),
        ]

        # Alert worker resolves user-defined custom feeds too
        resolved = alerts.resolve_feed_sources(
            saved["selectedFeeds"],
            region="US",
            custom_feeds=saved["customFeeds"],
        )
        assert ("Example Headlines", feed_a_url) in resolved
        assert ("Example Updates", feed_b_url) in resolved


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/feed.xml",
        "http://localhost:8080/feed",
        "http://127.0.0.1/feed",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "not a url",
    ],
)
def test_custom_feed_url_validation_blocks_unsafe_urls(bad_url):
    with pytest.raises(ValueError):
        feed.validate_custom_feed_url(bad_url)