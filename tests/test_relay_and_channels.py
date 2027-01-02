import base64
import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from contentfirewall import alerts_service, channels, decisions, event_bus, fcm, feed, firestore_db, relay
from tests.test_alerts import FakeFirestore


def _make_pubsub_envelope(payload: dict) -> dict:
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    return {"message": {"data": encoded, "messageId": "msg-1"}}


def test_relay_deduplicates_feeds_skips_gov_scrape_and_publishes_once():
    db = FakeFirestore()
    bus = event_bus.InMemoryEventBus()
    gov_feed_url = "https://feeds.example.org/gov-updates.xml"
    gov_feed_id = feed.custom_feed_id_for(gov_feed_url)

    # Two users both subscribe to the same feed
    for uid, prompt in (("u1", "immigration rules"), ("u2", "tariff updates")):
        firestore_db.save_user_preferences(
            uid,
            {
                "alertsEnabled": True,
                "alertPrompt": prompt,
                "selectedFeeds": [gov_feed_id],
                "customFeeds": [{"name": "Updates", "url": gov_feed_url}],
                "region": "US",
            },
            client=db,
        )

    entries = [
        feed.Entry("Official Agency Notice", "https://www.agency.gov/notice-1", "2027-01-01", "Agency", "Official summary"),
        feed.Entry("Regular News Story", "https://news.example.com/story-1", "2027-01-01", "News", "Snippet"),
    ]

    with (
        patch("contentfirewall.relay.feed.fetch_entries", return_value=entries) as mock_fetch,
        patch("contentfirewall.relay.pipeline._article_text", return_value=(None, 5, False)) as mock_extract,
    ):
        res1 = relay.relay_all_feeds(db_client=db, bus=bus)
        assert res1["feedsPolled"] == 1  # Polled once across both users!
        assert res1["newArticlesPublished"] == 2
        assert res1["govSkippedScrape"] == 1
        assert mock_fetch.call_count == 1
        # Only the non-gov article called _article_text; .gov was never passed to scraper
        assert mock_extract.call_count == 1
        assert mock_extract.call_args.args[0] == "https://news.example.com/story-1"
        assert len(bus.events) == 2

        # Check 30-day TTL expiresAt stored on ingested_articles
        ingested_docs = list(db.collection("ingested_articles").stream())
        assert len(ingested_docs) == 2
        for snap in ingested_docs:
            assert "expiresAt" in snap.to_dict()

        # Second relay run skips already-ingested articles (zero new Pub/Sub events, zero scrapes)
        res2 = relay.relay_all_feeds(db_client=db, bus=bus)
        assert res2["newArticlesPublished"] == 0
        assert res2["skippedExisting"] == 2
        assert mock_extract.call_count == 1


def test_batched_decision_consumer_evaluates_multiple_users_in_one_call():
    db = FakeFirestore()
    bus = event_bus.InMemoryEventBus()
    feed_url = "https://news.example.com/rss"
    feed_id = feed.custom_feed_id_for(feed_url)

    firestore_db.save_user_preferences(
        "u1",
        {
            "alertsEnabled": True,
            "alertPrompt": "AI safety executive order",
            "selectedFeeds": [feed_id],
            "customFeeds": [{"name": "News", "url": feed_url}],
        },
        client=db,
    )
    firestore_db.save_user_preferences(
        "u2",
        {
            "alertsEnabled": True,
            "alertPrompt": "baseball playoffs",
            "selectedFeeds": [feed_id],
            "customFeeds": [{"name": "News", "url": feed_url}],
        },
        client=db,
    )

    article_event = {
        "id": "art-1",
        "link": "https://news.example.com/ai-order",
        "title": "New AI Safety Directive Released",
        "summary": "Federal agencies get new AI testing rules.",
        "text": "New AI Safety Directive Released\nFederal agencies get new AI testing rules.",
        "textSource": "article",
        "source": "News",
        "published": "2027-01-01",
        "feedUrls": [feed_url],
    }

    fake_batch = {
        "sentiment": "neutral",
        "score": 0.1,
        "decisionModel": "gpt-6-luna",
        "users": {
            "u1": {"matchProbability": 0.93, "urgency": "high", "urgencyScore": 1.88},
            "u2": {"matchProbability": 0.02, "urgency": "low", "urgencyScore": 0.05},
        },
    }

    with (
        patch("contentfirewall.relay.decisions.evaluate_article_for_users", return_value=fake_batch) as mock_batch,
        patch("contentfirewall.relay.decisions.summarize_alert_match", return_value="AI directive summary") as mock_sum,
    ):
        res = relay.process_ingested_article_event(article_event, provider="openai", db_client=db, bus=bus)

    assert res["candidateUsers"] == 2
    assert res["alertsCreated"] == 1
    assert res["eventsPublished"] == 1
    mock_batch.assert_called_once()
    mock_sum.assert_called_once()  # Only matched user u1 summarized!

    assert len(bus.events) == 1
    assert bus.events[0]["topic"] == event_bus.alerts_matched_topic_name()
    assert bus.events[0]["payload"]["userId"] == "u1"
    assert bus.events[0]["payload"]["deliveryTier"] == "push"


def test_publish_channels_fcm_and_webhook_including_retry_on_500():
    db = FakeFirestore()
    firestore_db.save_user_preferences(
        "u1",
        {
            "alertsEnabled": True,
            "alertPrompt": "policy",
            "webhookEnabled": True,
            "webhookUrl": "https://hooks.example.com/services/test",
        },
        client=db,
    )
    firestore_db.register_device_token("u1", "tok-good", client=db)
    firestore_db.register_device_token("u1", "tok-stale", client=db)
    alert_record, _ = firestore_db.create_alert(
        "u1",
        {
            "id": "a1",
            "title": "Policy Update",
            "link": "https://news.example.com/p1",
            "summary": "Summary text",
            "source": "News",
            "urgency": "high",
            "matchProbability": 0.91,
            "deliveryTier": "push",
        },
        client=db,
    )
    wire_alert = {k: v for k, v in alert_record.items() if k != "expiresAt"}
    alert_event = {"userId": "u1", "deliveryTier": "push", "alert": wire_alert}

    # 1. FCM channel delivers to good token & cleans stale token
    def fake_fcm(tok, alert):
        if tok == "tok-stale":
            return fcm.DeliveryResult(token=tok, ok=False, unregistered=True, error="UNREGISTERED")
        return fcm.DeliveryResult(token=tok, ok=True, message_id="m/1")

    fcm_res = channels.deliver_fcm_channel(alert_event, db_client=db, fcm_sender=fake_fcm)
    assert fcm_res["status"] == "sent"
    assert firestore_db.list_device_tokens("u1", client=db) == ["tok-good"]

    # 2. Webhook channel delivers 200 OK with Slack/Discord/alert fields
    ok_resp = MagicMock(status_code=200)
    mock_post = MagicMock(return_value=ok_resp)
    wh_res = channels.deliver_webhook_channel(alert_event, db_client=db, http_post=mock_post)
    assert wh_res["status"] == "sent"
    sent_json = mock_post.call_args.kwargs["json"]
    assert "text" in sent_json and "content" in sent_json and sent_json["alert"]["id"] == "a1"

    # 3. Webhook channel raises WebhookDeliveryError on 503 (for Pub/Sub retry)
    err_resp = MagicMock(status_code=503)
    with pytest.raises(channels.WebhookDeliveryError):
        channels.deliver_webhook_channel(alert_event, db_client=db, http_post=MagicMock(return_value=err_resp))


def test_alerts_service_pubsub_push_endpoints():
    db = FakeFirestore()
    bus = event_bus.InMemoryEventBus()
    firestore_db.save_user_preferences(
        "u1",
        {
            "alertsEnabled": True,
            "alertPrompt": "energy",
            "webhookEnabled": True,
            "webhookUrl": "https://hooks.example.com/hook",
        },
        client=db,
    )
    firestore_db.register_device_token("u1", "tok-1", client=db)
    firestore_db.create_alert(
        "u1",
        {"id": "a1", "title": "Grid Update", "link": "https://news.example.com/g1", "deliveryTier": "push"},
        client=db,
    )

    ok_post = MagicMock(return_value=MagicMock(status_code=200))
    ok_fcm = lambda tok, alert: fcm.DeliveryResult(token=tok, ok=True, message_id="m/1")

    app = alerts_service.create_alerts_app(
        provider="openai",
        db_client=db,
        bus=bus,
        fcm_sender=ok_fcm,
        http_post=ok_post,
        require_auth=False,
    )
    client = TestClient(app)

    # Relay endpoint
    with patch("contentfirewall.relay.feed.fetch_entries", return_value=[]):
        r_relay = client.post("/tasks/relay-feeds", json={})
        assert r_relay.status_code == 200
        assert r_relay.json()["status"] == "completed"

    # FCM push endpoint
    alert_event = {"userId": "u1", "deliveryTier": "push", "alert": {"id": "a1", "title": "Grid Update", "link": "https://news.example.com/g1"}}
    r_fcm = client.post("/pubsub/channels/fcm", json=_make_pubsub_envelope(alert_event))
    assert r_fcm.status_code == 200
    assert r_fcm.json()["status"] == "sent"

    # Webhook push endpoint
    r_wh = client.post("/pubsub/channels/webhook", json=_make_pubsub_envelope(alert_event))
    assert r_wh.status_code == 200
    assert r_wh.json()["status"] == "sent"

    # Transient 500 on webhook returns 500 so Pub/Sub retries
    app_retry = alerts_service.create_alerts_app(
        provider="openai",
        db_client=db,
        http_post=MagicMock(return_value=MagicMock(status_code=502)),
        require_auth=False,
    )
    assert TestClient(app_retry).post("/pubsub/channels/webhook", json=_make_pubsub_envelope(alert_event)).status_code == 500


def test_batched_decision_api_parses_multi_user_response():
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "model": "gpt-6-luna",
        "answers": [
            {
                "type": "choice",
                "name": "sentiment",
                "choice": "positive",
                "probabilities": [
                    {"value": "positive", "probability": 0.8},
                    {"value": "neutral", "probability": 0.15},
                    {"value": "negative", "probability": 0.05},
                ],
            },
            {"type": "predicate", "name": "match_0", "probability": 0.91},
            {"type": "score", "name": "urgency_0", "score": 1.8, "probabilities": [{"label": "high", "probability": 0.85}]},
            {"type": "predicate", "name": "match_1", "probability": 0.12},
            {"type": "score", "name": "urgency_1", "score": 0.2, "probabilities": [{"label": "low", "probability": 0.9}]},
        ],
    }
    with patch("contentfirewall.decisions.requests.post", return_value=fake_resp):
        out = decisions.evaluate_article_for_users(
            "Clean energy breakthrough announced",
            [("u1", "clean energy"), ("u2", "basketball")],
            api_key="sk-test",
        )
    assert out["sentiment"] == "positive"
    assert out["users"]["u1"]["matchProbability"] == 0.91
    assert out["users"]["u1"]["urgency"] == "high"
    assert out["users"]["u2"]["matchProbability"] == 0.12
    assert out["users"]["u2"]["urgency"] == "low"
