"""RSS Relay Agent and Batched Multi-User Decision Consumer for the Event Bus."""

from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Callable

from . import acl, alerts, channels, decisions, event_bus, extract, fcm, feed, firestore_db, metrics, pipeline, sentiment
from .cache import ArticleCache, SessionArticleCache
from .cloud_config import get_cloud_config

logger = logging.getLogger(__name__)

DEFAULT_RELAY_MAX_PER_FEED = 15


def _article_doc_id(link: str) -> str:
    return firestore_db._hash_key(link.strip())


def _is_article_already_ingested(article_id: str, db_client: Any) -> bool:
    db = db_client or firestore_db.get_firestore_client()
    if db is None:
        return False
    return bool(db.collection("ingested_articles").document(article_id).get().exists)


def _enrich_entry_safely(
    entry: feed.Entry,
    feed_urls: list[str],
    cache: ArticleCache | SessionArticleCache | None,
) -> tuple[dict[str, Any], bool]:
    """Build normalized article dict, strictly skipping HTML scraping for government domains.

    Returns (article_payload, skipped_gov_scrape).
    """
    link = entry.link.strip()
    snippet = pipeline._strip_tags(entry.summary or "")
    if extract.is_government_url(link):
        text = f"{entry.title}\n{snippet}".strip()
        return (
            {
                "id": _article_doc_id(link),
                "link": link,
                "title": entry.title,
                "summary": snippet[:1000],
                "text": text[:6000],
                "textSource": "rss_only",
                "source": entry.source,
                "published": entry.published,
                "image": None,
                "feedUrls": sorted(set(feed_urls)),
                "ingestedAt": datetime.now(timezone.utc).isoformat(),
            },
            True,
        )

    article, _, _ = pipeline._article_text(link, cache)
    if article:
        text = article.text
        text_source = "article"
        image = article.image
    else:
        text = f"{entry.title}\n{snippet}".strip()
        text_source = "snippet"
        image = None

    return (
        {
            "id": _article_doc_id(link),
            "link": link,
            "title": entry.title,
            "summary": snippet[:1000],
            "text": text[:6000],
            "textSource": text_source,
            "source": entry.source,
            "published": entry.published,
            "image": image,
            "feedUrls": sorted(set(feed_urls)),
            "ingestedAt": datetime.now(timezone.utc).isoformat(),
        },
        False,
    )


def relay_all_feeds(
    *,
    db_client: Any = None,
    bus: event_bus.EventBus | None = None,
    cache: ArticleCache | SessionArticleCache | None = None,
    max_per_feed: int | None = None,
) -> dict[str, Any]:
    """Poll the deduplicated union of active RSS feeds across all alert-enabled users,
    store new items in the 30-day Firestore TTL archive, and publish ArticleIngested events."""
    total_start = time.perf_counter()
    users = firestore_db.list_alert_enabled_users(client=db_client)
    unique_feeds: dict[str, str] = {}  # url -> display name
    for user_info in users:
        prefs = user_info.get("preferences") or {}
        rules, default_action = acl.effective_filtering_policy(prefs)
        if not acl.has_alert_rules(rules, default_action):
            continue
        sources = alerts.resolve_feed_sources(
            prefs.get("selectedFeeds"),
            prefs.get("region"),
            prefs.get("customFeeds"),
        )
        for name, url in sources:
            unique_feeds.setdefault(url, name)

    if not unique_feeds:
        return {
            "status": "idle",
            "feedsPolled": 0,
            "entriesSeen": 0,
            "newArticlesPublished": 0,
            "skippedExisting": 0,
            "govSkippedScrape": 0,
            "metrics": {
                "feedFetchMs": 0,
                "perFeedFetchMs": [],
                "articleEnrichMs": 0,
                "totalMs": metrics.elapsed_ms(total_start),
            },
        }

    per_feed_limit = max_per_feed or alerts._int_config(
        "RELAY_MAX_PER_FEED", DEFAULT_RELAY_MAX_PER_FEED, minimum=1, maximum=50
    )
    article_cache = cache if cache is not None else SessionArticleCache()
    resolved_bus = bus if bus is not None else event_bus.get_event_bus()
    topic = event_bus.articles_topic_name()

    def _timed_fetch(feed_name: str, feed_url: str) -> tuple[str, str, list[feed.Entry] | None, int, str | None]:
        t0 = time.perf_counter()
        try:
            items = feed.fetch_entries(feed_url, per_feed_limit, 0)
            return feed_name, feed_url, items, metrics.elapsed_ms(t0), None
        except Exception as exc:
            return feed_name, feed_url, None, metrics.elapsed_ms(t0), type(exc).__name__

    # Fetch each unique feed URL concurrently once
    feed_fetch_start = time.perf_counter()
    entries_by_link: dict[str, tuple[feed.Entry, set[str], int]] = {}
    per_feed_metrics: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(8, len(unique_feeds))) as pool:
        futures = [pool.submit(_timed_fetch, name, url) for url, name in unique_feeds.items()]
        for future in as_completed(futures):
            name, url, fetched, dur_ms, err = future.result()
            if err is not None or fetched is None:
                logger.warning("Relay failed for feed %s (%s): %s", name, url, err)
                per_feed_metrics.append(
                    {"name": name, "url": url, "fetchMs": dur_ms, "entries": 0, "ok": False, "error": err}
                )
                continue
            per_feed_metrics.append(
                {"name": name, "url": url, "fetchMs": dur_ms, "entries": len(fetched), "ok": True}
            )
            for entry in fetched:
                link = (entry.link or "").strip()
                if not link:
                    continue
                if link not in entries_by_link:
                    normalized_entry = feed.Entry(
                        title=entry.title,
                        link=link,
                        published=entry.published,
                        source=entry.source or name,
                        summary=entry.summary,
                    )
                    entries_by_link[link] = (normalized_entry, {url}, dur_ms)
                else:
                    entries_by_link[link][1].add(url)
    feed_fetch_ms = metrics.elapsed_ms(feed_fetch_start)

    # Filter out already-ingested articles BEFORE scraping to save bandwidth & latency
    to_ingest: list[tuple[feed.Entry, list[str], int]] = []
    skipped_existing = 0
    for link, (entry, feed_urls, src_fetch_ms) in entries_by_link.items():
        aid = _article_doc_id(link)
        if _is_article_already_ingested(aid, db_client):
            # Merge any new feedUrls metadata onto existing doc without republishing
            firestore_db.save_ingested_article(
                {"id": aid, "link": link, "feedUrls": sorted(feed_urls)},
                client=db_client,
            )
            skipped_existing += 1
            continue
        to_ingest.append((entry, sorted(feed_urls), src_fetch_ms))

    new_published = 0
    gov_skipped_scrape = 0
    enrich_start = time.perf_counter()
    if to_ingest:
        with ThreadPoolExecutor(max_workers=pipeline.FETCH_WORKERS) as pool:
            enrich_future_map = {
                pool.submit(_enrich_entry_safely, entry, urls, article_cache): src_fetch_ms
                for entry, urls, src_fetch_ms in to_ingest
            }
            for future in as_completed(enrich_future_map):
                src_fetch_ms = enrich_future_map[future]
                payload, gov_skipped = future.result()
                payload["feedFetchMs"] = src_fetch_ms
                if gov_skipped:
                    gov_skipped_scrape += 1
                _, created = firestore_db.save_ingested_article(payload, client=db_client)
                if not created:
                    skipped_existing += 1
                    continue
                if resolved_bus is not None:
                    resolved_bus.publish(
                        topic,
                        payload,
                        key=payload["id"],
                        attributes={"eventType": "ArticleIngested", "textSource": payload["textSource"]},
                    )
                new_published += 1
    article_enrich_ms = metrics.elapsed_ms(enrich_start) if to_ingest else 0
    total_ms = metrics.elapsed_ms(total_start)

    relay_metrics = {
        "feedFetchMs": feed_fetch_ms,
        "feedFetchStats": metrics.summarize_durations([m["fetchMs"] for m in per_feed_metrics]),
        "perFeedFetchMs": sorted(per_feed_metrics, key=lambda m: m["fetchMs"], reverse=True),
        "articleEnrichMs": article_enrich_ms,
        "totalMs": total_ms,
    }
    metrics.emit_metric_log(
        "relay_feeds",
        {
            "feedsPolled": len(unique_feeds),
            "entriesSeen": len(entries_by_link),
            "newArticlesPublished": new_published,
            "skippedExisting": skipped_existing,
            "govSkippedScrape": gov_skipped_scrape,
            "feedFetchMs": feed_fetch_ms,
            "feedFetchStats": relay_metrics["feedFetchStats"],
            "articleEnrichMs": article_enrich_ms,
            "totalMs": total_ms,
        },
    )

    return {
        "status": "completed",
        "feedsPolled": len(unique_feeds),
        "entriesSeen": len(entries_by_link),
        "newArticlesPublished": new_published,
        "skippedExisting": skipped_existing,
        "govSkippedScrape": gov_skipped_scrape,
        "metrics": relay_metrics,
    }


def process_ingested_article_event(
    article_event: dict[str, Any],
    *,
    provider: str | None = None,
    model: str | None = None,
    ollama_url: str = sentiment.DEFAULT_OLLAMA_URL,
    db_client: Any = None,
    bus: event_bus.EventBus | None = None,
    fcm_sender: Callable[[str, dict], fcm.DeliveryResult] | None = None,
    http_post: Callable[..., Any] | None = None,
    push_threshold: float | None = None,
    inbox_threshold: float | None = None,
) -> dict[str, Any]:
    """Evaluate a single ingested article against all subscribed users in one batched Decisions call,
    persist matched alerts, and publish AlertMatched events to the publish-channels topic."""
    total_start = time.perf_counter()
    link = str(article_event.get("link") or "").strip()
    if not link:
        raise ValueError("Article event missing 'link'")
    feed_fetch_ms = article_event.get("feedFetchMs")

    article_feed_urls = set(article_event.get("feedUrls") or [])
    users = firestore_db.list_alert_enabled_users(client=db_client)

    candidates: list[dict[str, Any]] = []
    for user_info in users:
        uid = user_info["userId"]
        prefs = user_info.get("preferences") or {}
        rules, default_action = acl.effective_filtering_policy(prefs)
        if not acl.has_alert_rules(rules, default_action):
            continue
        user_sources = alerts.resolve_feed_sources(
            prefs.get("selectedFeeds"),
            prefs.get("region"),
            prefs.get("customFeeds"),
        )
        user_urls = {url for _, url in user_sources}
        if article_feed_urls and not (user_urls & article_feed_urls):
            continue

        # Build feed_id -> url map for per-rule feed scoping
        feed_id_to_url = {"google": feed.feed_url_for(prefs.get("region"))}
        for cf in prefs.get("customFeeds") or []:
            if isinstance(cf, dict) and cf.get("id") and cf.get("url"):
                feed_id_to_url[str(cf["id"])] = str(cf["url"])

        applicable_rules = [
            r for r in rules
            if acl.rule_matches_feed_urls(r, article_feed_urls, feed_id_to_url)
        ]
        if not applicable_rules and default_action != "alert":
            continue

        rules_hash = acl.compute_policy_hash(rules, default_action)
        eval_id = alerts.compute_article_eval_id(link, rules_hash)
        if firestore_db.has_evaluated_article(uid, eval_id, client=db_client):
            continue
        candidates.append(
            {
                "userId": uid,
                "rules": applicable_rules,
                "defaultAction": default_action,
                "rulesHash": rules_hash,
                "evalId": eval_id,
            }
        )

    if not candidates:
        return {
            "articleId": article_event.get("id") or _article_doc_id(link),
            "status": "skipped",
            "candidateUsers": 0,
            "alertsCreated": 0,
            "metrics": {
                "feedFetchMs": feed_fetch_ms,
                "decisionMs": 0,
                "summaryMs": 0,
                "totalMs": metrics.elapsed_ms(total_start),
            },
        }

    selected_provider = provider or os.environ.get("PROVIDER", "openai")
    selected_provider, resolved_model = pipeline.select_provider(selected_provider, model, ollama_url)
    resolved_push = (
        push_threshold
        if push_threshold is not None
        else alerts._float_config("ALERT_PUSH_THRESHOLD", decisions.DEFAULT_PUSH_THRESHOLD)
    )
    resolved_inbox = min(
        resolved_push,
        inbox_threshold
        if inbox_threshold is not None
        else alerts._float_config("ALERT_INBOX_THRESHOLD", decisions.DEFAULT_INBOX_THRESHOLD),
    )
    decision_model = get_cloud_config("ALERT_DECISION_MODEL") or decisions.DEFAULT_DECISION_MODEL
    text = str(article_event.get("text") or article_event.get("title") or "")
    title = str(article_event.get("title") or "")
    snippet = str(article_event.get("summary") or "")

    # Batched single Decisions API call across ALL candidate users & their ACL rules
    decision_start = time.perf_counter()
    per_user_eval: dict[str, dict[str, Any]] = {}
    if selected_provider == "openai" and alerts._bool_config("ALERT_USE_DECISION_MODEL", True):
        # Single-rule legacy compatibility: keep evaluate_article_for_users call if every candidate has 1 legacy_alert rule
        all_single_legacy = all(
            len(c["rules"]) == 1 and c["rules"][0]["id"] == "legacy_alert" and c["defaultAction"] != "alert"
            for c in candidates
        )
        if all_single_legacy:
            batch = decisions.evaluate_article_for_users(
                text,
                [(c["userId"], c["rules"][0]["prompt"]) for c in candidates],
                model=decision_model,
            )
            for cand in candidates:
                uid = cand["userId"]
                u_res = (batch.get("users") or {}).get(uid)
                if not u_res:
                    continue
                rule_scores = {cand["rules"][0]["id"]: u_res}
                verdict = acl.evaluate_filtering_acl(
                    cand["rules"],
                    rule_scores,
                    default_action=cand["defaultAction"],
                    inbox_threshold=resolved_inbox,
                )
                per_user_eval[uid] = {
                    **verdict,
                    "matches": verdict["shouldAlert"],
                    "sentiment": batch.get("sentiment"),
                    "score": batch.get("score"),
                    "decisionModel": batch.get("decisionModel"),
                }
        else:
            rule_prompt_pairs: list[tuple[str, str]] = []
            for cand in candidates:
                uid = cand["userId"]
                for rule in cand["rules"]:
                    rule_prompt_pairs.append((f"{uid}::{rule['id']}", rule["prompt"]))

            if rule_prompt_pairs:
                batch = decisions.evaluate_article_for_rules(
                    text,
                    rule_prompt_pairs,
                    model=decision_model,
                )
                raw_scores = batch.get("rules") or {}
                sentiment_val = batch.get("sentiment")
                score_val = batch.get("score")
                used_model = batch.get("decisionModel")
            else:
                raw_scores = {}
                sentiment_val = "neutral"
                score_val = 0.0
                used_model = decision_model

            for cand in candidates:
                uid = cand["userId"]
                rule_scores = {
                    rule["id"]: raw_scores[f"{uid}::{rule['id']}"]
                    for rule in cand["rules"]
                    if f"{uid}::{rule['id']}" in raw_scores
                }
                verdict = acl.evaluate_filtering_acl(
                    cand["rules"],
                    rule_scores,
                    default_action=cand["defaultAction"],
                    inbox_threshold=resolved_inbox,
                )
                per_user_eval[uid] = {
                    **verdict,
                    "matches": verdict["shouldAlert"],
                    "sentiment": sentiment_val,
                    "score": score_val,
                    "decisionModel": used_model,
                }
    else:
        for cand in candidates:
            adapter = pipeline.gemini if selected_provider == "gemini" else pipeline.sentiment
            rule_scores: dict[str, dict[str, Any]] = {}
            last_res: dict[str, Any] = {}
            for rule in cand["rules"]:
                if selected_provider == "gemini":
                    res = adapter.analyze(text, resolved_model, rule["prompt"])
                else:
                    res = adapter.analyze(text, resolved_model, ollama_url, rule["prompt"])
                last_res = res
                rule_scores[rule["id"]] = {
                    "matchProbability": 1.0 if res.get("matches") is True else 0.0,
                    "urgency": "medium",
                    "urgencyScore": None,
                }
            verdict = acl.evaluate_filtering_acl(
                cand["rules"],
                rule_scores,
                default_action=cand["defaultAction"],
                inbox_threshold=resolved_inbox,
            )
            per_user_eval[cand["userId"]] = {
                **verdict,
                "matches": verdict["shouldAlert"],
                "sentiment": last_res.get("sentiment"),
                "score": last_res.get("score"),
                "summary": last_res.get("summary"),
                "rationale": last_res.get("rationale"),
                "decisionModel": resolved_model,
            }
    decision_ms = metrics.elapsed_ms(decision_start)

    resolved_bus = bus if bus is not None else event_bus.get_event_bus()
    matched_topic = event_bus.alerts_matched_topic_name()
    alerts_created = 0
    events_published = 0
    summary_durations: list[int] = []

    for cand in candidates:
        uid = cand["userId"]
        ev = per_user_eval.get(uid)
        if not ev:
            continue

        is_match = bool(ev["matches"])
        firestore_db.mark_article_evaluated(
            user_id=uid,
            eval_id=cand["evalId"],
            link=link,
            prompt_hash=cand["rulesHash"],
            matched=is_match,
            client=db_client,
            match_probability=ev.get("matchProbability"),
            urgency=ev.get("urgency"),
        )
        if not is_match:
            continue

        matched_rule = ev.get("rule") or (
            cand["rules"][0] if cand["rules"] else acl.default_rule_descriptor(cand["defaultAction"])
        )
        matched_prompt = str(matched_rule.get("prompt") or "")
        summary = ev.get("summary")
        alert_summary_ms = 0
        if not summary:
            sum_start = time.perf_counter()
            summary = decisions.summarize_alert_match(
                text,
                title,
                matched_prompt or "breaking news alert",
                model=resolved_model,
            )
            alert_summary_ms = metrics.elapsed_ms(sum_start)
            summary_durations.append(alert_summary_ms)
        if not summary:
            summary = snippet[:240] if snippet else title

        prob = ev.get("matchProbability")
        urg = ev.get("urgency") or "medium"
        is_default_rule = bool(matched_rule.get("isDefault") or matched_rule.get("id") == acl.DEFAULT_RULE_ID)
        rule_prefix = (
            "Default rule (ALERT) \u00b7 "
            if is_default_rule
            else f"Rule #{matched_rule.get('priority')} ({matched_rule.get('name')}) \u00b7 "
        )
        rationale = ev.get("rationale") or (
            f"{rule_prefix}Match confidence {round(float(prob) * 100)}% \u00b7 Urgency: {urg}"
            if isinstance(prob, (int, float)) and not is_default_rule
            else f"{rule_prefix}Urgency: {urg}"
        )
        tier = str(ev.get("deliveryTier") or "push")
        rule_channels = list(ev.get("channels") or [])
        alert_metrics = {
            "feedFetchMs": feed_fetch_ms,
            "decisionMs": decision_ms,
            "summaryMs": alert_summary_ms,
        }
        alert_payload = {
            "id": cand["evalId"],
            "title": title,
            "link": link,
            "source": str(article_event.get("source") or ""),
            "published": str(article_event.get("published") or ""),
            "summary": summary,
            "sentiment": ev.get("sentiment"),
            "score": ev.get("score"),
            "rationale": rationale,
            "image": article_event.get("image"),
            "prompt": matched_prompt,
            "promptHash": cand["rulesHash"],
            "ruleId": matched_rule.get("id"),
            "rulePriority": matched_rule.get("priority"),
            "ruleName": matched_rule.get("name"),
            "ruleAction": matched_rule.get("action"),
            "channels": rule_channels,
            "matchProbability": prob,
            "urgency": urg,
            "urgencyScore": ev.get("urgencyScore"),
            "deliveryTier": tier,
            "decisionModel": ev.get("decisionModel"),
            "metrics": alert_metrics,
            "read": False,
            "pushStatus": "inbox_only" if tier == "inbox_only" else "pending",
        }
        alert_record, created = firestore_db.create_alert(uid, alert_payload, client=db_client)
        if not created:
            continue
        alerts_created += 1

        # Remove non-JSON-serializable Firestore datetime before publishing to Pub/Sub
        wire_alert = {k: v for k, v in alert_record.items() if k != "expiresAt"}
        matched_event = {
            "userId": uid,
            "deliveryTier": tier,
            "channels": rule_channels,
            "alert": wire_alert,
        }
        if resolved_bus is not None:
            resolved_bus.publish(
                matched_topic,
                matched_event,
                key=f"{uid}:{cand['evalId']}",
                attributes={"eventType": "AlertMatched", "deliveryTier": tier},
            )
            events_published += 1
        else:
            channels.deliver_fcm_channel(matched_event, db_client=db_client, fcm_sender=fcm_sender)
            channels.deliver_webhook_channel(matched_event, db_client=db_client, http_post=http_post)

    summary_stats = metrics.summarize_durations(summary_durations)
    total_ms = metrics.elapsed_ms(total_start)
    event_metrics = {
        "feedFetchMs": feed_fetch_ms,
        "decisionMs": decision_ms,
        "summaryMs": summary_stats["totalMs"],
        "summaryStats": summary_stats,
        "totalMs": total_ms,
    }
    article_id = article_event.get("id") or _article_doc_id(link)
    metrics.emit_metric_log(
        "pubsub_article_decision",
        {
            "articleId": article_id,
            "provider": selected_provider,
            "decisionModel": decision_model,
            "candidateUsers": len(candidates),
            "alertsCreated": alerts_created,
            "feedFetchMs": feed_fetch_ms,
            "decisionMs": decision_ms,
            "summaryMs": summary_stats["totalMs"],
            "summaryStats": summary_stats,
            "totalMs": total_ms,
        },
    )

    return {
        "articleId": article_id,
        "status": "completed",
        "candidateUsers": len(candidates),
        "alertsCreated": alerts_created,
        "eventsPublished": events_published,
        "metrics": event_metrics,
    }
