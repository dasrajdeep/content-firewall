from unittest.mock import MagicMock, patch

from contentfirewall import fcm


class _FakeCreds:
    valid = True
    token = "fake-access-token"

    def refresh(self, request):
        self.token = "refreshed-token"


def test_build_alert_message_shapes_high_priority_data_payload():
    msg = fcm.build_alert_message(
        "dev-token-1",
        {
            "id": "alert123",
            "title": "Major AI release",
            "summary": "A summary of the article",
            "link": "https://example.com/ai",
            "source": "Tech News",
            "sentiment": "positive",
            "score": 0.75,
            "published": "2026-12-31",
            "createdAt": "2026-12-31T18:00:00+00:00",
        },
    )
    assert msg["message"]["token"] == "dev-token-1"
    assert msg["message"]["android"]["priority"] == "HIGH"
    data = msg["message"]["data"]
    assert data["type"] == "news_alert"
    assert data["alertId"] == "alert123"
    assert data["score"] == "0.75"
    assert data["link"] == "https://example.com/ai"


def test_send_alert_notification_success():
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {"name": "projects/demo-fcm-project/messages/0:1234"}

    with patch("contentfirewall.fcm.requests.post", return_value=fake_resp) as mock_post:
        res = fcm.send_alert_notification(
            "tok-abc",
            {"id": "a1", "title": "Headline", "link": "https://example.com/1"},
            fcm_project_id="demo-fcm-project",
            credentials=_FakeCreds(),
        )

    assert res.ok is True
    assert res.unregistered is False
    assert res.message_id == "projects/demo-fcm-project/messages/0:1234"
    called_url = mock_post.call_args.args[0]
    assert called_url == "https://fcm.googleapis.com/v1/projects/demo-fcm-project/messages:send"


def test_send_alert_notification_detects_unregistered_token():
    fake_resp = MagicMock()
    fake_resp.status_code = 404
    fake_resp.json.return_value = {
        "error": {
            "code": 404,
            "message": "Requested entity was not found.",
            "status": "NOT_FOUND",
            "details": [
                {
                    "@type": "type.googleapis.com/google.firebase.fcm.v1.FcmError",
                    "errorCode": "UNREGISTERED",
                }
            ],
        }
    }

    with patch("contentfirewall.fcm.requests.post", return_value=fake_resp):
        res = fcm.send_alert_notification(
            "stale-tok",
            {"id": "a1", "title": "Headline", "link": "https://example.com/1"},
            fcm_project_id="demo-fcm-project",
            credentials=_FakeCreds(),
        )

    assert res.ok is False
    assert res.unregistered is True
    assert "UNREGISTERED" in (res.error or "")


def test_send_alert_notification_missing_project_id():
    with patch("contentfirewall.fcm.get_cloud_config", return_value=None):
        res = fcm.send_alert_notification(
            "tok",
            {"id": "a1", "title": "Headline"},
            fcm_project_id=None,
            credentials=_FakeCreds(),
        )
    assert res.ok is False
    assert "FCM_PROJECT_ID" in (res.error or "")
