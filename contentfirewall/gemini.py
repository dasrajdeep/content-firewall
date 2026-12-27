import json
import os

from . import sentiment

DEFAULT_MODEL = "gemini-3.8-flash"


class GeminiError(RuntimeError):
    pass


def analyze(text: str, model: str = DEFAULT_MODEL, hint: str | None = None) -> dict:
    try:
        from google import genai
        from dotenv import dotenv_values
    except ImportError as exc:
        raise GeminiError("Install the Gemini dependency with pip install 'contentfirewall[gemini]'.") from exc

    settings = dotenv_values(".env")
    api_key = (settings.get("GEMINI_API_KEY") or settings.get("GOOGLE_API_KEY")
               or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    if not api_key:
        raise GeminiError("Set GEMINI_API_KEY in the server's .env file to use Gemini.")

    schema = dict(sentiment.SCHEMA)
    prompt = sentiment.PROMPT
    if hint:
        schema = {
            **schema,
            "properties": {**schema["properties"], "matches": {"type": "boolean"}},
            "required": [*schema["required"], "matches"],
        }
        prompt += sentiment.HINT_PROMPT.format(hint=hint)
    try:
        with genai.Client(api_key=api_key, http_options={"timeout": 60000}) as client:
            response = client.models.generate_content(
                model=model,
                contents=prompt + text,
                config={"response_mime_type": "application/json", "response_json_schema": schema},
            )
        result = json.loads(response.text)
        if (result.get("sentiment") not in ("positive", "neutral", "negative")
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
    except (ValueError, TypeError, AttributeError) as exc:
        raise GeminiError(f"Unexpected Gemini response: {exc}") from exc
    except Exception as exc:
        from google.genai import errors

        if isinstance(exc, errors.APIError):
            message = str(exc.message or "API request failed").replace(api_key, "[redacted]")[:500]
            raise GeminiError(f"Gemini request failed (HTTP {exc.code}): {message}") from exc
        raise GeminiError(f"Gemini request failed: {type(exc).__name__}") from exc
