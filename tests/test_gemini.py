import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from contentfirewall import gemini

pytest.importorskip("google.genai")
pytest.importorskip("dotenv")

ANALYSIS = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason"}


def test_request_requires_key(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(gemini.GeminiError, match="GEMINI_API_KEY"):
        gemini.analyze("one")


@pytest.mark.parametrize("file_key, environment_key, expected", [
    ("file-key", "environment-key", "file-key"),
    ("", "environment-key", "environment-key"),
])
def test_request_reads_key(monkeypatch, tmp_path, file_key, environment_key, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", environment_key)
    (tmp_path / ".env").write_text(f'GEMINI_API_KEY="{file_key}"\n', encoding="utf-8")
    client = MagicMock()
    client.models.generate_content.return_value = SimpleNamespace(text=json.dumps(ANALYSIS))
    with patch("google.genai.Client") as factory:
        factory.return_value.__enter__.return_value = client
        gemini.analyze("one")
    factory.assert_called_once_with(api_key=expected, http_options={"timeout": 60000})


@pytest.mark.parametrize("response", ["invalid", "[]", '{"sentiment":"positive"}'])
def test_invalid_response_is_an_error(monkeypatch, tmp_path, response):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    client = MagicMock()
    client.models.generate_content.return_value = SimpleNamespace(text=response)
    with patch("google.genai.Client") as factory:
        factory.return_value.__enter__.return_value = client
        with pytest.raises(gemini.GeminiError, match="Unexpected Gemini response"):
            gemini.analyze("one")


def test_pipeline_reports_individual_errors():
    from contentfirewall import feed
    from contentfirewall.pipeline import analyze_feed

    entries = [feed.Entry("Title", "https://example.com", "", "", "")]
    with patch("contentfirewall.feed.fetch_entries", return_value=entries), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch("contentfirewall.gemini.analyze", side_effect=gemini.GeminiError("request failed")):
        result = list(analyze_feed(provider="gemini"))[0]
    assert result["error"] == "request failed"
    assert result["llm_ms"] >= 0


def test_web_passes_configured_provider():
    from fastapi.testclient import TestClient
    from contentfirewall.web import create_app

    with patch("contentfirewall.web.analyze_feed", return_value=iter([])) as pipeline:
        response = TestClient(create_app(model="gemini-test", provider="gemini")).get("/api/articles")
    assert response.status_code == 200
    assert pipeline.call_args.kwargs["provider"] == "gemini"
    assert pipeline.call_args.args[2] == "gemini-test"


def test_pipeline_uses_gemini_default_model():
    from contentfirewall import feed
    from contentfirewall.pipeline import analyze_feed

    entries = [feed.Entry("Title", "https://example.com", "", "", "")]
    with patch("contentfirewall.feed.fetch_entries", return_value=entries), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch("contentfirewall.gemini.analyze", return_value=ANALYSIS) as request:
        list(analyze_feed(provider="gemini"))
    assert request.call_args.args[1] == gemini.DEFAULT_MODEL


def test_changing_filter_reuses_article_but_reanalyzes(tmp_path):
    from contentfirewall import feed
    from contentfirewall.cache import ArticleCache
    from contentfirewall.extract import Article
    from contentfirewall.pipeline import analyze_feed

    cache = ArticleCache(tmp_path / "articles.sqlite3")
    entries = [feed.Entry("Title", "https://example.com", "", "", "")]
    with patch("contentfirewall.feed.fetch_entries", return_value=entries), \
         patch("contentfirewall.extract.fetch_article", return_value=Article("article")) as fetch, \
         patch("contentfirewall.gemini.analyze", side_effect=[{**ANALYSIS, "matches": True}, {**ANALYSIS, "matches": False}]) as request:
        first = list(analyze_feed(provider="gemini", hint="first", cache=cache))[0]
        second = list(analyze_feed(provider="gemini", hint="second", cache=cache))[0]
    fetch.assert_called_once()
    assert [call.args[2] for call in request.call_args_list] == ["first", "second"]
    assert first["matches"] is True and second["matches"] is False