"""OpenAI Decisions API (gpt-6-luna) client for fast alert triage and scoring."""

from __future__ import annotations

import os
from typing import Any

import requests

from . import openai_provider
from .cloud_config import get_cloud_config

DECISIONS_URL = "https://api.openai.com/v1/decisions"
DEFAULT_DECISION_MODEL = "gpt-6-luna"
DEFAULT_PUSH_THRESHOLD = 0.75
DEFAULT_INBOX_THRESHOLD = 0.55
MAX_INPUT_CHARS = 6000


class DecisionError(RuntimeError):
    pass


def _resolve_openai_api_key(api_key: str | None = None) -> str:
    if api_key:
        return api_key
    env_key = os.environ.get("OPENAI_API_KEY")
    if env_key:
        return env_key
    try:
        from dotenv import dotenv_values

        file_key = dotenv_values(".env").get("OPENAI_API_KEY")
        if file_key:
            return file_key
    except Exception:
        pass
    raise DecisionError("OPENAI_API_KEY is not configured for OpenAI Decisions API.")


def build_decision_request(
    text: str,
    alert_prompt: str,
    *,
    model: str = DEFAULT_DECISION_MODEL,
) -> dict[str, Any]:
    """Build a POST /v1/decisions payload evaluating match, sentiment, and urgency."""
    return {
        "model": model,
        "input": text[:MAX_INPUT_CHARS],
        "questions": [
            {
                "type": "predicate",
                "name": "matches_alert",
                "instructions": (
                    f"Does this news article clearly match the user's alert criteria: "
                    f"{alert_prompt.strip()}?"
                ),
            },
            {
                "type": "choice",
                "name": "sentiment",
                "instructions": "What is the overall sentiment of this news article?",
                "choices": [
                    {"value": "positive", "description": "Favorable, constructive, or optimistic developments"},
                    {"value": "neutral", "description": "Factual, balanced, or procedural reporting"},
                    {"value": "negative", "description": "Adverse, alarming, or critical developments"},
                ],
            },
            {
                "type": "score",
                "name": "urgency",
                "instructions": (
                    f"How urgent or impactful is this article for someone monitoring: "
                    f"{alert_prompt.strip()}?"
                ),
                "levels": [
                    {"label": "low", "description": "Routine procedural notice or minor update"},
                    {"label": "medium", "description": "Notable policy update or meaningful development"},
                    {"label": "high", "description": "Major breaking action, executive order, or immediate impact"},
                ],
            },
        ],
    }


def _parse_decision_response(body: dict[str, Any], default_model: str) -> dict[str, Any]:
    answers = body.get("answers")
    if not isinstance(answers, list):
        raise DecisionError("Decisions API response missing 'answers' list")

    by_name = {
        str(ans.get("name")): ans
        for ans in answers
        if isinstance(ans, dict) and ans.get("name")
    }

    match_ans = by_name.get("matches_alert")
    if not match_ans or not isinstance(match_ans.get("probability"), (int, float)):
        raise DecisionError("Decisions API response missing valid 'matches_alert' probability")
    match_prob = max(0.0, min(1.0, float(match_ans["probability"])))

    sentiment_label = "neutral"
    sentiment_score = 0.0
    sent_ans = by_name.get("sentiment")
    if isinstance(sent_ans, dict):
        raw_choice = sent_ans.get("choice") or sent_ans.get("selected")
        if raw_choice in ("positive", "neutral", "negative"):
            sentiment_label = raw_choice
        probs = sent_ans.get("probabilities")
        if isinstance(probs, list):
            prob_map = {
                str(item.get("value")): float(item.get("probability", 0.0))
                for item in probs
                if isinstance(item, dict) and "value" in item
            }
            sentiment_score = round(
                max(-1.0, min(1.0, prob_map.get("positive", 0.0) - prob_map.get("negative", 0.0))),
                3,
            )

    urgency_label = "medium"
    urgency_score = 1.0
    urg_ans = by_name.get("urgency")
    if isinstance(urg_ans, dict):
        if isinstance(urg_ans.get("score"), (int, float)):
            urgency_score = round(float(urg_ans["score"]), 3)
        urg_probs = urg_ans.get("probabilities")
        if isinstance(urg_probs, list) and urg_probs:
            best = max(
                (item for item in urg_probs if isinstance(item, dict)),
                key=lambda item: float(item.get("probability", 0.0)),
                default=None,
            )
            if best and best.get("label") in ("low", "medium", "high"):
                urgency_label = str(best["label"])
        elif urgency_score >= 1.5:
            urgency_label = "high"
        elif urgency_score < 0.7:
            urgency_label = "low"

    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return {
        "matchProbability": round(match_prob, 4),
        "sentiment": sentiment_label,
        "score": sentiment_score,
        "urgency": urgency_label,
        "urgencyScore": urgency_score,
        "decisionModel": str(body.get("model") or default_model),
        "inputTokens": usage.get("input_tokens"),
    }


def evaluate_article_decision(
    text: str,
    alert_prompt: str,
    *,
    model: str | None = None,
    api_key: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Evaluate an article against an alert prompt using OpenAI's Decisions API."""
    resolved_model = model or get_cloud_config("ALERT_DECISION_MODEL") or DEFAULT_DECISION_MODEL
    key = _resolve_openai_api_key(api_key)
    payload = build_decision_request(text, alert_prompt, model=resolved_model)

    try:
        resp = requests.post(
            DECISIONS_URL,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
    except Exception as exc:
        raise DecisionError(f"Decisions API request failed: {type(exc).__name__}") from exc

    if resp.status_code != 200:
        msg = resp.text[:400].replace(key, "[redacted]")
        raise DecisionError(f"Decisions API returned HTTP {resp.status_code}: {msg}")

    try:
        body = resp.json()
    except Exception as exc:
        raise DecisionError("Decisions API returned invalid JSON") from exc

    return _parse_decision_response(body, resolved_model)


MAX_USERS_PER_DECISION_BATCH = 190


def build_batched_decision_request(
    text: str,
    user_prompts: list[tuple[str, str]],
    *,
    model: str = DEFAULT_DECISION_MODEL,
) -> dict[str, Any]:
    """Build one POST /v1/decisions payload evaluating a single article against many user prompts."""
    questions: list[dict[str, Any]] = [
        {
            "type": "choice",
            "name": "sentiment",
            "instructions": "What is the overall sentiment of this news article?",
            "choices": [
                {"value": "positive", "description": "Favorable, constructive, or optimistic developments"},
                {"value": "neutral", "description": "Factual, balanced, or procedural reporting"},
                {"value": "negative", "description": "Adverse, alarming, or critical developments"},
            ],
        }
    ]
    for idx, (_, prompt) in enumerate(user_prompts[:MAX_USERS_PER_DECISION_BATCH]):
        clean_prompt = prompt.strip()
        questions.append(
            {
                "type": "predicate",
                "name": f"match_{idx}",
                "instructions": (
                    f"Does this news article clearly match the user's filtering rule criteria: {clean_prompt}?"
                ),
            }
        )
        questions.append(
            {
                "type": "score",
                "name": f"urgency_{idx}",
                "instructions": (
                    f"How urgent or impactful is this article for someone tracking: {clean_prompt}?"
                ),
                "levels": [
                    {"label": "low", "description": "Routine procedural notice or minor update"},
                    {"label": "medium", "description": "Notable policy update or meaningful development"},
                    {"label": "high", "description": "Major breaking action, executive order, or immediate impact"},
                ],
            }
        )
    return {
        "model": model,
        "input": text[:MAX_INPUT_CHARS],
        "questions": questions,
    }


def _parse_urgency_answer(urg_ans: Any) -> tuple[str, float]:
    urgency_label = "medium"
    urgency_score = 1.0
    if isinstance(urg_ans, dict):
        if isinstance(urg_ans.get("score"), (int, float)):
            urgency_score = round(float(urg_ans["score"]), 3)
        urg_probs = urg_ans.get("probabilities")
        if isinstance(urg_probs, list) and urg_probs:
            best = max(
                (item for item in urg_probs if isinstance(item, dict)),
                key=lambda item: float(item.get("probability", 0.0)),
                default=None,
            )
            if best and best.get("label") in ("low", "medium", "high"):
                urgency_label = str(best["label"])
        elif urgency_score >= 1.5:
            urgency_label = "high"
        elif urgency_score < 0.7:
            urgency_label = "low"
    return urgency_label, urgency_score


def evaluate_article_for_rules(
    text: str,
    rule_prompts: list[tuple[str, str]],
    *,
    model: str | None = None,
    api_key: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Evaluate one article against multiple keyed ACL rule prompts in batched Decisions API calls.

    Each item in rule_prompts is `(key, prompt_text)` (e.g., `("user1:rule_abc", "...")`).
    """
    res = evaluate_article_for_users(
        text,
        rule_prompts,
        model=model,
        api_key=api_key,
        timeout=timeout,
    )
    return {
        "sentiment": res["sentiment"],
        "score": res["score"],
        "decisionModel": res["decisionModel"],
        "rules": res["users"],
    }


def evaluate_article_for_users(
    text: str,
    user_prompts: list[tuple[str, str]],
    *,
    model: str | None = None,
    api_key: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Evaluate one article for multiple users in batched gpt-6-luna Decisions API calls."""
    if not user_prompts:
        return {"sentiment": "neutral", "score": 0.0, "decisionModel": model or DEFAULT_DECISION_MODEL, "users": {}}

    resolved_model = model or get_cloud_config("ALERT_DECISION_MODEL") or DEFAULT_DECISION_MODEL
    key = _resolve_openai_api_key(api_key)

    sentiment_label = "neutral"
    sentiment_score = 0.0
    decision_model = resolved_model
    per_user: dict[str, dict[str, Any]] = {}

    for start in range(0, len(user_prompts), MAX_USERS_PER_DECISION_BATCH):
        chunk = user_prompts[start : start + MAX_USERS_PER_DECISION_BATCH]
        payload = build_batched_decision_request(text, chunk, model=resolved_model)
        try:
            resp = requests.post(
                DECISIONS_URL,
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=timeout,
            )
        except Exception as exc:
            raise DecisionError(f"Decisions API batch request failed: {type(exc).__name__}") from exc

        if resp.status_code != 200:
            msg = resp.text[:400].replace(key, "[redacted]")
            raise DecisionError(f"Decisions API returned HTTP {resp.status_code}: {msg}")

        try:
            body = resp.json()
        except Exception as exc:
            raise DecisionError("Decisions API returned invalid JSON") from exc

        answers = body.get("answers")
        if not isinstance(answers, list):
            raise DecisionError("Decisions API response missing 'answers' list")

        decision_model = str(body.get("model") or resolved_model)
        by_name = {
            str(ans.get("name")): ans
            for ans in answers
            if isinstance(ans, dict) and ans.get("name")
        }

        sent_ans = by_name.get("sentiment")
        if isinstance(sent_ans, dict):
            raw_choice = sent_ans.get("choice") or sent_ans.get("selected")
            if raw_choice in ("positive", "neutral", "negative"):
                sentiment_label = raw_choice
            probs = sent_ans.get("probabilities")
            if isinstance(probs, list):
                prob_map = {
                    str(item.get("value")): float(item.get("probability", 0.0))
                    for item in probs
                    if isinstance(item, dict) and "value" in item
                }
                sentiment_score = round(
                    max(-1.0, min(1.0, prob_map.get("positive", 0.0) - prob_map.get("negative", 0.0))),
                    3,
                )

        for idx, (uid, _) in enumerate(chunk):
            match_ans = by_name.get(f"match_{idx}")
            if not match_ans or not isinstance(match_ans.get("probability"), (int, float)):
                continue
            prob = round(max(0.0, min(1.0, float(match_ans["probability"]))), 4)
            urg_label, urg_score = _parse_urgency_answer(by_name.get(f"urgency_{idx}"))
            per_user[uid] = {
                "matchProbability": prob,
                "urgency": urg_label,
                "urgencyScore": urg_score,
            }

    return {
        "sentiment": sentiment_label,
        "score": sentiment_score,
        "decisionModel": decision_model,
        "users": per_user,
    }


def summarize_alert_match(
    text: str,
    title: str,
    alert_prompt: str,
    *,
    model: str | None = None,
    api_key: str | None = None,
    timeout: float = 30.0,
) -> str | None:
    """Generate a concise 1-2 sentence alert summary ONLY for articles that matched."""
    try:
        from openai import OpenAI

        key = _resolve_openai_api_key(api_key)
        resolved_model = model or openai_provider.DEFAULT_MODEL
        prompt = (
            "Write a concise 1-2 sentence notification summary of this news article "
            f"highlighting what matters for someone tracking: {alert_prompt.strip()}.\n"
            "Return plain text only (no markdown, max 240 characters).\n\n"
            f"Title: {title}\n\n"
            f"Article:\n{text[:4000]}"
        )
        with OpenAI(api_key=key, timeout=timeout, max_retries=0) as client:
            response = client.responses.create(
                model=resolved_model,
                input=prompt,
                store=False,
            )
        summary = (response.output_text or "").strip()
        return summary[:400] if summary else None
    except Exception:
        return None
