import json
import os

from . import sentiment

DEFAULT_MODEL = "gpt-4o-mini"


class OpenAIError(RuntimeError):
    pass


def analyze(text: str, model: str = DEFAULT_MODEL, hint: str | None = None) -> dict:
    try:
        from dotenv import dotenv_values
        from openai import APIStatusError, OpenAI
    except ImportError as exc:
        raise OpenAIError("Install the OpenAI dependency with pip install 'contentfirewall[openai]'.") from exc

    settings = dotenv_values(".env")
    api_key = settings.get("OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise OpenAIError("Set OPENAI_API_KEY in the server's .env file to use OpenAI.")

    properties = dict(sentiment.SCHEMA["properties"])
    required = list(sentiment.SCHEMA["required"])
    prompt = sentiment.PROMPT
    if hint:
        properties["matches"] = {"type": "boolean"}
        required.append("matches")
        prompt += sentiment.HINT_PROMPT.format(hint=hint)
    schema = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
    try:
        with OpenAI(api_key=api_key, timeout=60.0, max_retries=0) as client:
            response = client.responses.create(
                model=model,
                input=prompt + text,
                text={"format": {"type": "json_schema", "name": "article_analysis", "strict": True, "schema": schema}},
                store=False,
            )
        if response.status != "completed":
            raise OpenAIError(f"OpenAI response did not complete: {response.status}")
        if not response.output_text:
            raise OpenAIError("OpenAI returned no analysis (the request may have been refused).")
        result = json.loads(response.output_text)
        if (not isinstance(result, dict)
                or result.get("sentiment") not in ("positive", "neutral", "negative")
                or not isinstance(result.get("score"), (int, float))
                or isinstance(result["score"], bool)
                or not -1 <= result["score"] <= 1
                or not isinstance(result.get("summary"), str)
                or not isinstance(result.get("rationale"), str)
                or (hint and not isinstance(result.get("matches"), bool))):
            raise ValueError("invalid analysis fields")
        cleaned = {key: result[key] for key in ("sentiment", "score", "summary", "rationale")}
        if hint:
            cleaned["matches"] = result["matches"]
        return cleaned
    except OpenAIError:
        raise
    except (ValueError, TypeError, AttributeError) as exc:
        raise OpenAIError(f"Unexpected OpenAI response: {type(exc).__name__}") from exc
    except APIStatusError as exc:
        message = str(exc.message or "API request failed").replace(api_key, "[redacted]")[:500]
        raise OpenAIError(f"OpenAI request failed (HTTP {exc.status_code}): {message}") from exc
    except Exception as exc:
        raise OpenAIError(f"OpenAI request failed: {type(exc).__name__}") from exc