import json
import logging
from unittest.mock import patch

from contentfirewall import acl, alerts, event_bus, feed, firestore_db, metrics, pipeline, relay
from tests.test_alerts import FakeFirestore


def test_summarize_durations_empty_and_percentiles():
    empty = metrics.summarize_durations([None, None])
    assert empty == {"count": 0, "totalMs": 0, "avgMs": 0.0, "p50Ms": 0, "p95Ms": 0, "maxMs": 0}

    stats = metrics.summarize_durations([100, 200, 300, 400, 1000, None])
    assert stats["count"] == 5
    assert stats["totalMs"] == 2000
    assert stats["avgMs"] == 400.0
    assert stats["p50Ms"] == 300
    assert stats["p95Ms"] == 1000
    assert stats["maxMs"] == 1000


def test_pipeline_emits_feed_decision_and_summary_metrics(caplog):
    entries = [
        feed.Entry(title="Sports Update", link="https://example.com/s", published="2027-01-01", source="News", summary="Score"),
        feed.Entry(title="AI Launch", link="https://example.com/a", published="2027-01-01", source="News", summary="Model"),
    ]
    rules = acl.normalize_filtering_rules(
        [
            {"id": "r_deny", "priority": 10, "name": "No Sports", "action": "deny", "prompt": "sports"},
            {"id": "r_alert", "priority": 20, "name": "AI Alert", "action": "alert", "prompt": "AI launch"},
        ]
    )

    def fake_dec(text, rule_prompts, **kwargs):
        if "Sports" in text:
            return {
                "sentiment": "neutral",
                "score": 0.0,
                "decisionModel": "gpt-6-luna",
                "rules": {
                    "r_deny": {"matchProbability": 0.95, "urgency": "low"},
                    "r_alert": {"matchProbability": 0.05, "urgency": "low"},
                },
            }
        return {
            "sentiment": "positive",
            "score": 0.8,
            "decisionModel": "gpt-6-luna",
            "rules": {
                "r_deny": {"matchProbability": 0.02, "urgency": "low"},
                "r_alert": {"matchProbability": 0.93, "urgency": "high"},
            },
        }

    fake_oai = {"sentiment": "positive", "score": 0.8, "summary": "New AI model released.", "rationale": "Positive launch"}

    with (
        caplog.at_level(logging.INFO, logger="contentfirewall.metrics"),
        patch("contentfirewall.pipeline.feed.fetch_entries", return_value=entries),
        patch("contentfirewall.pipeline.extract.fetch_article", return_value=None),
        patch("contentfirewall.pipeline.decisions.evaluate_article_for_rules", side_effect=fake_dec),
        patch("contentfirewall.pipeline.openai_provider.analyze", return_value=fake_oai),
    ):
        results = list(
            pipeline.analyze_feed(
                limit=2,
                provider="openai",
                filtering_rules=rules,
                default_rule_action="allow",
            )
        )

    by_title = {r["title"]: r for r in results}
    # Denied article records feed_fetch_ms + decision_ms, skips summary (summary_ms is None)
    assert isinstance(by_title["Sports Update"]["feed_fetch_ms"], int)
    assert isinstance(by_title["Sports Update"]["decision_ms"], int)
    assert by_title["Sports Update"]["summary_ms"] is None

    # Alerted article records feed_fetch_ms, decision_ms, and summary_ms
    assert isinstance(by_title["AI Launch"]["feed_fetch_ms"], int)
    assert isinstance(by_title["AI Launch"]["decision_ms"], int)
    assert isinstance(by_title["AI Launch"]["summary_ms"], int)

    metric_logs = [json.loads(r.message) for r in caplog.records if r.name == "contentfirewall.metrics"]
    assert any(m.get("metricEvent") == "feed_stream" and m["decision"]["count"] == 2 and m["summary"]["count"] == 1 for m in metric_logs)


def test_relay_and_pubsub_consumer_record_feed_decision_and_summary_metrics(caplog):
    db = FakeFirestore()
    bus = event_bus.InMemoryEventBus()
    feed_url = "https://news.example.com/rss"
    feed_id = feed.custom_feed_id_for(feed_url)

    firestore_db.save_user_preferences(
        "u1",
        {
            "selectedFeeds": [feed_id],
            "customFeeds": [{"name": "Example News", "url": feed_url}],
            "defaultRuleAction": "allow",
            "filteringRules": [
                {"id": "r10", "priority": 10, "name": "Breaking Alert", "action": "alert", "prompt": "major outage"}
            ],
        },
        client=db,
    )

    entries = [
        feed.Entry(
            title="Cloud Region Outage",
            link="https://news.example.com/outage-1",
            published="2027-01-01",
            source="Example News",
            summary="Service disruption reported.",
        )
    ]

    with (
        caplog.at_level(logging.INFO, logger="contentfirewall.metrics"),
        patch("contentfirewall.relay.feed.fetch_entries", return_value=entries),
        patch("contentfirewall.relay.pipeline._article_text", return_value=(None, 5, False)),
    ):
        relay_res = relay.relay_all_feeds(db_client=db, bus=bus)

    assert relay_res["newArticlesPublished"] == 1
    assert isinstance(relay_res["metrics"]["feedFetchMs"], int)
    assert len(relay_res["metrics"]["perFeedFetchMs"]) == 1
    assert relay_res["metrics"]["perFeedFetchMs"][0]["ok"] is True
    assert isinstance(relay_res["metrics"]["totalMs"], int)

    article_event = bus.events[0]["payload"]
    assert isinstance(article_event["feedFetchMs"], int)

    fake_batch = {
        "sentiment": "negative",
        "score": -0.7,
        "decisionModel": "gpt-6-luna",
        "rules": {"u1::r10": {"matchProbability": 0.94, "urgency": "high", "urgencyScore": 1.8}},
    }

    with (
        caplog.at_level(logging.INFO, logger="contentfirewall.metrics"),
        patch("contentfirewall.relay.decisions.evaluate_article_for_rules", return_value=fake_batch),
        patch("contentfirewall.relay.decisions.summarize_alert_match", return_value="Region outage summary."),
    ):
        dec_res = relay.process_ingested_article_event(article_event, provider="openai", db_client=db, bus=bus)

    assert dec_res["alertsCreated"] == 1
    assert isinstance(dec_res["metrics"]["feedFetchMs"], int)
    assert isinstance(dec_res["metrics"]["decisionMs"], int)
    assert isinstance(dec_res["metrics"]["summaryMs"], int)
    assert dec_res["metrics"]["summaryStats"]["count"] == 1
    assert isinstance(dec_res["metrics"]["totalMs"], int)

    # Alert stored in Firestore includes metrics breakdown
    stored_alerts = firestore_db.list_user_alerts("u1", client=db)
    assert len(stored_alerts) == 1
    assert isinstance(stored_alerts[0]["metrics"]["decisionMs"], int)
    assert isinstance(stored_alerts[0]["metrics"]["summaryMs"], int)
    assert isinstance(stored_alerts[0]["metrics"]["feedFetchMs"], int)

    events = [json.loads(r.message)["metricEvent"] for r in caplog.records if r.name == "contentfirewall.metrics"]
    assert "relay_feeds" in events
    assert "pubsub_article_decision" in events


def test_evaluate_user_alerts_records_metrics_in_response_and_state():
    db = FakeFirestore()
    feed_url = "https://news.example.com/rss"
    feed_id = feed.custom_feed_id_for(feed_url)
    firestore_db.save_user_preferences(
        "u2",
        {
            "selectedFeeds": [feed_id],
            "customFeeds": [{"name": "Example News", "url": feed_url}],
            "defaultRuleAction": "allow",
            "filteringRules": [
                {"id": "r10", "priority": 10, "name": "Policy", "action": "alert", "prompt": "new policy"}
            ],
        },
        client=db,
    )

    entries = [
        feed.Entry(
            title="New Policy Announced",
            link="https://news.example.com/policy-1",
            published="2027-01-01",
            source="Example News",
            summary="Details released today.",
        )
    ]
    fake_batch = {
        "sentiment": "neutral",
        "score": 0.0,
        "decisionModel": "gpt-6-luna",
        "rules": {"r10": {"matchProbability": 0.91, "urgency": "medium", "urgencyScore": 1.1}},
    }

    with (
        patch("contentfirewall.alerts.feed.fetch_merged_entries", return_value=entries),
        patch("contentfirewall.alerts.pipeline._article_text", return_value=(None, 4, False)),
        patch("contentfirewall.alerts.decisions.evaluate_article_for_rules", return_value=fake_batch),
        patch("contentfirewall.alerts.decisions.summarize_alert_match", return_value="Policy announced."),
    ):
        res = alerts.evaluate_user_alerts("u2", provider="openai", db_client=db, bus=event_bus.InMemoryEventBus())

    assert res["alertsCreated"] == 1
    assert isinstance(res["metrics"]["feedFetchMs"], int)
    assert res["metrics"]["decision"]["count"] == 1
    assert res["metrics"]["summary"]["count"] == 1
    assert isinstance(res["metrics"]["totalMs"], int)

    user_doc = db.collection("users").document("u2").get().to_dict()
    assert "lastMetrics" in user_doc["alertState"]
    assert user_doc["alertState"]["lastMetrics"]["decision"]["count"] == 1
