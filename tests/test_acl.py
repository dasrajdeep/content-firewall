from unittest.mock import MagicMock, patch

import pytest

from contentfirewall import acl, alerts, channels, event_bus, feed, firestore_db, pipeline, relay
from tests.test_alerts import FakeFirestore


def test_normalize_filtering_rules_sorts_by_priority_and_validates():
    rules = acl.normalize_filtering_rules(
        [
            {"priority": 30, "name": "Alert Policy", "action": "alert", "prompt": "policy news", "channels": ["fcm"]},
            {"priority": 10, "name": "Block noise", "action": "deny", "prompt": "routine fireworks permit"},
            {"priority": 20, "name": "Allow Tech", "action": "allow", "prompt": "ai breakthroughs", "threshold": 0.65},
        ]
    )
    assert [r["priority"] for r in rules] == [10, 20, 30]
    assert [r["action"] for r in rules] == ["deny", "allow", "alert"]
    assert rules[0]["channels"] == []
    assert rules[1]["channels"] == []
    assert rules[2]["channels"] == ["fcm"]
    assert rules[1]["threshold"] == 0.65

    with pytest.raises(ValueError):
        acl.normalize_filtering_rules([{"priority": 10, "action": "drop", "prompt": "invalid action"}])
    with pytest.raises(ValueError):
        acl.normalize_filtering_rules([{"priority": 10, "action": "allow", "prompt": "   "}])
    with pytest.raises(ValueError):
        acl.normalize_default_rule_action("block")


def test_evaluate_filtering_acl_first_match_wins_and_default_rule():
    rules = acl.normalize_filtering_rules(
        [
            {"id": "r_deny", "priority": 10, "name": "Deny Routine", "action": "deny", "prompt": "routine permit"},
            {"id": "r_allow", "priority": 20, "name": "Allow Tech", "action": "allow", "prompt": "tech news"},
            {"id": "r_alert", "priority": 30, "name": "Alert Outages", "action": "alert", "prompt": "major outage", "channels": ["fcm"]},
        ]
    )

    # Priority 10 DENY beats priority 30 ALERT
    v_deny = acl.evaluate_filtering_acl(
        rules,
        {
            "r_deny": {"matchProbability": 0.88, "urgency": "low"},
            "r_allow": {"matchProbability": 0.1, "urgency": "low"},
            "r_alert": {"matchProbability": 0.95, "urgency": "high"},
        },
        default_action="allow",
    )
    assert v_deny["action"] == "deny"
    assert v_deny["showInFeed"] is False
    assert v_deny["shouldAlert"] is False
    assert v_deny["suppressedByDeny"] is True
    assert v_deny["rule"]["id"] == "r_deny"

    # Priority 20 ALLOW shows in feed but does NOT trigger an alert even if priority 30 ALERT also matched
    v_allow = acl.evaluate_filtering_acl(
        rules,
        {
            "r_deny": {"matchProbability": 0.05, "urgency": "low"},
            "r_allow": {"matchProbability": 0.92, "urgency": "medium"},
            "r_alert": {"matchProbability": 0.91, "urgency": "high"},
        },
        default_action="deny",
    )
    assert v_allow["action"] == "allow"
    assert v_allow["showInFeed"] is True
    assert v_allow["shouldAlert"] is False
    assert v_allow["rule"]["id"] == "r_allow"

    # Priority 30 ALERT shows in feed AND triggers alert push
    v_alert = acl.evaluate_filtering_acl(
        rules,
        {
            "r_deny": {"matchProbability": 0.05, "urgency": "low"},
            "r_allow": {"matchProbability": 0.2, "urgency": "low"},
            "r_alert": {"matchProbability": 0.91, "urgency": "high"},
        },
        default_action="deny",
    )
    assert v_alert["action"] == "alert"
    assert v_alert["showInFeed"] is True
    assert v_alert["shouldAlert"] is True
    assert v_alert["deliveryTier"] == "push"
    assert v_alert["channels"] == ["fcm"]
    assert v_alert["rule"]["id"] == "r_alert"

    # No explicit rule matches -> Default rule applies (allow / deny / alert)
    low_scores = {
        "r_deny": {"matchProbability": 0.1, "urgency": "low"},
        "r_allow": {"matchProbability": 0.1, "urgency": "low"},
        "r_alert": {"matchProbability": 0.1, "urgency": "low"},
    }
    v_def_allow = acl.evaluate_filtering_acl(rules, low_scores, default_action="allow")
    assert v_def_allow["action"] == "allow"
    assert v_def_allow["showInFeed"] is True
    assert v_def_allow["shouldAlert"] is False
    assert v_def_allow["matchedDefault"] is True

    v_def_deny = acl.evaluate_filtering_acl(rules, low_scores, default_action="deny")
    assert v_def_deny["action"] == "deny"
    assert v_def_deny["showInFeed"] is False
    assert v_def_deny["shouldAlert"] is False
    assert v_def_deny["matchedDefault"] is True

    v_def_alert = acl.evaluate_filtering_acl(rules, low_scores, default_action="alert")
    assert v_def_alert["action"] == "alert"
    assert v_def_alert["showInFeed"] is True
    assert v_def_alert["shouldAlert"] is True
    assert v_def_alert["deliveryTier"] == "push"
    assert v_def_alert["matchedDefault"] is True
    assert v_def_alert["rule"]["id"] == "default"


def test_reordering_or_changing_default_action_changes_hash_and_triggers_reevaluation():
    prefs_a = {
        "defaultRuleAction": "allow",
        "filteringRules": acl.normalize_filtering_rules(
            [
                {"priority": 10, "action": "deny", "prompt": "sports"},
                {"priority": 20, "action": "alert", "prompt": "tech"},
            ]
        ),
    }
    prefs_b = {
        "defaultRuleAction": "allow",
        "filteringRules": acl.normalize_filtering_rules(
            [
                {"priority": 30, "action": "deny", "prompt": "sports"},
                {"priority": 10, "action": "alert", "prompt": "tech"},
            ]
        ),
    }
    prefs_c = {
        "defaultRuleAction": "alert",
        "filteringRules": prefs_a["filteringRules"],
    }
    assert alerts.should_trigger_alert_evaluation(prefs_a, prefs_a) is False
    assert alerts.should_trigger_alert_evaluation(prefs_a, prefs_b) is True
    assert alerts.should_trigger_alert_evaluation(prefs_a, prefs_c) is True

    # Policy with only allow/deny and default=allow should NOT trigger alerting
    prefs_no_alert = {
        "defaultRuleAction": "allow",
        "filteringRules": acl.normalize_filtering_rules(
            [{"priority": 10, "action": "deny", "prompt": "sports"}]
        ),
    }
    assert alerts.should_trigger_alert_evaluation(prefs_a, prefs_no_alert) is False


def test_firestore_save_unified_filtering_rules_syncs_alerts_enabled():
    db = FakeFirestore()
    saved_no_alert = firestore_db.save_user_preferences(
        "u_filter",
        {
            "filteringRules": [
                {"priority": 10, "name": "Hide sports", "action": "deny", "prompt": "sports"},
                {"priority": 20, "name": "Show tech", "action": "allow", "prompt": "technology"},
            ],
            "defaultRuleAction": "deny",
        },
        client=db,
    )
    assert saved_no_alert["alertsEnabled"] is False
    assert saved_no_alert["defaultRuleAction"] == "deny"
    assert len(saved_no_alert["filteringRules"]) == 2

    saved_with_alert = firestore_db.save_user_preferences(
        "u_filter",
        {
            "filteringRules": [
                {"priority": 10, "name": "Hide sports", "action": "deny", "prompt": "sports"},
            ],
            "defaultRuleAction": "alert",
        },
        client=db,
    )
    assert saved_with_alert["alertsEnabled"] is True
    assert saved_with_alert["defaultRuleAction"] == "alert"


def test_pipeline_feed_filtering_uses_unified_rules_and_skips_llm_on_deny():
    entries = [
        feed.Entry(title="Sports Recap", link="https://example.com/1", published="2027-01-01", source="News", summary="Game score"),
        feed.Entry(title="Major Outage", link="https://example.com/2", published="2027-01-01", source="News", summary="Cloud down"),
    ]
    rules = acl.normalize_filtering_rules(
        [
            {"id": "r10", "priority": 10, "name": "No Sports", "action": "deny", "prompt": "sports"},
            {"id": "r20", "priority": 20, "name": "Outage Alert", "action": "alert", "prompt": "major outage"},
        ]
    )

    def fake_decisions(text, rule_prompts, **kwargs):
        if "Sports" in text:
            return {
                "sentiment": "neutral",
                "score": 0.0,
                "decisionModel": "gpt-6-luna",
                "rules": {
                    "r10": {"matchProbability": 0.96, "urgency": "low"},
                    "r20": {"matchProbability": 0.02, "urgency": "low"},
                },
            }
        return {
            "sentiment": "negative",
            "score": -0.7,
            "decisionModel": "gpt-6-luna",
            "rules": {
                "r10": {"matchProbability": 0.01, "urgency": "low"},
                "r20": {"matchProbability": 0.95, "urgency": "high"},
            },
        }

    fake_openai = {
        "sentiment": "negative",
        "score": -0.7,
        "summary": "Cloud outage summary",
        "rationale": "Major service disruption",
    }

    with (
        patch("contentfirewall.pipeline.feed.fetch_entries", return_value=entries),
        patch("contentfirewall.pipeline.extract.fetch_article", return_value=None),
        patch("contentfirewall.pipeline.decisions.evaluate_article_for_rules", side_effect=fake_decisions),
        patch("contentfirewall.pipeline.openai_provider.analyze", return_value=fake_openai) as mock_oai,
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
    assert by_title["Sports Recap"]["filter_action"] == "deny"
    assert by_title["Sports Recap"]["matches"] is False
    assert by_title["Sports Recap"]["matched_rule_name"] == "No Sports"
    assert by_title["Major Outage"]["filter_action"] == "alert"
    assert by_title["Major Outage"]["matches"] is True
    assert by_title["Major Outage"]["matched_rule_priority"] == 20
    assert by_title["Major Outage"]["summary"] == "Cloud outage summary"
    # gpt-4o-mini was called ONLY for the non-denied article!
    assert mock_oai.call_count == 1


def test_relay_batched_multi_rule_acl_and_channel_filtering():
    db = FakeFirestore()
    bus = event_bus.InMemoryEventBus()
    feed_url = "https://news.example.com/rss"
    feed_id = feed.custom_feed_id_for(feed_url)

    firestore_db.save_user_preferences(
        "u1",
        {
            "selectedFeeds": [feed_id],
            "customFeeds": [{"name": "News", "url": feed_url}],
            "webhookEnabled": True,
            "webhookUrl": "https://hooks.example.com/test",
            "defaultRuleAction": "allow",
            "filteringRules": [
                {"id": "r10", "priority": 10, "name": "Deny Fireworks", "action": "deny", "prompt": "fireworks safety zone"},
                {"id": "r20", "priority": 20, "name": "Webhook Policy", "action": "alert", "prompt": "major policy rule", "channels": ["webhook"]},
            ],
        },
        client=db,
    )
    firestore_db.register_device_token("u1", "tok-1", client=db)

    article_event = {
        "id": "art-acl-1",
        "link": "https://news.example.com/major-policy",
        "title": "Major Policy Rule Published",
        "summary": "New federal rule takes effect next month.",
        "text": "Major Policy Rule Published\nNew federal rule takes effect next month.",
        "source": "News",
        "published": "2027-01-01",
        "feedUrls": [feed_url],
    }

    fake_batch = {
        "sentiment": "neutral",
        "score": 0.0,
        "decisionModel": "gpt-6-luna",
        "rules": {
            "u1::r10": {"matchProbability": 0.01, "urgency": "low", "urgencyScore": 0.05},
            "u1::r20": {"matchProbability": 0.94, "urgency": "high", "urgencyScore": 1.9},
        },
    }

    with (
        patch("contentfirewall.relay.decisions.evaluate_article_for_rules", return_value=fake_batch) as mock_batch,
        patch("contentfirewall.relay.decisions.summarize_alert_match", return_value="Policy rule summary"),
    ):
        res = relay.process_ingested_article_event(article_event, provider="openai", db_client=db, bus=bus)

    assert res["alertsCreated"] == 1
    mock_batch.assert_called_once()
    matched_event = bus.events[0]["payload"]
    assert matched_event["channels"] == ["webhook"]
    assert matched_event["alert"]["ruleId"] == "r20"
    assert matched_event["alert"]["rulePriority"] == 20
    assert matched_event["alert"]["ruleName"] == "Webhook Policy"
    assert matched_event["alert"]["ruleAction"] == "alert"

    # FCM channel must skip because rule r20 only enabled ["webhook"]
    mock_fcm = MagicMock()
    fcm_res = channels.deliver_fcm_channel(matched_event, db_client=db, fcm_sender=mock_fcm)
    assert fcm_res["status"] == "skipped_by_rule"
    mock_fcm.assert_not_called()

    # Webhook channel must fire!
    mock_post = MagicMock(return_value=MagicMock(status_code=200))
    wh_res = channels.deliver_webhook_channel(matched_event, db_client=db, http_post=mock_post)
    assert wh_res["status"] == "sent"
    mock_post.assert_called_once()


def test_legacy_personalization_and_alert_prompt_migration():
    rules, default_action = acl.effective_filtering_policy(
        {
            "alertsEnabled": True,
            "alertPrompt": "legacy urgent topic",
            "personalizationEnabled": True,
            "personalizationPrompt": "AI and science",
        }
    )
    assert len(rules) == 2
    assert rules[0]["action"] == "alert"
    assert rules[0]["prompt"] == "legacy urgent topic"
    assert rules[1]["action"] == "allow"
    assert rules[1]["prompt"] == "AI and science"
    assert default_action == "deny"
