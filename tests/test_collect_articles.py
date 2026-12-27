import json
from unittest.mock import patch

from benchmark import collect_articles
from contentfirewall import feed
from contentfirewall.extract import Article


def entry(title):
    return feed.Entry(title, f"https://example.com/{title}", "", "Example", "summary")


def test_sample_is_balanced_deterministic_and_deduplicated():
    feeds = {"google_news": [entry("a"), entry("b")], "cbs_news": [entry("a"), entry("c")]}
    sample = collect_articles.sample_entries(feeds, 3, 42)
    assert sample == collect_articles.sample_entries(feeds, 3, 42)
    assert len(sample) == 3
    assert len({item.link for _, item in sample}) == 3
    assert {source for source, _ in sample} == set(feeds)


def test_record_uses_app_text_and_snippet_fallback():
    with patch("benchmark.collect_articles.extract.fetch_article", return_value=Article("body", "https://example.com/image.jpg")):
        record = collect_articles.make_record("cbs_news", entry("article"))
    assert record["text"] == "body"
    assert record["text_source"] == "article"
    assert record["image_url"].endswith("image.jpg")
    with patch("benchmark.collect_articles.extract.fetch_article", return_value=None):
        fallback = collect_articles.make_record("cbs_news", entry("article"))
    assert fallback["text"] == "article\nsummary"
    assert fallback["text_source"] == "snippet"


def test_write_jsonl_without_overwriting(tmp_path):
    output = tmp_path / "data" / "articles.jsonl"
    record = {"feed_name": "google_news", "text_source": "article", "text": "body"}
    with patch("benchmark.collect_articles.collect", return_value=([record], {})):
        assert collect_articles.main(["--limit", "1", "--out", str(output)]) == 0
    assert json.loads(output.read_text(encoding="utf-8")) == record


def test_default_output_is_in_benchmark_data(monkeypatch, tmp_path):
    monkeypatch.setattr(collect_articles, "__file__", str(tmp_path / "benchmark" / "collect_articles.py"))
    record = {"feed_name": "google_news", "text_source": "article", "text": "body"}
    with patch("benchmark.collect_articles.collect", return_value=([record], {})):
        assert collect_articles.main(["--limit", "1"]) == 0
    output = tmp_path / "benchmark" / "data" / "articles.jsonl"
    assert json.loads(output.read_text(encoding="utf-8")) == record