import json
from unittest.mock import patch

import pytest

from benchmark import benchmark_articles

pytest.importorskip("matplotlib")

ANALYSIS = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason"}


@pytest.fixture(autouse=True)
def mock_warmup():
    with patch("contentfirewall.sentiment.analyze_with_timing", return_value=(ANALYSIS, 1234.5)) as warmup:
        yield warmup


def dataset(tmp_path):
    path = tmp_path / "articles.jsonl"
    path.write_text("\n".join(json.dumps({"title": f"Title {index}", "url": f"https://example.com/{index}",
                                          "text": f"article {index}", "text_source": "article"})
                              for index in range(2)), encoding="utf-8")
    return path


def test_ollama_only_runs_configured_models_and_writes_plot(tmp_path, mock_warmup):
    path = dataset(tmp_path)
    with patch("contentfirewall.sentiment.analyze", return_value=ANALYSIS) as ollama, \
         patch("contentfirewall.gemini.analyze") as gemini, \
         patch("contentfirewall.openai_provider.analyze") as openai:
        status = benchmark_articles.main(["--dataset", str(path), "--results-dir", str(tmp_path),
                                          "--ollama-only", "--ollama-model", "first", "--ollama-model", "second", "--hint", "topic"])
    assert status == 0
    gemini.assert_not_called()
    openai.assert_not_called()
    assert [call.args[1] for call in ollama.call_args_list] == ["first", "first", "second", "second"]
    assert all(call.args[3] == "topic" for call in ollama.call_args_list)
    assert [call.args for call in mock_warmup.call_args_list] == [
        ("article 0", "first", "http://localhost:11434", "topic"),
        ("article 0", "second", "http://localhost:11434", "topic"),
    ]
    report = json.loads(next(tmp_path.glob("article-benchmark-*.json")).read_text(encoding="utf-8"))
    assert [provider["model"] for provider in report["providers"]] == ["first", "second"]
    assert all(provider["warmup"]["load_ms"] == 1234.5 for provider in report["providers"])
    assert all(len(provider["results"]) == 2 for provider in report["providers"])
    assert next(tmp_path.glob("article-benchmark-*.png")).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_all_providers_receive_same_saved_text(tmp_path):
    path = dataset(tmp_path)
    with patch("contentfirewall.sentiment.analyze", return_value=ANALYSIS) as ollama, \
         patch("contentfirewall.gemini.analyze", return_value=ANALYSIS) as gemini, \
         patch("contentfirewall.openai_provider.analyze", return_value=ANALYSIS) as openai:
        assert benchmark_articles.main(["--dataset", str(path), "--results-dir", str(tmp_path), "--limit", "1"]) == 0
    assert ollama.call_args.args[0] == gemini.call_args.args[0] == openai.call_args.args[0] == "article 0"


def test_load_rejects_bad_dataset(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text('{"text": "missing fields"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 1"):
        benchmark_articles.load_articles(path, None)


def test_failure_is_saved_and_plot_is_created(tmp_path):
    from contentfirewall.sentiment import OllamaError

    path = dataset(tmp_path)
    with patch("contentfirewall.sentiment.analyze", side_effect=OllamaError("offline")), \
         patch("contentfirewall.gemini.analyze") as gemini:
        status = benchmark_articles.main(["--dataset", str(path), "--results-dir", str(tmp_path),
                                          "--ollama-only", "--limit", "1"])
    assert status == 1
    gemini.assert_not_called()
    report = json.loads(next(tmp_path.glob("article-benchmark-*.json")).read_text(encoding="utf-8"))
    assert report["providers"][0]["failed"] == 1
    assert report["providers"][0]["results"][0]["error"] == "offline"
    assert next(tmp_path.glob("article-benchmark-*.png")).exists()


def test_warmup_failure_skips_model_suite_and_saves_reason(tmp_path, mock_warmup):
    from contentfirewall.sentiment import OllamaUnavailable

    path = dataset(tmp_path)
    mock_warmup.side_effect = OllamaUnavailable("model not found")
    with patch("contentfirewall.sentiment.analyze") as ollama:
        status = benchmark_articles.main(["--dataset", str(path), "--results-dir", str(tmp_path),
                                          "--ollama-only", "--ollama-model", "missing"])
    assert status == 1
    ollama.assert_not_called()
    report = json.loads(next(tmp_path.glob("article-benchmark-*.json")).read_text(encoding="utf-8"))
    result = report["providers"][0]
    assert result["warmup"]["error"] == "model not found"
    assert result["warmup"]["load_ms"] is None
    assert result["skipped"] == 2
    assert result["results"] == []


def test_cloud_only_never_warms_ollama(tmp_path, mock_warmup):
    path = dataset(tmp_path)
    with patch("contentfirewall.gemini.analyze", return_value=ANALYSIS):
        assert benchmark_articles.main(["--dataset", str(path), "--results-dir", str(tmp_path),
                                        "--provider", "gemini", "--limit", "1"]) == 0
    mock_warmup.assert_not_called()


def test_no_think_applies_to_warmup_and_suite(tmp_path, mock_warmup):
    with patch("contentfirewall.sentiment.analyze", return_value=ANALYSIS) as ollama:
        status = benchmark_articles.main(["--dataset", str(dataset(tmp_path)), "--results-dir", str(tmp_path),
                                          "--ollama-only", "--ollama-model", "model", "--no-think"])
    assert status == 0
    assert mock_warmup.call_args.kwargs == {"think": False}
    assert len(ollama.call_args_list) == 2
    assert all(call.kwargs == {"think": False} for call in ollama.call_args_list)
    report = json.loads(next(tmp_path.glob("article-benchmark-*.json")).read_text(encoding="utf-8"))
    assert report["providers"][0]["think"] is False


def test_no_think_requires_ollama():
    with pytest.raises(SystemExit) as error:
        benchmark_articles.main(["--provider", "gemini", "--no-think"])
    assert error.value.code == 2


def test_each_model_is_warmed_immediately_before_its_suite(tmp_path, mock_warmup):
    events = []
    mock_warmup.side_effect = lambda text, model, url, hint: (events.append(("warmup", model)) or ANALYSIS, 1.0)
    def analyze(text, model, url, hint):
        events.append(("suite", model))
        return ANALYSIS

    with patch("contentfirewall.sentiment.analyze", side_effect=analyze):
        assert benchmark_articles.main(["--dataset", str(dataset(tmp_path)), "--results-dir", str(tmp_path),
                                        "--ollama-only", "--ollama-model", "first", "--ollama-model", "second"]) == 0
    assert events == [("warmup", "first"), ("suite", "first"), ("suite", "first"),
                      ("warmup", "second"), ("suite", "second"), ("suite", "second")]


def test_ollama_only_rejects_provider_override():
    with pytest.raises(SystemExit) as error:
        benchmark_articles.main(["--ollama-only", "--provider", "gemini"])
    assert error.value.code == 2


def test_ollama_config_controls_models(tmp_path):
    path = dataset(tmp_path)
    config = tmp_path / "models.json"
    config.write_text(json.dumps({"models": ["first", "second", "first"]}), encoding="utf-8")
    with patch("contentfirewall.sentiment.analyze", return_value=ANALYSIS) as ollama, \
         patch("contentfirewall.gemini.analyze") as gemini, \
         patch("contentfirewall.openai_provider.analyze") as openai:
        status = benchmark_articles.main(["--dataset", str(path), "--results-dir", str(tmp_path),
                                          "--ollama-only", "--ollama-config", str(config), "--limit", "1"])
    assert status == 0
    assert [call.args[1] for call in ollama.call_args_list] == ["first", "second"]
    gemini.assert_not_called()
    openai.assert_not_called()


def test_command_line_models_override_config(tmp_path):
    path = dataset(tmp_path)
    with patch("contentfirewall.sentiment.analyze", return_value=ANALYSIS) as ollama:
        status = benchmark_articles.main(["--dataset", str(path), "--results-dir", str(tmp_path), "--limit", "1",
                                          "--ollama-only", "--ollama-config", str(tmp_path / "missing.json"),
                                          "--ollama-model", "override"])
    assert status == 0
    assert ollama.call_args.args[1] == "override"


@pytest.mark.parametrize("config", [{}, {"models": []}, {"models": [""]}, {"models": [1]}, []])
def test_invalid_ollama_config_fails_before_requests(tmp_path, config):
    path = dataset(tmp_path)
    config_path = tmp_path / "models.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    with patch("contentfirewall.sentiment.analyze") as ollama, \
         patch("contentfirewall.gemini.analyze") as gemini, \
         patch("contentfirewall.openai_provider.analyze") as openai, \
         pytest.raises(SystemExit) as error:
        benchmark_articles.main(["--dataset", str(path), "--ollama-config", str(config_path)])
    assert error.value.code == 2
    ollama.assert_not_called()
    gemini.assert_not_called()
    openai.assert_not_called()


def test_missing_or_malformed_ollama_config_fails(tmp_path):
    path = dataset(tmp_path)
    config = tmp_path / "models.json"
    for contents in (None, "not json"):
        if contents is not None:
            config.write_text(contents, encoding="utf-8")
        with patch("contentfirewall.sentiment.analyze") as ollama, pytest.raises(SystemExit) as error:
            benchmark_articles.main(["--dataset", str(path), "--ollama-only", "--ollama-config", str(config)])
        assert error.value.code == 2
        ollama.assert_not_called()


def test_cloud_only_does_not_require_ollama_config(tmp_path):
    path = dataset(tmp_path)
    with patch("contentfirewall.gemini.analyze", return_value=ANALYSIS) as gemini, \
         patch("contentfirewall.sentiment.analyze") as ollama:
        status = benchmark_articles.main(["--dataset", str(path), "--results-dir", str(tmp_path),
                                          "--provider", "gemini", "--ollama-config", str(tmp_path / "missing.json"),
                                          "--limit", "1"])
    assert status == 0
    gemini.assert_called_once()
    ollama.assert_not_called()