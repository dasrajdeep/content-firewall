from unittest.mock import MagicMock, patch

import pytest

from contentfirewall import decisions


def test_build_decision_request_contains_predicate_choice_and_score():
    req = decisions.build_decision_request("Article text", "executive orders on AI")
    assert req["model"] == "gpt-6-luna"
    assert req["input"] == "Article text"
    q_by_name = {q["name"]: q for q in req["questions"]}
    assert q_by_name["matches_alert"]["type"] == "predicate"
    assert "executive orders on AI" in q_by_name["matches_alert"]["instructions"]
    assert q_by_name["sentiment"]["type"] == "choice"
    assert [c["value"] for c in q_by_name["sentiment"]["choices"]] == ["positive", "neutral", "negative"]
    assert q_by_name["urgency"]["type"] == "score"
    assert [lvl["label"] for lvl in q_by_name["urgency"]["levels"]] == ["low", "medium", "high"]


def test_evaluate_article_decision_parses_live_schema():
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "model": "gpt-6-luna",
        "answers": [
            {"type": "predicate", "name": "matches_alert", "probability": 0.92},
            {
                "type": "choice",
                "name": "sentiment",
                "choice": "neutral",
                "probabilities": [
                    {"value": "positive", "probability": 0.25},
                    {"value": "neutral", "probability": 0.70},
                    {"value": "negative", "probability": 0.05},
                ],
                "confidence": 0.7,
            },
            {
                "type": "score",
                "name": "urgency",
                "score": 1.82,
                "probabilities": [
                    {"value": 0, "label": "low", "probability": 0.02},
                    {"value": 1, "label": "medium", "probability": 0.14},
                    {"value": 2, "label": "high", "probability": 0.84},
                ],
                "confidence": 0.73,
            },
        ],
        "usage": {"input_tokens": 412, "output_tokens": 0, "total_tokens": 412},
    }

    with patch("contentfirewall.decisions.requests.post", return_value=fake_resp) as mock_post:
        res = decisions.evaluate_article_decision(
            "White House Executive Order on AI safety",
            "AI executive orders",
            api_key="sk-test-secret",
        )

    assert res["matchProbability"] == 0.92
    assert res["sentiment"] == "neutral"
    assert res["score"] == 0.2  # 0.25 - 0.05
    assert res["urgency"] == "high"
    assert res["urgencyScore"] == 1.82
    assert res["decisionModel"] == "gpt-6-luna"
    assert res["inputTokens"] == 412
    assert mock_post.call_args.args[0] == "https://api.openai.com/v1/decisions"


def test_evaluate_article_decision_redacts_api_key_on_http_error():
    fake_resp = MagicMock()
    fake_resp.status_code = 401
    fake_resp.text = "Invalid key sk-super-secret"

    with patch("contentfirewall.decisions.requests.post", return_value=fake_resp):
        with pytest.raises(decisions.DecisionError) as exc_info:
            decisions.evaluate_article_decision("text", "prompt", api_key="sk-super-secret")

    assert "sk-super-secret" not in str(exc_info.value)
    assert "401" in str(exc_info.value)
