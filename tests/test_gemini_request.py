import json
from threading import Event, Lock, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from contentfirewall import gemini

pytest.importorskip("google.genai")
pytest.importorskip("dotenv")


def test_standard_request_includes_filter_and_schema(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    client = MagicMock()
    client.models.generate_content.return_value = SimpleNamespace(text=json.dumps({
        "sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason", "matches": False,
    }))
    with patch("google.genai.Client") as factory:
        factory.return_value.__enter__.return_value = client
        result = gemini.analyze("article", hint="filter")
    assert result["matches"] is False
    request = client.models.generate_content.call_args.kwargs
    assert "filter" in request["contents"]
    assert "matches" in request["config"]["response_json_schema"]["required"]


def test_standard_request_redacts_key(monkeypatch, tmp_path):
    from google.genai import errors

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "secret-key")
    client = MagicMock()
    client.models.generate_content.side_effect = errors.ClientError(
        429, {"error": {"message": "Quota exceeded for secret-key", "status": "RESOURCE_EXHAUSTED"}}
    )
    with patch("google.genai.Client") as factory:
        factory.return_value.__enter__.return_value = client
        with pytest.raises(gemini.GeminiError) as error:
            gemini.analyze("article")
    assert "HTTP 429" in str(error.value)
    assert "secret-key" not in str(error.value)


def test_pipeline_streams_completed_request_before_slow_request():
    from contentfirewall import feed
    from contentfirewall.pipeline import analyze_feed

    slow_started = Event()
    release_slow = Event()
    entries = [feed.Entry(name, f"https://example.com/{name}", "", "", "") for name in ("slow", "fast")]

    def analyze(text, model, hint):
        if text.startswith("slow"):
            slow_started.set()
            assert release_slow.wait(5)
        else:
            assert slow_started.wait(5)
        return {"sentiment": "neutral", "score": 0, "summary": text, "rationale": "reason"}

    with patch("contentfirewall.feed.fetch_entries", return_value=entries), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch("contentfirewall.gemini.analyze", side_effect=analyze):
        results = analyze_feed(provider="gemini")
        try:
            assert next(results)["title"] == "fast"
        finally:
            release_slow.set()
        assert next(results)["title"] == "slow"


@pytest.mark.parametrize("provider", ["gemini", "openai"])
def test_pipeline_limits_concurrent_cloud_requests(provider):
    from contentfirewall import feed
    from contentfirewall.pipeline import GEMINI_WORKERS, analyze_feed

    entries = [feed.Entry(str(index), f"https://example.com/{index}", "", "", "") for index in range(8)]
    release = Event()
    saturated = Event()
    lock = Lock()
    active = 0
    maximum = 0
    results = []

    def analyze(text, model, hint):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
            if active == GEMINI_WORKERS:
                saturated.set()
        try:
            assert release.wait(5)
            return {"sentiment": "neutral", "score": 0, "summary": text, "rationale": "reason"}
        finally:
            with lock:
                active -= 1

    with patch("contentfirewall.feed.fetch_entries", return_value=entries), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch(f"contentfirewall.{ 'gemini' if provider == 'gemini' else 'openai_provider' }.analyze", side_effect=analyze):
        thread = Thread(target=lambda: results.extend(analyze_feed(provider=provider)))
        thread.start()
        try:
            assert saturated.wait(5)
        finally:
            release.set()
            thread.join(10)
    assert not thread.is_alive()
    assert maximum == GEMINI_WORKERS
    assert len(results) == len(entries)