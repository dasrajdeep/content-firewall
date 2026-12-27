import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from contentfirewall import openai_provider

pytest.importorskip("openai")
pytest.importorskip("dotenv")

ANALYSIS = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason"}


def test_structured_request_with_filter(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = MagicMock()
    client.responses.create.return_value = SimpleNamespace(status="completed", output_text=json.dumps({**ANALYSIS, "matches": False}))
    with patch("openai.OpenAI") as factory:
        factory.return_value.__enter__.return_value = client
        result = openai_provider.analyze("article", hint="filter")
    assert result["matches"] is False
    request = client.responses.create.call_args.kwargs
    assert "filter" in request["input"]
    assert request["store"] is False
    assert request["text"]["format"]["schema"]["additionalProperties"] is False
    assert "matches" in request["text"]["format"]["schema"]["required"]


def test_requires_key(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(openai_provider.OpenAIError, match="OPENAI_API_KEY"):
        openai_provider.analyze("article")


def test_incomplete_response_is_an_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = MagicMock()
    client.responses.create.return_value = SimpleNamespace(status="incomplete", output_text="")
    with patch("openai.OpenAI") as factory:
        factory.return_value.__enter__.return_value = client
        with pytest.raises(openai_provider.OpenAIError, match="did not complete"):
            openai_provider.analyze("article")


def test_dotenv_key_takes_precedence(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "environment-key")
    (tmp_path / ".env").write_text('OPENAI_API_KEY="file-key"\n', encoding="utf-8")
    client = MagicMock()
    client.responses.create.return_value = SimpleNamespace(status="completed", output_text=json.dumps(ANALYSIS))
    with patch("openai.OpenAI") as factory:
        factory.return_value.__enter__.return_value = client
        openai_provider.analyze("article")
    factory.assert_called_once_with(api_key="file-key", timeout=60.0, max_retries=0)


@pytest.mark.parametrize("output", ["", "not json", "[]", '{"sentiment":"positive"}'])
def test_missing_or_invalid_output(monkeypatch, tmp_path, output):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    client = MagicMock()
    client.responses.create.return_value = SimpleNamespace(status="completed", output_text=output)
    with patch("openai.OpenAI") as factory:
        factory.return_value.__enter__.return_value = client
        with pytest.raises(openai_provider.OpenAIError):
            openai_provider.analyze("article")


def test_api_error_redacts_key(monkeypatch, tmp_path):
    import httpx
    from openai import APIStatusError

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "secret-key")
    response = httpx.Response(429, request=httpx.Request("POST", "https://example.com"))
    client = MagicMock()
    client.responses.create.side_effect = APIStatusError("Quota exceeded for secret-key", response=response, body=None)
    with patch("openai.OpenAI") as factory:
        factory.return_value.__enter__.return_value = client
        with pytest.raises(openai_provider.OpenAIError) as error:
            openai_provider.analyze("article")
    assert "HTTP 429" in str(error.value)
    assert "secret-key" not in str(error.value)


def test_real_sdk_serializes_structured_request(monkeypatch, tmp_path):
    import httpx
    from openai import OpenAI

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    captured = []

    def handle(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "resp_test", "object": "response", "created_at": 0,
            "model": "gpt-4o-mini", "status": "completed",
            "output": [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(ANALYSIS), "annotations": []}]}],
        })

    client = OpenAI(api_key="test-key", http_client=httpx.Client(transport=httpx.MockTransport(handle)))
    with patch("openai.OpenAI", return_value=client):
        result = openai_provider.analyze("article")
    assert result == ANALYSIS
    assert captured[0]["model"] == "gpt-4o-mini"
    assert captured[0]["store"] is False
    assert captured[0]["text"]["format"]["strict"] is True


def test_provider_selection_does_not_probe_ollama():
    from contentfirewall.pipeline import select_provider

    with patch("contentfirewall.sentiment.service_available") as probe:
        assert select_provider("openai", None, "http://ollama") == ("openai", openai_provider.DEFAULT_MODEL)
    probe.assert_not_called()


def test_server_routes_openai_provider():
    from fastapi.testclient import TestClient
    from contentfirewall.web import create_app

    with patch("contentfirewall.web.analyze_feed", return_value=iter([])) as pipeline:
        response = TestClient(create_app(provider="openai")).get("/api/articles")
    assert response.status_code == 200
    assert pipeline.call_args.kwargs["provider"] == "openai"
    assert pipeline.call_args.args[2] == openai_provider.DEFAULT_MODEL


def test_cli_routes_openai_provider(tmp_path):
    from contentfirewall.cli import main

    with patch("contentfirewall.cli.analyze_feed", return_value=iter([])) as pipeline:
        assert main(["--provider", "openai", "--out", str(tmp_path / "results.json")]) == 0
    assert pipeline.call_args.kwargs["provider"] == "openai"
    assert pipeline.call_args.args[2] == openai_provider.DEFAULT_MODEL


def test_openai_streams_concurrent_results_and_isolates_errors():
    from contentfirewall import feed
    from contentfirewall.pipeline import analyze_feed

    entries = [feed.Entry(name, f"https://example.com/{name}", "", "", "") for name in ("slow", "fast")]
    slow_started = Event()
    release_slow = Event()

    def analyze(text, model, hint):
        if text.startswith("slow"):
            slow_started.set()
            assert release_slow.wait(5)
            return ANALYSIS
        assert slow_started.wait(5)
        raise openai_provider.OpenAIError("request failed")

    with patch("contentfirewall.feed.fetch_entries", return_value=entries), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch("contentfirewall.openai_provider.analyze", side_effect=analyze):
        results = analyze_feed(provider="openai", hint="filter")
        try:
            first = next(results)
            assert first["title"] == "fast" and first["error"] == "request failed"
        finally:
            release_slow.set()
        assert next(results)["title"] == "slow"


def test_changing_filter_reuses_content_but_calls_openai_again(tmp_path):
    from contentfirewall import feed
    from contentfirewall.cache import ArticleCache
    from contentfirewall.extract import Article
    from contentfirewall.pipeline import analyze_feed

    cache = ArticleCache(tmp_path / "articles.sqlite3")
    entries = [feed.Entry("Title", "https://example.com", "", "", "")]
    with patch("contentfirewall.feed.fetch_entries", return_value=entries), \
         patch("contentfirewall.extract.fetch_article", return_value=Article("article")) as fetch, \
         patch("contentfirewall.openai_provider.analyze", side_effect=[{**ANALYSIS, "matches": True}, {**ANALYSIS, "matches": False}]) as request:
        first = list(analyze_feed(provider="openai", hint="first", cache=cache))[0]
        second = list(analyze_feed(provider="openai", hint="second", cache=cache))[0]
    fetch.assert_called_once()
    assert [call.args[2] for call in request.call_args_list] == ["first", "second"]
    assert first["matches"] is True and second["matches"] is False