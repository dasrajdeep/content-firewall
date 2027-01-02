import html
import logging
import re
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from . import acl, decisions, extract, feed, gemini, metrics, openai_provider, sentiment
from .cache import ArticleCache, SessionArticleCache
from .extract import Article
from .sentiment import OllamaError

FETCH_WORKERS = 8
GEMINI_WORKERS = 4


def select_provider(provider: str, model: str | None, ollama_url: str) -> tuple[str, str]:
    if provider == "gemini":
        return provider, model or gemini.DEFAULT_MODEL
    if provider == "openai":
        return provider, model or openai_provider.DEFAULT_MODEL
    if provider != "ollama":
        raise ValueError(f"Unknown provider: {provider}")
    if sentiment.service_available(ollama_url):
        return provider, model or sentiment.DEFAULT_MODEL
    logging.getLogger(__name__).warning("Ollama is unavailable at %s; selecting Gemini for this process.", ollama_url)
    return "gemini", gemini.DEFAULT_MODEL


def _article_text(link: str, cache: ArticleCache | SessionArticleCache | None) -> tuple[Article | None, int, bool]:
    """Return (article, fetch time in ms, served from cache)."""
    start = time.perf_counter()
    if isinstance(cache, SessionArticleCache):
        hit, article = cache.get_or_fetch(link, extract.fetch_article)
        return article, metrics.elapsed_ms(start), hit
    if cache:
        hit, article = cache.get(link)
        if hit:
            return article, metrics.elapsed_ms(start), True
    article = extract.fetch_article(link)
    if cache:
        cache.put(link, article)
    return article, metrics.elapsed_ms(start), False


def _strip_tags(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", s)).strip()


def _format_rule_label(rule: dict[str, Any] | None) -> str:
    if not rule or rule.get("isDefault") or rule.get("id") == acl.DEFAULT_RULE_ID:
        return "Default rule"
    return f"Rule #{rule.get('priority')} ({rule.get('name')})"


def analyze_feed(
    limit: int = 10,
    feed_url: str = feed.DEFAULT_FEED_URL,
    model: str | None = None,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    hint: str | None = None,
    cache: ArticleCache | SessionArticleCache | None = None,
    offset: int = 0,
    provider: str = "ollama",
    feed_sources: list[tuple[str, str]] | None = None,
    filtering_rules: list[dict[str, Any]] | None = None,
    default_rule_action: str | None = None,
    feed_id_to_url: dict[str, str] | None = None,
) -> Iterator[dict]:
    if provider not in ("ollama", "gemini", "openai"):
        raise ValueError(f"Unknown provider: {provider}")
    default_models = {"ollama": sentiment.DEFAULT_MODEL, "gemini": gemini.DEFAULT_MODEL, "openai": openai_provider.DEFAULT_MODEL}
    model = model or default_models[provider]

    total_start = time.perf_counter()
    feed_start = time.perf_counter()
    entries = (
        feed.fetch_merged_entries(feed_sources, limit, offset)
        if feed_sources is not None
        else feed.fetch_entries(feed_url, limit, offset)
    )
    feed_fetch_ms = metrics.elapsed_ms(feed_start)

    use_acl = filtering_rules is not None or default_rule_action is not None
    enabled_rules = [r for r in (filtering_rules or []) if r.get("enabled", True)]
    resolved_default = acl.normalize_default_rule_action(default_rule_action) if use_acl else acl.DEFAULT_RULE_ACTION
    source_name_to_url = {name: url for name, url in (feed_sources or [])}

    article_fetch_durations: list[int | None] = []
    decision_durations: list[int | None] = []
    summary_durations: list[int | None] = []
    action_counts = {"allow": 0, "deny": 0, "alert": 0}

    def _record_and_attach(item: dict) -> dict:
        item["feed_fetch_ms"] = feed_fetch_ms
        article_fetch_durations.append(item.get("fetch_ms"))
        decision_durations.append(item.get("decision_ms"))
        summary_durations.append(item.get("summary_ms"))
        act = item.get("filter_action")
        if act in action_counts:
            action_counts[act] += 1
        return item

    pool = ThreadPoolExecutor(max_workers=FETCH_WORKERS if provider == "ollama" else GEMINI_WORKERS)
    try:
        if use_acl:
            if provider in ("gemini", "openai"):
                futures = [
                    pool.submit(
                        _analyze_entry_with_filtering_rules,
                        entry,
                        model,
                        ollama_url,
                        hint,
                        cache,
                        provider,
                        enabled_rules,
                        resolved_default,
                        source_name_to_url,
                        feed_id_to_url or {},
                    )
                    for entry in entries
                ]
                for future in as_completed(futures):
                    yield _record_and_attach(future.result())
            else:
                futures = [pool.submit(_article_text, entry.link, cache) for entry in entries]
                for entry, future in zip(entries, futures):
                    article, fetch_ms, cached = future.result()
                    yield _record_and_attach(
                        _analyze_entry_with_filtering_rules(
                            entry,
                            model,
                            ollama_url,
                            hint,
                            cache,
                            provider,
                            enabled_rules,
                            resolved_default,
                            source_name_to_url,
                            feed_id_to_url or {},
                            prefetched=(article, fetch_ms, cached),
                        )
                    )
        elif provider in ("gemini", "openai"):
            futures = [pool.submit(_analyze_cloud_entry, entry, model, hint, cache, provider) for entry in entries]
            for future in as_completed(futures):
                yield _record_and_attach(future.result())
        else:
            futures = [pool.submit(_article_text, entry.link, cache) for entry in entries]
            for entry, future in zip(entries, futures):
                article, fetch_ms, cached = future.result()
                yield _record_and_attach(_analyze_entry(entry, article, model, ollama_url, hint, fetch_ms, cached))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        metrics.emit_metric_log(
            "feed_stream",
            {
                "provider": provider,
                "model": model,
                "feedCount": len(feed_sources) if feed_sources is not None else 1,
                "articleCount": len(article_fetch_durations),
                "feedFetchMs": feed_fetch_ms,
                "articleFetch": metrics.summarize_durations(article_fetch_durations),
                "decision": metrics.summarize_durations(decision_durations),
                "summary": metrics.summarize_durations(summary_durations),
                "actions": action_counts,
                "totalMs": metrics.elapsed_ms(total_start),
            },
        )


def _prepare_entry(
    entry: feed.Entry,
    article: Article | None,
    fetch_ms: int,
    cached: bool,
) -> tuple[dict, str]:
    result = {
        "title": entry.title,
        "link": entry.link,
        "published": entry.published,
        "source": entry.source,
        "text_source": "article",
        "sentiment": None,
        "score": None,
        "rationale": None,
        "summary": None,
        "image": article.image if article else None,
        "matches": None,
        "filter_action": None,
        "matched_rule_id": None,
        "matched_rule_priority": None,
        "matched_rule_name": None,
        "error": None,
        "feed_fetch_ms": None,
        "fetch_ms": fetch_ms,
        "cached": cached,
        "decision_ms": None,
        "summary_ms": None,
        "llm_ms": None,
    }
    if article:
        text = article.text
    else:
        result["text_source"] = "snippet"
        text = f"{entry.title}\n{_strip_tags(entry.summary)}"
    return result, text


def _apply_verdict_metadata(result: dict, verdict: dict[str, Any]) -> None:
    rule = verdict.get("rule") or {}
    result["filter_action"] = verdict["action"]
    result["matched_rule_id"] = rule.get("id")
    result["matched_rule_priority"] = rule.get("priority")
    result["matched_rule_name"] = rule.get("name")


def _analyze_entry_with_filtering_rules(
    entry: feed.Entry,
    model: str,
    ollama_url: str,
    hint: str | None,
    cache: ArticleCache | SessionArticleCache | None,
    provider: str,
    enabled_rules: list[dict[str, Any]],
    default_action: str,
    source_name_to_url: dict[str, str],
    feed_id_to_url: dict[str, str],
    prefetched: tuple[Article | None, int, bool] | None = None,
) -> dict:
    if prefetched is not None:
        article, fetch_ms, cached = prefetched
    else:
        article, fetch_ms, cached = _article_text(entry.link, cache)
    result, text = _prepare_entry(entry, article, fetch_ms, cached)
    start = time.perf_counter()

    entry_url = source_name_to_url.get(entry.source)
    article_feed_urls = {entry_url} if entry_url else set()
    applicable_rules = [
        r for r in enabled_rules if acl.rule_matches_feed_urls(r, article_feed_urls, feed_id_to_url)
    ]

    try:
        # Fast path: no explicit rules apply -> terminal default rule decides immediately
        if not applicable_rules:
            dec_start = time.perf_counter()
            verdict = acl.evaluate_filtering_acl([], {}, default_action=default_action, inbox_threshold=None)
            result["decision_ms"] = metrics.elapsed_ms(dec_start)
            _apply_verdict_metadata(result, verdict)
            if verdict["action"] == "deny":
                result["matches"] = False
                result["rationale"] = "Blocked by Default rule (DENY)"
                result["llm_ms"] = metrics.elapsed_ms(start)
                return result

            sum_start = time.perf_counter()
            if provider in ("gemini", "openai"):
                adapter = gemini if provider == "gemini" else openai_provider
                result.update(adapter.analyze(text, model, hint))
            else:
                result.update(sentiment.analyze(text, model, ollama_url, hint))
            result["summary_ms"] = metrics.elapsed_ms(sum_start)
            if not hint:
                result["matches"] = True
            result["llm_ms"] = metrics.elapsed_ms(start)
            return result

        # OpenAI provider: evaluate ALL applicable rules in one fast gpt-6-luna Decisions API call
        if provider == "openai":
            dec_start = time.perf_counter()
            batch = decisions.evaluate_article_for_rules(
                text,
                [(r["id"], r["prompt"]) for r in applicable_rules],
            )
            verdict = acl.evaluate_filtering_acl(
                applicable_rules,
                batch.get("rules") or {},
                default_action=default_action,
                inbox_threshold=None,
            )
            result["decision_ms"] = metrics.elapsed_ms(dec_start)
            _apply_verdict_metadata(result, verdict)
            result["sentiment"] = batch.get("sentiment")
            result["score"] = batch.get("score")

            if verdict["action"] == "deny":
                result["matches"] = False
                result["rationale"] = f"Blocked by {_format_rule_label(verdict.get('rule'))} (DENY)"
                result["llm_ms"] = metrics.elapsed_ms(start)
                return result

            # Article passed (allow or alert): generate summary/rationale and apply optional search hint
            sum_start = time.perf_counter()
            analysis = openai_provider.analyze(text, model, hint)
            result["summary_ms"] = metrics.elapsed_ms(sum_start)
            result.update(analysis)
            _apply_verdict_metadata(result, verdict)
            if not hint:
                result["matches"] = True
            result["llm_ms"] = metrics.elapsed_ms(start)
            return result

        # Non-OpenAI providers (gemini / ollama): evaluate sequentially in priority order (first-match-wins)
        dec_start = time.perf_counter()
        rule_scores: dict[str, dict[str, Any]] = {}
        last_analysis: dict[str, Any] | None = None
        for rule in applicable_rules:
            if provider == "gemini":
                res = gemini.analyze(text, model, rule["prompt"])
            else:
                res = sentiment.analyze(text, model, ollama_url, rule["prompt"])
            last_analysis = res
            is_rule_match = res.get("matches") is True
            rule_scores[rule["id"]] = {
                "matchProbability": 1.0 if is_rule_match else 0.0,
                "urgency": "medium",
                "urgencyScore": None,
            }
            if is_rule_match:
                break

        verdict = acl.evaluate_filtering_acl(
            applicable_rules,
            rule_scores,
            default_action=default_action,
            inbox_threshold=None,
        )
        result["decision_ms"] = metrics.elapsed_ms(dec_start)
        _apply_verdict_metadata(result, verdict)

        if verdict["action"] == "deny":
            if last_analysis:
                result["sentiment"] = last_analysis.get("sentiment")
                result["score"] = last_analysis.get("score")
            result["matches"] = False
            result["rationale"] = f"Blocked by {_format_rule_label(verdict.get('rule'))} (DENY)"
            result["llm_ms"] = metrics.elapsed_ms(start)
            return result

        if hint:
            sum_start = time.perf_counter()
            if provider == "gemini":
                result.update(gemini.analyze(text, model, hint))
            else:
                result.update(sentiment.analyze(text, model, ollama_url, hint))
            result["summary_ms"] = metrics.elapsed_ms(sum_start)
        elif last_analysis:
            result.update(last_analysis)
            result["summary_ms"] = 0
            result["matches"] = True
        else:
            sum_start = time.perf_counter()
            if provider == "gemini":
                result.update(gemini.analyze(text, model, None))
            else:
                result.update(sentiment.analyze(text, model, ollama_url, None))
            result["summary_ms"] = metrics.elapsed_ms(sum_start)
            result["matches"] = True
        _apply_verdict_metadata(result, verdict)
    except (decisions.DecisionError, gemini.GeminiError, openai_provider.OpenAIError, OllamaError) as exc:
        result["error"] = str(exc)

    result["llm_ms"] = metrics.elapsed_ms(start)
    return result


def _analyze_cloud_entry(entry: feed.Entry, model: str, hint: str | None, cache: ArticleCache | SessionArticleCache | None, provider: str) -> dict:
    article, fetch_ms, cached = _article_text(entry.link, cache)
    result, text = _prepare_entry(entry, article, fetch_ms, cached)
    start = time.perf_counter()
    try:
        adapter = gemini if provider == "gemini" else openai_provider
        result.update(adapter.analyze(text, model, hint))
    except (gemini.GeminiError, openai_provider.OpenAIError) as exc:
        result["error"] = str(exc)
    elapsed = metrics.elapsed_ms(start)
    result["summary_ms"] = elapsed
    result["llm_ms"] = elapsed
    return result


def _analyze_entry(
    entry: feed.Entry,
    article: Article | None,
    model: str,
    ollama_url: str,
    hint: str | None,
    fetch_ms: int,
    cached: bool,
) -> dict:
    result, text = _prepare_entry(entry, article, fetch_ms, cached)
    start = time.perf_counter()
    try:
        result.update(sentiment.analyze(text, model, ollama_url, hint))
    except OllamaError as e:
        result["error"] = str(e)
    elapsed = metrics.elapsed_ms(start)
    result["summary_ms"] = elapsed
    result["llm_ms"] = elapsed
    return result
