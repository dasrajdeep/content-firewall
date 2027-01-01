from unittest.mock import patch

from fastapi.testclient import TestClient

from contentfirewall import alerts, alerts_service, fcm, feed, firestore_db, web
from contentfirewall.auth import AuthenticatedUser, require_authenticated_user


class AlreadyExists(Exception):
    pass


class FakeDocSnapshot:
    def __init__(self, doc_id: str, data: dict | None, ref=None):
        self.id = doc_id
        self._data = data
        self.reference = ref

    @property
    def exists(self) -> bool:
        return self._data is not None

    def to_dict(self) -> dict | None:
        return dict(self._data) if self._data is not None else None


class FakeDocRef:
    def __init__(self, store: dict, path: tuple[str, ...]):
        self._store = store
        self._path = path
        self.id = path[-1]

    def get(self) -> FakeDocSnapshot:
        return FakeDocSnapshot(self.id, self._store.get(self._path), ref=self)

    def set(self, payload: dict, merge: bool = False):
        if merge and self._path in self._store:
            current = dict(self._store[self._path])
            for key, val in payload.items():
                if isinstance(val, dict) and isinstance(current.get(key), dict):
                    merged = dict(current[key])
                    merged.update(val)
                    current[key] = merged
                else:
                    current[key] = val
            self._store[self._path] = current
        else:
            self._store[self._path] = dict(payload)

    def create(self, payload: dict):
        if self._path in self._store:
            raise AlreadyExists(f"Document {self._path} already exists")
        self._store[self._path] = dict(payload)

    def delete(self):
        self._store.pop(self._path, None)

    def collection(self, name: str):
        return FakeCollection(self._store, self._path + (name,))


class FakeQuery:
    def __init__(self, col: "FakeCollection", filters=None, order_field=None, descending=False, limit_n=None):
        self._col = col
        self._filters = list(filters or [])
        self._order_field = order_field
        self._descending = descending
        self._limit_n = limit_n

    def where(self, *args, filter=None):
        if filter is not None:
            field_path = filter.field_path
            op = filter.op_string
            value = filter.value
        else:
            field_path, op, value = args
        return FakeQuery(
            self._col,
            self._filters + [(field_path, op, value)],
            self._order_field,
            self._descending,
            self._limit_n,
        )

    def order_by(self, field: str, direction="ASCENDING"):
        desc = str(direction).upper() == "DESCENDING"
        return FakeQuery(self._col, self._filters, field, desc, self._limit_n)

    def limit(self, n: int):
        return FakeQuery(self._col, self._filters, self._order_field, self._descending, n)

    def _matches(self, data: dict, field_path: str, op: str, value) -> bool:
        cur = data
        for part in field_path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return False
            cur = cur[part]
        if op == "==":
            return cur == value
        return False

    def stream(self):
        prefix = self._col._path
        snaps = []
        for path, data in list(self._col._store.items()):
            if len(path) == len(prefix) + 1 and path[:-1] == prefix:
                if all(self._matches(data, fp, op, val) for fp, op, val in self._filters):
                    snaps.append(FakeDocSnapshot(path[-1], data, ref=FakeDocRef(self._col._store, path)))
        if self._order_field:
            snaps.sort(
                key=lambda s: (s.to_dict() or {}).get(self._order_field, ""),
                reverse=self._descending,
            )
        if self._limit_n is not None:
            snaps = snaps[: self._limit_n]
        return snaps


class FakeCollection:
    def __init__(self, store: dict, path: tuple[str, ...]):
        self._store = store
        self._path = path

    def document(self, doc_id: str) -> FakeDocRef:
        return FakeDocRef(self._store, self._path + (doc_id,))

    def where(self, *args, filter=None):
        return FakeQuery(self).where(*args, filter=filter)

    def order_by(self, field: str, direction="ASCENDING"):
        return FakeQuery(self).order_by(field, direction=direction)

    def stream(self):
        return FakeQuery(self).stream()


class FakeFirestore:
    def __init__(self):
        self.store: dict[tuple[str, ...], dict] = {}

    def collection(self, name: str) -> FakeCollection:
        return FakeCollection(self.store, (name,))


def test_should_trigger_alert_evaluation_transitions():
    base = dict(firestore_db.DEFAULT_PREFERENCES)
    # Disabled -> disabled: no trigger
    assert alerts.should_trigger_alert_evaluation(base, base) is False

    # Enabled with empty prompt: no trigger
    assert alerts.should_trigger_alert_evaluation(base, {**base, "alertsEnabled": True, "alertPrompt": "   "}) is False

    # Disabled -> enabled with prompt: triggers
    enabled = {**base, "alertsEnabled": True, "alertPrompt": "AI breakthroughs"}
    assert alerts.should_trigger_alert_evaluation(base, enabled) is True

    # Unrelated UI flag change (debugMode): no trigger
    assert alerts.should_trigger_alert_evaluation(enabled, {**enabled, "debugMode": True}) is False

    # Prompt changed: triggers
    assert alerts.should_trigger_alert_evaluation(enabled, {**enabled, "alertPrompt": "semiconductors"}) is True

    # Selected feeds changed: triggers
    assert alerts.should_trigger_alert_evaluation(enabled, {**enabled, "selectedFeeds": ["google", "vox"]}) is True

    # Region changed: triggers
    assert alerts.should_trigger_alert_evaluation(enabled, {**enabled, "region": "IN"}) is True


def test_evaluate_user_alerts_end_to_end_dedup_and_token_cleanup():
    db = FakeFirestore()
    firestore_db.save_user_preferences(
        "user1",
        {
            "alertsEnabled": True,
            "alertPrompt": "AI regulation",
            "selectedFeeds": ["google"],
            "region": "US",
        },
        client=db,
    )
    firestore_db.register_device_token("user1", "good-token", client=db)
    firestore_db.register_device_token("user1", "stale-token", client=db)

    entries = [
        feed.Entry("EU passes AI regulation", "https://example.com/a1", "2026-12-31", "Reuters", "Snippet 1"),
        feed.Entry("Borderline AI standards note", "https://example.com/a2", "2026-12-31", "Vox", "Snippet 2"),
        feed.Entry("Local sports update", "https://example.com/a3", "2026-12-31", "ESPN", "Snippet 3"),
    ]

    def fake_decision(text, prompt, model=None):
        if "EU passes AI regulation" in text:
            return {
                "matchProbability": 0.94,
                "sentiment": "neutral",
                "score": 0.1,
                "urgency": "high",
                "urgencyScore": 1.85,
                "decisionModel": "gpt-6-luna",
            }
        if "Borderline AI" in text:
            return {
                "matchProbability": 0.62,
                "sentiment": "neutral",
                "score": 0.0,
                "urgency": "medium",
                "urgencyScore": 1.0,
                "decisionModel": "gpt-6-luna",
            }
        return {
            "matchProbability": 0.04,
            "sentiment": "positive",
            "score": 0.5,
            "urgency": "low",
            "urgencyScore": 0.1,
            "decisionModel": "gpt-6-luna",
        }

    sent_calls = []

    def fake_fcm_sender(token: str, alert_record: dict) -> fcm.DeliveryResult:
        sent_calls.append((token, alert_record["title"]))
        if token == "stale-token":
            return fcm.DeliveryResult(token=token, ok=False, unregistered=True, error="UNREGISTERED")
        return fcm.DeliveryResult(token=token, ok=True, message_id="msg/1")

    with (
        patch("contentfirewall.alerts.feed.fetch_merged_entries", return_value=entries),
        patch("contentfirewall.alerts.pipeline._article_text", return_value=(None, 5, False)),
        patch("contentfirewall.alerts.decisions.evaluate_article_decision", side_effect=fake_decision) as mock_dec,
        patch("contentfirewall.alerts.decisions.summarize_alert_match", return_value="Concise alert summary") as mock_sum,
    ):
        # First run: evaluates all 3 via Decisions API; 1 push, 1 inbox_only, 1 ignored (only 2 summarized!)
        summary1 = alerts.evaluate_user_alerts(
            "user1",
            provider="openai",
            db_client=db,
            fcm_sender=fake_fcm_sender,
        )
        assert summary1["status"] == "completed"
        assert summary1["decisionModel"] == "gpt-6-luna"
        assert summary1["evaluated"] == 3
        assert summary1["matched"] == 2
        assert summary1["alertsCreated"] == 2
        assert summary1["inboxOnlyAlerts"] == 1
        assert summary1["notificationsSent"] == 1
        assert mock_dec.call_count == 3
        assert mock_sum.call_count == 2  # Sports article was NOT summarized
        assert firestore_db.list_device_tokens("user1", client=db) == ["good-token"]

        stored = {a["title"]: a for a in firestore_db.list_user_alerts("user1", client=db)}
        assert len(stored) == 2
        assert stored["EU passes AI regulation"]["pushStatus"] == "sent"
        assert stored["EU passes AI regulation"]["deliveryTier"] == "push"
        assert stored["EU passes AI regulation"]["matchProbability"] == 0.94
        assert stored["EU passes AI regulation"]["urgency"] == "high"
        assert stored["Borderline AI standards note"]["pushStatus"] == "inbox_only"
        assert stored["Borderline AI standards note"]["deliveryTier"] == "inbox_only"

        # Second run with same prompt: all 3 articles skipped via evaluated_articles cache
        summary2 = alerts.evaluate_user_alerts(
            "user1",
            provider="openai",
            db_client=db,
            fcm_sender=fake_fcm_sender,
        )
        assert summary2["evaluated"] == 0
        assert summary2["skippedCached"] == 3
        assert summary2["alertsCreated"] == 0
        assert mock_dec.call_count == 3  # No additional Decisions API calls

        # Update prompt -> fresh prompt hash re-evaluates current RSS articles
        firestore_db.save_user_preferences(
            "user1",
            {
                "alertsEnabled": True,
                "alertPrompt": "AI policy updates",
                "selectedFeeds": ["google"],
                "region": "US",
            },
            client=db,
        )
        summary3 = alerts.evaluate_user_alerts(
            "user1",
            provider="openai",
            db_client=db,
            fcm_sender=fake_fcm_sender,
        )
        assert summary3["evaluated"] == 3
        assert summary3["alertsCreated"] == 2
        assert mock_dec.call_count == 6


def test_evaluate_user_alerts_respects_notification_cap():
    db = FakeFirestore()
    firestore_db.save_user_preferences(
        "user1",
        {"alertsEnabled": True, "alertPrompt": "tech"},
        client=db,
    )
    firestore_db.register_device_token("user1", "tok1", client=db)
    entries = [
        feed.Entry(f"Tech story {i}", f"https://example.com/{i}", "2026-12-31", "Tech", "Body")
        for i in range(4)
    ]

    def fake_decision(text, prompt, model=None):
        return {
            "matchProbability": 0.95,
            "sentiment": "positive",
            "score": 0.5,
            "urgency": "high",
            "urgencyScore": 1.9,
            "decisionModel": "gpt-6-luna",
        }

    send_count = 0

    def fake_sender(token, alert):
        nonlocal send_count
        send_count += 1
        return fcm.DeliveryResult(token=token, ok=True, message_id=f"m/{send_count}")

    with (
        patch("contentfirewall.alerts.feed.fetch_merged_entries", return_value=entries),
        patch("contentfirewall.alerts.pipeline._article_text", return_value=(None, 5, False)),
        patch("contentfirewall.alerts.decisions.evaluate_article_decision", side_effect=fake_decision),
        patch("contentfirewall.alerts.decisions.summarize_alert_match", return_value="Summary"),
    ):
        summary = alerts.evaluate_user_alerts(
            "user1",
            provider="openai",
            db_client=db,
            fcm_sender=fake_sender,
            max_notifications=2,
        )
    assert summary["alertsCreated"] == 4
    assert summary["notificationsSent"] == 2
    assert send_count == 2


def test_evaluate_user_alerts_non_decision_fallback_path():
    db = FakeFirestore()
    firestore_db.save_user_preferences(
        "user1",
        {"alertsEnabled": True, "alertPrompt": "robotics"},
        client=db,
    )
    entries = [feed.Entry("Robotics boom", "https://example.com/r1", "2026-12-31", "Tech", "Body")]

    def fake_cloud(entry, model, hint, cache, provider):
        return {
            "title": entry.title,
            "link": entry.link,
            "published": entry.published,
            "source": entry.source,
            "summary": "Summary",
            "sentiment": "positive",
            "score": 0.6,
            "rationale": "Matches robotics",
            "image": None,
            "matches": True,
            "error": None,
        }

    with (
        patch("contentfirewall.alerts.feed.fetch_merged_entries", return_value=entries),
        patch("contentfirewall.alerts.pipeline._analyze_cloud_entry", side_effect=fake_cloud),
    ):
        summary = alerts.evaluate_user_alerts(
            "user1",
            provider="gemini",
            db_client=db,
        )
    assert summary["alertsCreated"] == 1
    assert summary["notificationsSent"] == 0  # no tokens registered


def test_alerts_worker_service_routes():
    db = FakeFirestore()
    firestore_db.save_user_preferences(
        "user1",
        {"alertsEnabled": True, "alertPrompt": "energy"},
        client=db,
    )
    app = alerts_service.create_alerts_app(provider="openai", db_client=db)
    client = TestClient(app)

    assert client.get("/").json() == {"status": "ok", "service": "contentfirewall-alerts"}
    assert client.post("/tasks/evaluate-user", json={}).status_code == 400

    with patch("contentfirewall.alerts.feed.fetch_merged_entries", return_value=[]):
        res_user = client.post("/tasks/evaluate-user", json={"userId": "user1", "trigger": "settings_updated"})
        assert res_user.status_code == 200
        assert res_user.json()["userId"] == "user1"
        assert res_user.json()["status"] == "completed"

        res_all = client.post("/tasks/evaluate-all", json={})
        assert res_all.status_code == 200
        assert res_all.json()["usersProcessed"] == 1


def test_main_api_alert_and_device_endpoints_and_trigger():
    db = FakeFirestore()
    app = web.create_app(provider="openai")
    fake_user = AuthenticatedUser(user_id="user_xyz", email="xyz@example.com", display_name="XYZ")
    app.dependency_overrides[require_authenticated_user] = lambda: fake_user
    client = TestClient(app)

    with (
        patch("contentfirewall.firestore_db.get_firestore_client", return_value=db),
        patch("contentfirewall.alerts.enqueue_user_alert_evaluation", return_value=True) as mock_enqueue,
    ):
        # Register FCM token
        r_reg = client.post("/api/devices/fcm-token", json={"token": "fcm-tok-123", "platform": "android"})
        assert r_reg.status_code == 200
        assert firestore_db.list_device_tokens("user_xyz", client=db) == ["fcm-tok-123"]

        # Update preferences with alerts enabled -> triggers enqueue
        r_pref = client.put(
            "/api/preferences",
            json={
                "alertsEnabled": True,
                "alertPrompt": "semiconductor supply chain",
                "selectedFeeds": ["google"],
                "region": "US",
            },
        )
        assert r_pref.status_code == 200
        body = r_pref.json()
        assert body["alertsEnabled"] is True
        assert body["alertPrompt"] == "semiconductor supply chain"
        assert body["alertEvaluationTriggered"] is True
        mock_enqueue.assert_called_once_with("user_xyz", trigger="settings_updated")

        # Seed an alert and verify GET / read / read-all
        firestore_db.create_alert(
            "user_xyz",
            {
                "id": "alert-1",
                "title": "Chip plant announced",
                "link": "https://example.com/chip",
                "source": "Reuters",
                "summary": "New fab",
                "prompt": "semiconductor supply chain",
                "promptHash": "abc",
                "read": False,
            },
            client=db,
        )
        r_alerts = client.get("/api/alerts")
        assert r_alerts.status_code == 200
        assert r_alerts.json()["unreadCount"] == 1
        assert len(r_alerts.json()["alerts"]) == 1

        r_read = client.post("/api/alerts/alert-1/read")
        assert r_read.status_code == 200
        assert r_read.json()["updated"] is True
        assert client.get("/api/alerts").json()["unreadCount"] == 0

        # Unregister FCM token
        r_del = client.delete("/api/devices/fcm-token?token=fcm-tok-123")
        assert r_del.status_code == 200
        assert firestore_db.list_device_tokens("user_xyz", client=db) == []
