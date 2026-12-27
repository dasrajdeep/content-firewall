import json
from unittest.mock import patch

from contentfirewall import benchmark, feed
from contentfirewall.extract import Article


def test_benchmark_reuses_same_article_and_filter_for_all_providers(tmp_path):
    entry = feed.Entry("Title", "https://example.com/article", "", "", "")
    output = tmp_path / "benchmark.json"
    analysis = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason", "matches": True}
    with patch("contentfirewall.feed.fetch_entries", return_value=[entry]), \
         patch("contentfirewall.extract.fetch_article", return_value=Article("article body")) as fetch, \
         patch("contentfirewall.sentiment.analyze", return_value=analysis) as ollama, \
         patch("contentfirewall.gemini.analyze", return_value=analysis) as gemini, \
         patch("contentfirewall.openai_provider.analyze", return_value=analysis) as openai:
        assert benchmark.main(["--limit", "1", "--hint", "topic", "--out", str(output)]) == 0
    fetch.assert_called_once()
    assert ollama.call_args.args[0] == gemini.call_args.args[0] == openai.call_args.args[0] == "article body"
    assert ollama.call_args.args[3] == gemini.call_args.args[2] == openai.call_args.args[2] == "topic"
    data = json.loads(output.read_text(encoding="utf-8"))
    assert len(data["providers"]) == 3
    assert all(report["succeeded"] == 1 for report in data["providers"])


def test_failed_provider_reported_without_switching():
    article = ({"title": "Title", "link": "https://example.com", "text_source": "snippet", "fetch_ms": 1}, "Title")
    with patch("contentfirewall.sentiment.analyze", side_effect=benchmark.sentiment.OllamaError("offline")), \
         patch("contentfirewall.gemini.analyze") as gemini:
        report = benchmark.benchmark_provider("ollama", "model", "http://localhost", None, [article])
    gemini.assert_not_called()
    assert report["failed"] == 1
    assert report["median_ms"] is None
    assert report["results"][0]["error"] == "offline"


def test_partial_failures_return_nonzero_and_preserve_successes(tmp_path):
    entry = feed.Entry("Title", "https://example.com/article", "", "", "")
    output = tmp_path / "benchmark.json"
    analysis = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason"}
    with patch("contentfirewall.feed.fetch_entries", return_value=[entry]), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch("contentfirewall.sentiment.analyze", side_effect=benchmark.sentiment.OllamaError("offline")), \
         patch("contentfirewall.gemini.analyze", return_value=analysis), \
         patch("contentfirewall.openai_provider.analyze", return_value=analysis):
        assert benchmark.main(["--limit", "1", "--out", str(output)]) == 1
    reports = json.loads(output.read_text(encoding="utf-8"))["providers"]
    assert [report["failed"] for report in reports] == [1, 0, 0]
    assert all(report["results"][0]["text_source"] == "snippet" for report in reports)


def test_default_output_saves_each_run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    entry = feed.Entry("Title", "https://example.com/article", "", "", "")
    analysis = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason"}
    with patch("contentfirewall.feed.fetch_entries", return_value=[entry]), \
         patch("contentfirewall.extract.fetch_article", return_value=Article("article")), \
         patch("contentfirewall.sentiment.analyze", return_value=analysis), \
         patch("contentfirewall.gemini.analyze", return_value=analysis), \
         patch("contentfirewall.openai_provider.analyze", return_value=analysis):
        assert benchmark.main(["--limit", "1"]) == 0
        assert benchmark.main(["--limit", "1"]) == 0
    files = list(tmp_path.glob("benchmark-results-*.json"))
    assert len(files) == 2
    assert all(len(json.loads(path.read_text(encoding="utf-8"))["providers"]) == 3 for path in files)


def test_timing_statistics_exclude_failed_requests():
    articles = [({"title": str(index), "link": str(index), "text_source": "article", "fetch_ms": 1}, "text") for index in range(3)]
    fake_results = [
        {"llm_ms": 100, "error": None},
        {"llm_ms": 200, "error": None},
        {"llm_ms": 9999, "error": "failed"},
    ]
    with patch("contentfirewall.benchmark._analyze", side_effect=fake_results):
        report = benchmark.benchmark_provider("ollama", "model", "http://localhost", None, articles)
    assert report["succeeded"] == 2
    assert report["failed"] == 1
    assert report["mean_ms"] == 150
    assert report["median_ms"] == 150
    assert report["p95_ms"] == 200