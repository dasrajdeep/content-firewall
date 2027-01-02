from unittest.mock import MagicMock, patch

import pytest

from contentfirewall import extract, feed


@pytest.mark.parametrize(
    "url",
    [
        "https://www.example.gov/news/article",
        "https://agency.mil/releases/1",
        "https://www.service.gov.uk/guidance",
        "https://portal.gov.in/notice",
        "https://www.gob.mx/prensa",
        "https://www.gouv.fr/actualites",
        "https://www.canada.gc.ca/news",
        "https://courts.fed.us/notice",
        "https://www.state.ca.us/news",
    ],
)
def test_is_government_url_detects_government_domains(url):
    assert extract.is_government_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/news",
        "https://www.reuters.com/world/us",
        "https://www.govtech.com/policy",
        "https://militarytimes.com/news",
        "",
    ],
)
def test_is_government_url_allows_non_government_domains(url):
    assert extract.is_government_url(url) is False


def test_fetch_article_never_requests_direct_government_url():
    with patch("contentfirewall.extract.requests.get") as mock_get:
        assert extract.fetch_article("https://www.agency.gov/press-release-1") is None
    mock_get.assert_not_called()


def test_fetch_article_blocks_google_news_resolving_to_government_url():
    with (
        patch("contentfirewall.extract.resolve_google_news_url", return_value="https://www.agency.gov/release"),
        patch("contentfirewall.extract.requests.get") as mock_get,
    ):
        assert extract.fetch_article("https://news.google.com/rss/articles/CBMiTest") is None
    mock_get.assert_not_called()


def test_fetch_article_blocks_redirect_into_government_url():
    redirect_resp = MagicMock()
    redirect_resp.status_code = 302
    redirect_resp.headers = {"Location": "https://www.agency.gov/final-page"}

    with patch("contentfirewall.extract.requests.get", return_value=redirect_resp) as mock_get:
        assert extract.fetch_article("https://short.example.com/r/123") is None
    # Called only once for the initial non-gov URL; never followed into .gov
    assert mock_get.call_count == 1
    assert mock_get.call_args.kwargs["allow_redirects"] is False


def test_validate_webhook_url_blocks_government_and_private_urls():
    assert feed.validate_webhook_url("https://hooks.example.com/services/abc") == "https://hooks.example.com/services/abc"
    for bad in ("https://api.agency.gov/hook", "http://127.0.0.1:8080/hook", "http://169.254.169.254/latest"):
        with pytest.raises(ValueError):
            feed.validate_webhook_url(bad)
