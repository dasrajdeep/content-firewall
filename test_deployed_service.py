#!/usr/bin/env python3
"""CLI test script to verify the live deployed Cloud Run API service.

Tests:
1. Health check (GET /)
2. Unauthenticated request rejection (401 Unauthorized)
3. Authenticated feeds catalog (GET /api/feeds)
4. Authenticated preferences read & write (GET/PUT /api/preferences)
5. Authenticated NDJSON article streaming with OpenAI analysis (GET /api/articles)

Usage:
    python test_deployed_service.py --url https://contentfirewall-xxx.a.run.app --token <GOOGLE_ID_TOKEN>
    python test_deployed_service.py --url https://contentfirewall-xxx.a.run.app  # tests health & 401 checks only
"""

import argparse
import json
import sys
import urllib.error
import urllib.request

from contentfirewall.cloud_config import get_cloud_config


class Colors:
    GREEN = "\033[92m"
    RED = "\033[91m"
    YELLOW = "\033[93m"
    CYAN = "\033[96m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


def log_pass(msg: str):
    print(f"[{Colors.GREEN}PASS{Colors.RESET}] {msg}")


def log_fail(msg: str):
    print(f"[{Colors.RED}FAIL{Colors.RESET}] {msg}")


def log_info(msg: str):
    print(f"[{Colors.CYAN}INFO{Colors.RESET}] {msg}")


def log_warn(msg: str):
    print(f"[{Colors.YELLOW}WARN{Colors.RESET}] {msg}")


def http_request(url: str, method: str = "GET", headers: dict | None = None, data: dict | None = None):
    headers = headers or {}
    encoded_data = None
    if data is not None:
        encoded_data = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(url, data=encoded_data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.getcode(), resp.headers, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8")
    except Exception as e:
        return None, {}, str(e)


def main():
    parser = argparse.ArgumentParser(description="Test deployed Content Firewall Cloud Run service.")
    parser.add_argument(
        "--url",
        default=get_cloud_config("CLOUD_RUN_BASE_URL"),
        help="Base URL of deployed service (defaults to CLOUD_RUN_BASE_URL in cloud.config)",
    )
    parser.add_argument("--token", default=None, help="Google ID token (JWT) for authenticated endpoint testing")
    args = parser.parse_args()

    if not args.url:
        parser.error("Provide --url or set CLOUD_RUN_BASE_URL in cloud.config")

    base_url = args.url.rstrip("/")
    token = args.token
    failures = 0

    print(f"\n{Colors.BOLD}=== Testing Live Service: {base_url} ==={Colors.RESET}\n")

    # 1. Health check
    log_info("Testing health check (GET /)...")
    status, _, body = http_request(f"{base_url}/")
    if status == 200 and "contentfirewall-api" in body:
        log_pass("Root health endpoint responded 200 OK")
    else:
        log_fail(f"Health check failed (HTTP {status}): {body}")
        failures += 1

    # 2. Unauthenticated requests must return 401
    log_info("Testing unauthenticated protection on /api/feeds (must be 401)...")
    status, _, _ = http_request(f"{base_url}/api/feeds")
    if status == 401:
        log_pass("/api/feeds correctly rejected unauthenticated request with 401 Unauthorized")
    else:
        log_fail(f"/api/feeds returned unexpected HTTP {status} (expected 401)")
        failures += 1

    log_info("Testing unauthenticated protection on /api/articles (must be 401)...")
    status, _, _ = http_request(f"{base_url}/api/articles?limit=1")
    if status == 401:
        log_pass("/api/articles correctly rejected unauthenticated request with 401 Unauthorized")
    else:
        log_fail(f"/api/articles returned unexpected HTTP {status} (expected 401)")
        failures += 1

    if not token:
        log_warn("\nNo --token provided. Skipping authenticated tests (feeds, preferences, article streaming).")
        log_info("To run full tests: python test_deployed_service.py --url <URL> --token <GOOGLE_ID_TOKEN>")
        sys.exit(failures)

    auth_headers = {"Authorization": f"Bearer {token}"}

    # 3. Authenticated feeds catalog
    log_info("Testing authenticated feeds catalog (GET /api/feeds)...")
    status, _, body = http_request(f"{base_url}/api/feeds", headers=auth_headers)
    if status == 200:
        try:
            parsed = json.loads(body)
            feed_count = len(parsed.get("feeds", []))
            log_pass(f"Feeds catalog retrieved successfully ({feed_count} feeds available)")
        except Exception:
            log_fail(f"Invalid JSON returned from /api/feeds: {body}")
            failures += 1
    else:
        log_fail(f"Failed to fetch feeds (HTTP {status}): {body}")
        failures += 1

    # 4. Authenticated preferences read & write
    log_info("Testing preferences read (GET /api/preferences)...")
    status, _, body = http_request(f"{base_url}/api/preferences", headers=auth_headers)
    if status == 200:
        log_pass("Preferences read successfully from Firestore")
    else:
        log_fail(f"Failed to read preferences (HTTP {status}): {body}")
        failures += 1

    log_info("Testing preferences update (PUT /api/preferences)...")
    update_payload = {
        "personalizationEnabled": True,
        "personalizationPrompt": "Automated deployment test prompt",
        "batchSize": 5,
        "showDiagnostics": True,
    }
    status, _, body = http_request(f"{base_url}/api/preferences", method="PUT", headers=auth_headers, data=update_payload)
    if status == 200:
        try:
            saved = json.loads(body)
            if saved.get("personalizationPrompt") == "Automated deployment test prompt":
                log_pass("Preferences updated and persisted to Firestore successfully")
            else:
                log_fail(f"Preference update returned unexpected payload: {body}")
                failures += 1
        except Exception:
            log_fail(f"Invalid JSON returned from PUT /api/preferences: {body}")
            failures += 1
    else:
        log_fail(f"Failed to update preferences (HTTP {status}): {body}")
        failures += 1

    # 5. Authenticated article stream with OpenAI analysis
    log_info("Testing NDJSON article streaming with OpenAI analysis (GET /api/articles?limit=1)...")
    req = urllib.request.Request(f"{base_url}/api/articles?limit=1", headers=auth_headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as stream:
            lines = []
            for raw_line in stream:
                line_str = raw_line.decode("utf-8").strip()
                if line_str and not line_str.startswith(":"):
                    lines.append(line_str)
            if lines:
                first_article = json.loads(lines[0])
                if "fatal" in first_article:
                    log_fail(f"Stream yielded fatal error: {first_article['fatal']}")
                    failures += 1
                else:
                    title = first_article.get("title", "No Title")[:60]
                    sentiment = first_article.get("sentiment")
                    score = first_article.get("score")
                    llm_ms = first_article.get("llm_ms")
                    log_pass(f"Streamed 1 article with OpenAI analysis: '{title}...' [Sentiment: {sentiment}, Score: {score}, LLM: {llm_ms}ms]")
            else:
                log_fail("Stream closed without returning any articles")
                failures += 1
    except Exception as e:
        log_fail(f"Article streaming failed: {e}")
        failures += 1

    print(f"\n{Colors.BOLD}=== Test Results ==={Colors.RESET}")
    if failures == 0:
        print(f"{Colors.GREEN}{Colors.BOLD}All tests passed successfully!{Colors.RESET}\n")
    else:
        print(f"{Colors.RED}{Colors.BOLD}{failures} test(s) failed.{Colors.RESET}\n")
    sys.exit(failures)


if __name__ == "__main__":
    main()
