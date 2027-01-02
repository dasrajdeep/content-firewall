"""Alert evaluation engine and Cloud Tasks dispatcher."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Callable

import requests

from . import acl, channels, decisions, event_bus, fcm, feed, firestore_db, metrics, pipeline, sentiment
from .cache import ArticleCache, SessionArticleCache
from .cloud_config import get_cloud_config

logger = logging.getLogger(__name__)

DEFAULT_MAX_ARTICLES_PER_RUN = 30
DEFAULT_MAX_NOTIFICATIONS_PER_RUN = 5


def _int_config(key: str, default: int, minimum: int = 1, maximum: int = 50) -> int:
    raw = get_cloud_config(key)
    if not raw:
        return default
    try:
        return max(minimum, min(maximum, int(raw)))
    except ValueError:
        return default


def _float_config(key: str, default: float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    raw = get_cloud_config(key)
    if not raw:
        return default
    try:
        return max(minimum, min(maximum, float(raw)))
    except ValueError:
        return default


def _bool_config(key: str, default: bool) -> bool:
    raw = get_cloud_config(key)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def compute_prompt_hash(alert_prompt: str) -> str:
    normalized = alert_prompt.strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def compute_article_eval_id(link: str, prompt_hash: str) -> str:
    key = f"{link.strip()}|{prompt_hash}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def should_trigger_alert_evaluation(previous_prefs: dict, new_prefs: dict) -> bool:
    """Return True if a preferences update should trigger an alert evaluation."""
    new_rules, new_default = acl.effective_filtering_policy(new_prefs)
    if not acl.has_alert_rules(new_rules, new_default):
        return False

    prev_rules, prev_default = acl.effective_filtering_policy(previous_prefs)
    if not acl.has_alert_rules(prev_rules, prev_default):
        return True
    if acl.compute_policy_hash(prev_rules, prev_default) != acl.compute_policy_hash(new_rules, new_default):
        return True

    prev_feeds = sorted(previous_prefs.get("selectedFeeds") or [])
    new_feeds = sorted(new_prefs.get("selectedFeeds") or [])
    if prev_feeds != new_feeds:
        return True

    prev_custom = sorted(
        (str(item.get("id") or ""), str(item.get("url") or ""))
        for item in (previous_prefs.get("customFeeds") or [])
        if isinstance(item, dict)
    )
    new_custom = sorted(
        (str(item.get("id") or ""), str(item.get("url") or ""))
        for item in (new_prefs.get("customFeeds") or [])
        if isinstance(item, dict)
    )
    if prev_custom != new_custom:
        return True

    if (previous_prefs.get("region") or None) != (new_prefs.get("region") or None):
        return True

    return False


def resolve_feed_sources(
    selected_feeds: list[str] | None,
    region: str | None,
    custom_feeds: list[dict] | None = None,
) -> list[tuple[str, str]]:
    """Resolve user-selected built-in and custom feed IDs into (name, url) tuples."""
    custom_map = {
        str(item["id"]): (str(item.get("name") or "Custom Feed"), str(item["url"]))
        for item in (custom_feeds or [])
        if isinstance(item, dict) and item.get("id") and item.get("url")
    }
    ids = list(dict.fromkeys(selected_feeds or ["google"]))
    sources: list[tuple[str, str]] = []
    for item in ids:
        if item == "google":
            sources.append((feed.FEEDS["google"][0], feed.feed_url_for(region)))
        elif item in feed.FEEDS:
            sources.append(feed.FEEDS[item])
        elif item in custom_map:
            sources.append(custom_map[item])
    if not sources:
        sources.append((feed.FEEDS["google"][0], feed.feed_url_for(region)))
    return sources


def enqueue_user_alert_evaluation(
    user_id: str,
    trigger: str = "settings_updated",
) -> bool:
    """Dispatch an alert evaluation job to the dedicated alerts worker service.

    Uses Google Cloud Tasks with OIDC auth when CLOUD_TASKS_QUEUE is configured,
    falling back to an async HTTP POST when only ALERTS_SERVICE_URL is set (local dev).
    """
    alerts_url = (get_cloud_config("ALERTS_SERVICE_URL") or "").strip().rstrip("/")
    if not alerts_url:
        logger.info("ALERTS_SERVICE_URL is not configured; skipping remote alert dispatch.")
        return False

    target_url = f"{alerts_url}/tasks/evaluate-user"
    payload = {"userId": user_id, "trigger": trigger}
    queue_name = (get_cloud_config("CLOUD_TASKS_QUEUE") or "").strip()

    if queue_name:
        project_id = (
            get_cloud_config("GCP_PROJECT")
            or os.environ.get("GOOGLE_CLOUD_PROJECT")
            or ""
        ).strip()
        location = (
            get_cloud_config("CLOUD_TASKS_LOCATION")
            or get_cloud_config("GCP_REGION")
            or "us-central1"
        ).strip()
        service_account = (get_cloud_config("CLOUD_TASKS_SERVICE_ACCOUNT") or "").strip()

        if not project_id:
            logger.warning("Cannot enqueue Cloud Task: GCP_PROJECT is not set.")
            return False

        try:
            from google.cloud import tasks_v2

            client = tasks_v2.CloudTasksClient()
            parent = client.queue_path(project_id, location, queue_name)
            http_request: dict[str, Any] = {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": target_url,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps(payload).encode("utf-8"),
            }
            if service_account:
                http_request["oidc_token"] = {
                    "service_account_email": service_account,
                    "audience": alerts_url,
                }
            client.create_task(request={"parent": parent, "task": {"http_request": http_request}})
            logger.info("Enqueued alert evaluation task for user=%s trigger=%s", user_id, trigger)
            return True
        except Exception as exc:
            logger.exception("Failed to enqueue Cloud Task for user=%s: %s", user_id, exc)
            return False

    # Local dev fallback: direct HTTP POST in background daemon thread
    def _post_local() -> None:
        try:
            requests.post(target_url, json=payload, timeout=120)
        except Exception as exc:
            logger.warning("Local alert dispatch to %s failed: %s", target_url, exc)

    threading.Thread(target=_post_local, daemon=True).start()
    return True


def _analyze_entries(
    entries: list[feed.Entry],
    provider: str,
    model: str,
    ollama_url: str,
    hint: str,
    cache: ArticleCache | SessionArticleCache | None,
) -> list[dict]:
    if not entries:
        return []
    workers = pipeline.FETCH_WORKERS if provider == "ollama" else pipeline.GEMINI_WORKERS
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        if provider in ("gemini", "openai"):
            futures = [
                pool.submit(pipeline._analyze_cloud_entry, entry, model, hint, cache, provider)
                for entry in entries
            ]
            for future in as_completed(futures):
                results.append(future.result())
        else:
            futures = [pool.submit(pipeline._article_text, entry.link, cache) for entry in entries]
            for entry, future in zip(entries, futures):
                article, fetch_ms, cached = future.result()
                results.append(
                    pipeline._analyze_entry(entry, article, model, ollama_url, hint, fetch_ms, cached)
                )
    return results


def _evaluate_entry_with_decision_model(
    entry: feed.Entry,
    alert_prompt: str,
    cache: ArticleCache | SessionArticleCache | None,
    decision_model: str,
    summary_model: str,
    push_threshold: float,
    inbox_threshold: float,
) -> dict:
    article, fetch_ms, cached = pipeline._article_text(entry.link, cache)
    result, text = pipeline._prepare_entry(entry, article, fetch_ms, cached)
    total_start = time.perf_counter()
    try:
        dec_start = time.perf_counter()
        dec = decisions.evaluate_article_decision(
            text,
            alert_prompt,
            model=decision_model,
        )
        result["decision_ms"] = metrics.elapsed_ms(dec_start)
        prob = float(dec["matchProbability"])
        urgency = str(dec.get("urgency") or "medium")
        result["matchProbability"] = prob
        result["sentiment"] = dec.get("sentiment")
        result["score"] = dec.get("score")
        result["urgency"] = urgency
        result["urgencyScore"] = dec.get("urgencyScore")
        result["decisionModel"] = dec.get("decisionModel")

        if prob >= push_threshold:
            result["deliveryTier"] = "push"
            result["matches"] = True
        elif prob >= inbox_threshold:
            result["deliveryTier"] = "inbox_only"
            result["matches"] = True
        else:
            result["deliveryTier"] = "ignore"
            result["matches"] = False

        if result["matches"]:
            sum_start = time.perf_counter()
            summary = decisions.summarize_alert_match(
                text,
                entry.title,
                alert_prompt,
                model=summary_model,
            )
            result["summary_ms"] = metrics.elapsed_ms(sum_start)
            if not summary:
                snippet = pipeline._strip_tags(entry.summary or "")
                summary = snippet[:240] if snippet else entry.title
            result["summary"] = summary
            result["rationale"] = f"Match confidence {round(prob * 100)}% \u00b7 Urgency: {urgency}"
    except decisions.DecisionError as exc:
        result["error"] = str(exc)
    result["llm_ms"] = metrics.elapsed_ms(total_start)
    return result


def _analyze_entries_with_decisions(
    entries: list[feed.Entry],
    alert_prompt: str,
    cache: ArticleCache | SessionArticleCache | None,
    decision_model: str,
    summary_model: str,
    push_threshold: float,
    inbox_threshold: float,
) -> list[dict]:
    if not entries:
        return []
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=pipeline.FETCH_WORKERS) as pool:
        futures = [
            pool.submit(
                _evaluate_entry_with_decision_model,
                entry,
                alert_prompt,
                cache,
                decision_model,
                summary_model,
                push_threshold,
                inbox_threshold,
            )
            for entry in entries
        ]
        for future in as_completed(futures):
            results.append(future.result())
    return results


def _evaluate_entry_with_acl_decisions(
    entry: feed.Entry,
    rules: list[dict[str, Any]],
    default_action: str,
    cache: ArticleCache | SessionArticleCache | None,
    decision_model: str,
    summary_model: str,
    push_threshold: float,
    inbox_threshold: float,
) -> dict:
    """Evaluate one entry against ordered ACL filtering rules using Decisions API (first-match-wins)."""
    if len(rules) == 1 and rules[0].get("id") == "legacy_alert" and default_action != "alert":
        res = _evaluate_entry_with_decision_model(
            entry,
            rules[0]["prompt"],
            cache,
            decision_model,
            summary_model,
            push_threshold,
            inbox_threshold,
        )
        res["rule"] = rules[0]
        res["channels"] = list(rules[0].get("channels") or acl.VALID_CHANNELS)
        return res

    article, fetch_ms, cached = pipeline._article_text(entry.link, cache)
    result, text = pipeline._prepare_entry(entry, article, fetch_ms, cached)
    total_start = time.perf_counter()
    try:
        dec_start = time.perf_counter()
        if rules:
            batch = decisions.evaluate_article_for_rules(
                text,
                [(r["id"], r["prompt"]) for r in rules],
                model=decision_model,
            )
            scores = batch.get("rules") or {}
            sentiment_val = batch.get("sentiment")
            score_val = batch.get("score")
            used_model = batch.get("decisionModel")
        else:
            scores = {}
            sentiment_val = "neutral"
            score_val = 0.0
            used_model = decision_model

        verdict = acl.evaluate_filtering_acl(
            rules,
            scores,
            default_action=default_action,
            inbox_threshold=inbox_threshold,
        )
        result["decision_ms"] = metrics.elapsed_ms(dec_start)
        matched_rule = verdict.get("rule")
        prob = float(verdict.get("matchProbability", 0.0))
        urgency = str(verdict.get("urgency") or "medium")
        result["matchProbability"] = prob
        result["sentiment"] = sentiment_val
        result["score"] = score_val
        result["urgency"] = urgency
        result["urgencyScore"] = verdict.get("urgencyScore")
        result["decisionModel"] = used_model
        result["deliveryTier"] = verdict["deliveryTier"]
        result["matches"] = bool(verdict["shouldAlert"])
        result["rule"] = matched_rule
        result["channels"] = list(verdict.get("channels") or [])

        if result["matches"] and matched_rule is not None:
            summary_prompt = matched_rule.get("prompt") or "breaking news alert"
            sum_start = time.perf_counter()
            summary = decisions.summarize_alert_match(
                text,
                entry.title,
                summary_prompt,
                model=summary_model,
            )
            result["summary_ms"] = metrics.elapsed_ms(sum_start)
            if not summary:
                snippet = pipeline._strip_tags(entry.summary or "")
                summary = snippet[:240] if snippet else entry.title
            result["summary"] = summary
            if matched_rule.get("isDefault") or matched_rule.get("id") == acl.DEFAULT_RULE_ID:
                result["rationale"] = f"Default rule (ALERT) \u00b7 Urgency: {urgency}"
            else:
                result["rationale"] = (
                    f"Rule #{matched_rule['priority']} ({matched_rule['name']}) \u00b7 "
                    f"Match confidence {round(prob * 100)}% \u00b7 Urgency: {urgency}"
                )
    except decisions.DecisionError as exc:
        result["error"] = str(exc)
    result["llm_ms"] = metrics.elapsed_ms(total_start)
    return result


def _analyze_entries_with_acl_decisions(
    entries: list[feed.Entry],
    rules: list[dict[str, Any]],
    default_action: str,
    cache: ArticleCache | SessionArticleCache | None,
    decision_model: str,
    summary_model: str,
    push_threshold: float,
    inbox_threshold: float,
) -> list[dict]:
    if not entries:
        return []
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=pipeline.FETCH_WORKERS) as pool:
        futures = [
            pool.submit(
                _evaluate_entry_with_acl_decisions,
                entry,
                rules,
                default_action,
                cache,
                decision_model,
                summary_model,
                push_threshold,
                inbox_threshold,
            )
            for entry in entries
        ]
        for future in as_completed(futures):
            results.append(future.result())
    return results


def evaluate_user_alerts(
    user_id: str,
    *,
    provider: str | None = None,
    model: str | None = None,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    cache: ArticleCache | SessionArticleCache | None = None,
    db_client: Any = None,
    fcm_sender: Callable[[str, dict], fcm.DeliveryResult] | None = None,
    max_articles: int | None = None,
    max_notifications: int | None = None,
    force: bool = False,
    use_decision_model: bool | None = None,
    push_threshold: float | None = None,
    inbox_threshold: float | None = None,
    bus: event_bus.EventBus | None = None,
) -> dict:
    """Pull RSS feeds (and 30d archive) for a user, run ACL alert filter, persist alerts, and dispatch channels."""
    total_start = time.perf_counter()
    prefs = firestore_db.get_user_preferences(user_id, client=db_client)
    resolved_push_threshold = (
        push_threshold
        if push_threshold is not None
        else _float_config("ALERT_PUSH_THRESHOLD", decisions.DEFAULT_PUSH_THRESHOLD)
    )
    active_rules, default_action = acl.effective_filtering_policy(
        prefs, default_threshold=resolved_push_threshold
    )

    if not acl.has_alert_rules(active_rules, default_action):
        return {
            "userId": user_id,
            "status": "skipped",
            "reason": "alerts_disabled_or_empty_prompt",
            "evaluated": 0,
            "skippedCached": 0,
            "matched": 0,
            "alertsCreated": 0,
            "inboxOnlyAlerts": 0,
            "notificationsSent": 0,
        }

    selected_provider = provider or os.environ.get("PROVIDER", "openai")
    selected_provider, resolved_model = pipeline.select_provider(selected_provider, model, ollama_url)
    article_cache = cache if cache is not None else SessionArticleCache()
    send_fn = fcm_sender or fcm.send_alert_notification

    scan_limit = max_articles or _int_config(
        "ALERT_MAX_ARTICLES_PER_RUN", DEFAULT_MAX_ARTICLES_PER_RUN, minimum=1, maximum=50
    )
    notif_cap = max_notifications or _int_config(
        "ALERT_MAX_NOTIFICATIONS_PER_RUN", DEFAULT_MAX_NOTIFICATIONS_PER_RUN, minimum=1, maximum=20
    )
    resolved_inbox_threshold = min(
        resolved_push_threshold,
        inbox_threshold
        if inbox_threshold is not None
        else _float_config("ALERT_INBOX_THRESHOLD", decisions.DEFAULT_INBOX_THRESHOLD),
    )
    decision_enabled = (
        use_decision_model
        if use_decision_model is not None
        else (selected_provider == "openai" and _bool_config("ALERT_USE_DECISION_MODEL", True))
    )
    decision_model = get_cloud_config("ALERT_DECISION_MODEL") or decisions.DEFAULT_DECISION_MODEL

    prompt_hash = acl.compute_policy_hash(active_rules, default_action)
    sources = resolve_feed_sources(
        prefs.get("selectedFeeds"),
        prefs.get("region"),
        prefs.get("customFeeds"),
    )
    feed_fetch_start = time.perf_counter()
    entries = feed.fetch_merged_entries(sources, limit=scan_limit, offset=0)
    feed_fetch_ms = metrics.elapsed_ms(feed_fetch_start)

    # Retroactive 30-day backfill: merge retained articles from Firestore archive for the user's feeds
    source_urls = {url for _, url in sources}
    seen_links = {entry.link.strip() for entry in entries if entry.link}
    archive_fetch_ms = 0
    if len(entries) < scan_limit and source_urls:
        archive_start = time.perf_counter()
        archived = firestore_db.list_recent_ingested_articles(
            source_urls,
            limit=scan_limit - len(entries),
            client=db_client,
        )
        archive_fetch_ms = metrics.elapsed_ms(archive_start)
        for doc in archived:
            arch_link = str(doc.get("link") or "").strip()
            if not arch_link or arch_link in seen_links:
                continue
            seen_links.add(arch_link)
            entries.append(
                feed.Entry(
                    title=str(doc.get("title") or ""),
                    link=arch_link,
                    published=str(doc.get("published") or ""),
                    source=str(doc.get("source") or ""),
                    summary=str(doc.get("summary") or doc.get("text") or ""),
                )
            )

    pending_entries: list[feed.Entry] = []
    skipped_cached = 0
    for entry in entries:
        if not entry.link:
            continue
        eval_id = compute_article_eval_id(entry.link, prompt_hash)
        if not force and firestore_db.has_evaluated_article(user_id, eval_id, client=db_client):
            skipped_cached += 1
            continue
        pending_entries.append(entry)

    if decision_enabled and selected_provider == "openai":
        analyzed = _analyze_entries_with_acl_decisions(
            pending_entries,
            active_rules,
            default_action,
            article_cache,
            decision_model,
            resolved_model,
            resolved_push_threshold,
            resolved_inbox_threshold,
        )
    else:
        primary_rule = next(
            (r for r in active_rules if r.get("action") == "alert"),
            active_rules[0] if active_rules else acl.default_rule_descriptor(default_action),
        )
        primary_prompt = primary_rule.get("prompt") or "breaking news"
        analyzed = _analyze_entries(
            pending_entries,
            selected_provider,
            resolved_model,
            ollama_url,
            primary_prompt,
            article_cache,
        )
        for item in analyzed:
            item.setdefault("rule", primary_rule)
            item.setdefault("channels", list(primary_rule.get("channels") or acl.VALID_CHANNELS))

    tokens: list[str] | None = None
    matched_count = 0
    alerts_created = 0
    inbox_only_alerts = 0
    notifications_sent = 0
    errors = 0

    for result in analyzed:
        link = result.get("link") or ""
        if not link:
            continue
        eval_id = compute_article_eval_id(link, prompt_hash)

        if result.get("error"):
            errors += 1
            continue

        is_match = result.get("matches") is True
        firestore_db.mark_article_evaluated(
            user_id=user_id,
            eval_id=eval_id,
            link=link,
            prompt_hash=prompt_hash,
            matched=is_match,
            client=db_client,
            match_probability=result.get("matchProbability"),
            urgency=result.get("urgency"),
        )

        if not is_match:
            continue

        matched_count += 1
        matched_rule = result.get("rule") or (
            active_rules[0] if active_rules else acl.default_rule_descriptor(default_action)
        )
        rule_channels = list(result.get("channels") if result.get("channels") is not None else matched_rule.get("channels") or acl.VALID_CHANNELS)
        delivery_tier = str(result.get("deliveryTier") or "push")
        initial_push_status = "inbox_only" if delivery_tier == "inbox_only" else "pending"
        alert_payload = {
            "id": eval_id,
            "title": result.get("title") or "",
            "link": link,
            "source": result.get("source") or "",
            "published": result.get("published") or "",
            "summary": result.get("summary"),
            "sentiment": result.get("sentiment"),
            "score": result.get("score"),
            "rationale": result.get("rationale"),
            "image": result.get("image"),
            "prompt": matched_rule.get("prompt") or "",
            "promptHash": prompt_hash,
            "ruleId": matched_rule.get("id"),
            "rulePriority": matched_rule.get("priority"),
            "ruleName": matched_rule.get("name"),
            "ruleAction": matched_rule.get("action"),
            "channels": rule_channels,
            "matchProbability": result.get("matchProbability"),
            "urgency": result.get("urgency"),
            "urgencyScore": result.get("urgencyScore"),
            "deliveryTier": delivery_tier,
            "decisionModel": result.get("decisionModel"),
            "metrics": {
                "feedFetchMs": feed_fetch_ms,
                "articleFetchMs": result.get("fetch_ms"),
                "decisionMs": result.get("decision_ms"),
                "summaryMs": result.get("summary_ms"),
            },
            "read": False,
            "pushStatus": initial_push_status,
        }
        alert_record, created = firestore_db.create_alert(user_id, alert_payload, client=db_client)
        if not created:
            continue

        alerts_created += 1

        if delivery_tier == "inbox_only":
            inbox_only_alerts += 1
            continue

        if notifications_sent >= notif_cap:
            firestore_db.update_alert_push_status(user_id, eval_id, "capped", client=db_client)
            continue

        resolved_bus = bus if bus is not None else event_bus.get_event_bus()
        if resolved_bus is not None and fcm_sender is None:
            wire_alert = {k: v for k, v in alert_record.items() if k != "expiresAt"}
            resolved_bus.publish(
                event_bus.alerts_matched_topic_name(),
                {
                    "userId": user_id,
                    "deliveryTier": delivery_tier,
                    "channels": rule_channels,
                    "alert": wire_alert,
                },
                key=f"{user_id}:{eval_id}",
                attributes={"eventType": "AlertMatched", "deliveryTier": delivery_tier},
            )
            notifications_sent += 1
            continue

        if "fcm" in rule_channels:
            if tokens is None:
                tokens = firestore_db.list_device_tokens(user_id, client=db_client)

            if not tokens:
                firestore_db.update_alert_push_status(user_id, eval_id, "no_tokens", client=db_client)
            else:
                any_sent = False
                stale_tokens: list[str] = []
                for token in list(tokens):
                    delivery = send_fn(token, alert_record)
                    if delivery.ok:
                        any_sent = True
                    elif delivery.unregistered:
                        stale_tokens.append(token)
                    else:
                        logger.warning(
                            "FCM push failed for user=%s alert=%s: %s",
                            user_id,
                            eval_id,
                            delivery.error,
                        )

                for stale in stale_tokens:
                    firestore_db.unregister_device_token(user_id, stale, client=db_client)
                    if stale in tokens:
                        tokens.remove(stale)

                if any_sent:
                    notifications_sent += 1
                    firestore_db.update_alert_push_status(
                        user_id,
                        eval_id,
                        "sent",
                        sent_at=datetime.now(timezone.utc).isoformat(),
                        client=db_client,
                    )
                else:
                    firestore_db.update_alert_push_status(user_id, eval_id, "failed", client=db_client)

        # Direct webhook delivery fallback when running without an EventBus
        if "webhook" in rule_channels and prefs.get("webhookEnabled") and prefs.get("webhookUrl"):
            try:
                channels.deliver_webhook_channel(
                    {
                        "userId": user_id,
                        "deliveryTier": delivery_tier,
                        "channels": rule_channels,
                        "alert": alert_record,
                    },
                    db_client=db_client,
                )
            except Exception as exc:
                logger.warning("Direct webhook delivery failed for user=%s alert=%s: %s", user_id, eval_id, exc)

    run_metrics = {
        "feedFetchMs": feed_fetch_ms,
        "archiveFetchMs": archive_fetch_ms,
        "articleFetch": metrics.summarize_durations([r.get("fetch_ms") for r in analyzed]),
        "decision": metrics.summarize_durations([r.get("decision_ms") for r in analyzed]),
        "summary": metrics.summarize_durations([r.get("summary_ms") for r in analyzed]),
        "totalMs": metrics.elapsed_ms(total_start),
    }
    now_iso = datetime.now(timezone.utc).isoformat()
    used_model_name = decision_model if (decision_enabled and selected_provider == "openai") else resolved_model
    firestore_db.update_user_alert_state(
        user_id,
        {
            "lastEvaluatedAt": now_iso,
            "lastPromptHash": prompt_hash,
            "lastEvaluatedCount": len(analyzed),
            "lastMatchedCount": matched_count,
            "lastAlertCount": alerts_created,
            "decisionModel": used_model_name,
            "lastMetrics": run_metrics,
        },
        client=db_client,
    )
    metrics.emit_metric_log(
        "evaluate_user_alerts",
        {
            "userId": user_id,
            "provider": selected_provider,
            "decisionModel": used_model_name,
            "feedCount": len(sources),
            "evaluated": len(analyzed),
            "skippedCached": skipped_cached,
            "matched": matched_count,
            "alertsCreated": alerts_created,
            "feedFetchMs": feed_fetch_ms,
            "archiveFetchMs": archive_fetch_ms,
            "decision": run_metrics["decision"],
            "summary": run_metrics["summary"],
            "totalMs": run_metrics["totalMs"],
        },
    )

    return {
        "userId": user_id,
        "status": "completed",
        "decisionModel": used_model_name,
        "evaluated": len(analyzed),
        "skippedCached": skipped_cached,
        "matched": matched_count,
        "alertsCreated": alerts_created,
        "inboxOnlyAlerts": inbox_only_alerts,
        "notificationsSent": notifications_sent,
        "errors": errors,
        "metrics": run_metrics,
    }


def evaluate_all_users(
    *,
    provider: str | None = None,
    model: str | None = None,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    cache: ArticleCache | SessionArticleCache | None = None,
    db_client: Any = None,
    fcm_sender: Callable[[str, dict], fcm.DeliveryResult] | None = None,
    force: bool = False,
) -> dict:
    """Evaluate alerts for all users who have alerts enabled."""
    article_cache = cache if cache is not None else SessionArticleCache()
    user_ids = firestore_db.list_alert_enabled_user_ids(client=db_client)
    results: list[dict] = []
    totals = {
        "usersProcessed": len(user_ids),
        "alertsCreated": 0,
        "notificationsSent": 0,
        "errors": 0,
    }

    for uid in user_ids:
        try:
            summary = evaluate_user_alerts(
                uid,
                provider=provider,
                model=model,
                ollama_url=ollama_url,
                cache=article_cache,
                db_client=db_client,
                fcm_sender=fcm_sender,
                force=force,
            )
            results.append(summary)
            totals["alertsCreated"] += summary.get("alertsCreated", 0)
            totals["notificationsSent"] += summary.get("notificationsSent", 0)
            totals["errors"] += summary.get("errors", 0)
        except Exception as exc:
            logger.exception("Alert evaluation failed for user=%s: %s", uid, exc)
            totals["errors"] += 1
            results.append({"userId": uid, "status": "error", "error": str(exc)})

    return {**totals, "results": results}
