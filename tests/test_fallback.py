from unittest.mock import MagicMock, patch

import pytest
import requests
from fastapi.testclient import TestClient

from contentfirewall import feed, gemini, sentiment
from contentfirewall.pipeline import analyze_feed, select_provider
from contentfirewall.web import create_app

ANALYSIS = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason"}


def entries(count):
    return [feed.Entry(f"Title {index}", f"https://example.com/{index}", "", "", "") for index in range(count)]


def test_service_probe_uses_tags_endpoint():
    with patch("requests.get", return_value=MagicMock(ok=True)) as request:
        assert sentiment.service_available("http://ollama:11434/")
    request.assert_called_once_with("http://ollama:11434/api/tags", timeout=3)


@pytest.mark.parametrize("result", [requests.Timeout(), MagicMock(ok=False)])
def test_service_probe_failure(result):
    with patch("requests.get") as request:
        if isinstance(result, Exception):
            request.side_effect = result
        else:
            request.return_value = result
        assert not sentiment.service_available()


def test_available_service_uses_ollama():
    with patch("contentfirewall.feed.fetch_entries", return_value=entries(1)), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch("contentfirewall.sentiment.analyze", return_value=ANALYSIS) as ollama, \
         patch("contentfirewall.gemini.analyze") as batch:
        result = list(analyze_feed())[0]
    ollama.assert_called_once()
    batch.assert_not_called()
    assert result["sentiment"] == "neutral"


def test_unavailable_service_selects_gemini_at_startup():
    with patch("contentfirewall.sentiment.service_available", return_value=False) as probe:
        provider, model = select_provider("ollama", "local-model", "http://ollama")
    probe.assert_called_once_with("http://ollama")
    assert (provider, model) == ("gemini", gemini.DEFAULT_MODEL)


def test_explicit_gemini_skips_ollama_probe():
    with patch("contentfirewall.sentiment.service_available") as probe:
        provider, model = select_provider("gemini", "custom-gemini", "http://ollama")
    probe.assert_not_called()
    assert (provider, model) == ("gemini", "custom-gemini")


@pytest.mark.parametrize("available, expected", [(True, "ollama"), (False, "gemini")])
def test_server_selects_provider_once_for_multiple_requests(available, expected):
    with patch("contentfirewall.sentiment.service_available", side_effect=[available, not available]) as probe, \
         patch("contentfirewall.web.analyze_feed", side_effect=lambda *args, **kwargs: iter([])) as pipeline:
        app = create_app()
        with TestClient(app) as client:
            assert client.get("/api/articles").status_code == 200
            assert client.get("/api/articles?offset=10").status_code == 200
    probe.assert_called_once()
    assert [call.kwargs["provider"] for call in pipeline.call_args_list] == [expected, expected]


def test_cli_selects_provider_once_before_analysis(tmp_path):
    from contentfirewall.cli import main

    with patch("contentfirewall.sentiment.service_available", return_value=False) as probe, \
         patch("contentfirewall.cli.analyze_feed", return_value=iter([])) as pipeline:
        assert main(["--out", str(tmp_path / "results.json")]) == 0
    probe.assert_called_once()
    assert pipeline.call_args.kwargs["provider"] == "gemini"
    assert pipeline.call_args.args[2] == gemini.DEFAULT_MODEL


def test_cli_server_probes_only_once():
    from contentfirewall.cli import main

    with patch("contentfirewall.sentiment.service_available", return_value=True) as probe, \
         patch("uvicorn.run") as run:
        assert main(["serve"]) == 0
    probe.assert_called_once()
    run.assert_called_once()


def test_ollama_outage_mid_request_does_not_change_provider():
    with patch("contentfirewall.feed.fetch_entries", return_value=entries(3)), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch("contentfirewall.sentiment.analyze", side_effect=[ANALYSIS, sentiment.OllamaUnavailable("offline"), ANALYSIS]) as ollama, \
         patch("contentfirewall.gemini.analyze") as batch:
        results = list(analyze_feed(limit=3))
    assert len(results) == 3
    assert ollama.call_count == 3
    batch.assert_not_called()
    assert results[1]["error"] == "offline"


def test_malformed_ollama_result_does_not_trigger_fallback():
    with patch("contentfirewall.feed.fetch_entries", return_value=entries(1)), \
         patch("contentfirewall.extract.fetch_article", return_value=None), \
         patch("contentfirewall.sentiment.analyze", side_effect=sentiment.OllamaError("invalid reply")), \
         patch("contentfirewall.gemini.analyze") as batch:
        result = list(analyze_feed())[0]
    batch.assert_not_called()
    assert result["error"] == "invalid reply"


@pytest.mark.parametrize("error", [requests.ConnectionError(), requests.Timeout()])
def test_network_failure_marks_ollama_unavailable(error):
    with patch("requests.post", side_effect=error):
        with pytest.raises(sentiment.OllamaUnavailable):
            sentiment.analyze("article")


@pytest.mark.parametrize("status", [404, 500, 503])
def test_server_failure_marks_ollama_unavailable(status):
    response = MagicMock(status_code=status, ok=False, text="error")
    with patch("requests.post", return_value=response):
        with pytest.raises(sentiment.OllamaUnavailable):
            sentiment.analyze("article")


def test_malformed_response_is_not_an_availability_failure():
    response = MagicMock(status_code=200, ok=True)
    response.json.return_value = {"message": {"content": "invalid JSON"}}
    with patch("requests.post", return_value=response):
        with pytest.raises(sentiment.OllamaError) as error:
            sentiment.analyze("article")
    assert not isinstance(error.value, sentiment.OllamaUnavailable)