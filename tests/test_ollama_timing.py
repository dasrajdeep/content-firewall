import json
from unittest.mock import MagicMock, patch

import pytest

from contentfirewall import sentiment


@pytest.mark.parametrize("load_ns, expected_ms", [(1_234_567_890, 1234.568), (0, 0), (None, None), ("bad", None), (True, None)])
def test_analyze_with_timing_reads_ollama_load_duration(load_ns, expected_ms):
    analysis = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason", "matches": True}
    response = MagicMock(status_code=200, ok=True)
    response.json.return_value = {"message": {"content": json.dumps(analysis)}, "load_duration": load_ns}
    with patch("requests.post", return_value=response) as post:
        result, load_ms = sentiment.analyze_with_timing("article", "model", "http://ollama", "filter")
    assert load_ms == expected_ms
    assert result["summary"] == "summary"
    assert post.call_args.kwargs["json"]["model"] == "model"
    assert "filter" in post.call_args.kwargs["json"]["messages"][0]["content"]


@pytest.mark.parametrize("think", [None, False])
def test_thinking_is_optional_in_ollama_payload(think):
    analysis = {"sentiment": "neutral", "score": 0, "summary": "summary", "rationale": "reason"}
    response = MagicMock(status_code=200, ok=True)
    response.json.return_value = {"message": {"content": json.dumps(analysis)}}
    with patch("requests.post", return_value=response) as post:
        sentiment.analyze("article", think=think)
    payload = post.call_args.kwargs["json"]
    if think is None:
        assert "think" not in payload
    else:
        assert payload["think"] is False