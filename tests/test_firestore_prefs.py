from unittest.mock import MagicMock
from fastapi.testclient import TestClient

from contentfirewall import firestore_db, web
from contentfirewall.auth import AuthenticatedUser, require_authenticated_user, verify_google_id_token


def test_default_preferences_when_doc_not_exists():
    mock_doc = MagicMock()
    mock_doc.exists = False

    mock_doc_ref = MagicMock()
    mock_doc_ref.get.return_value = mock_doc

    mock_collection = MagicMock()
    mock_collection.document.return_value = mock_doc_ref

    mock_client = MagicMock()
    mock_client.collection.return_value = mock_collection

    prefs = firestore_db.get_user_preferences("user123", client=mock_client)
    assert prefs["personalizationEnabled"] is False
    assert prefs["batchSize"] == 5


def test_save_user_preferences_cleans_and_merges():
    mock_doc_ref = MagicMock()
    mock_collection = MagicMock()
    mock_collection.document.return_value = mock_doc_ref
    mock_client = MagicMock()
    mock_client.collection.return_value = mock_collection

    input_prefs = {
        "personalizationEnabled": True,
        "personalizationPrompt": "  AI and robotics  ",
        "batchSize": 100,  # Should clamp to 50
    }
    saved = firestore_db.save_user_preferences(
        user_id="user123",
        preferences=input_prefs,
        email="test@example.com",
        display_name="Test User",
        client=mock_client,
    )

    assert saved["personalizationEnabled"] is True
    assert saved["personalizationPrompt"] == "AI and robotics"
    assert saved["batchSize"] == 50
    mock_doc_ref.set.assert_called_once()


def test_api_preferences_routes():
    app = web.create_app(provider="ollama")

    fake_user = AuthenticatedUser(user_id="user_abc", email="abc@example.com", display_name="Abc")
    app.dependency_overrides[require_authenticated_user] = lambda: fake_user

    client = TestClient(app)

    # 1. GET feeds (requires auth)
    feeds_res = client.get("/api/feeds")
    assert feeds_res.status_code == 200
    assert "feeds" in feeds_res.json()

    # 2. GET preferences
    res = client.get("/api/preferences")
    assert res.status_code == 200
    assert "personalizationEnabled" in res.json()

    # 3. PUT preferences
    update_res = client.put(
        "/api/preferences",
        json={"personalizationEnabled": True, "personalizationPrompt": "Robotics"},
    )
    assert update_res.status_code == 200
    data = update_res.json()
    assert data["personalizationEnabled"] is True
    assert data["personalizationPrompt"] == "Robotics"


def test_unauthenticated_request_rejected():
    app = web.create_app(provider="ollama")
    client = TestClient(app)

    # All API endpoints reject without token
    assert client.get("/api/feeds").status_code == 401
    assert client.get("/api/preferences").status_code == 401
    assert client.put("/api/preferences", json={}).status_code == 401
    assert client.get("/api/articles").status_code == 401
