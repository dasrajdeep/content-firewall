# Content Firewall

Content Firewall fetches news articles from Google News and user-configured RSS/Atom feeds, extracts article text and lead images (while strictly refusing to HTML-scrape government websites), evaluates each article against **unified ACL-indexed Filtering Rules** (`allow`, `deny`, `alert` + a configurable catch-all **Default rule**) powered by **OpenAI Decisions API (`gpt-6-luna`)**, **OpenAI (`gpt-4o-mini`)**, **Google Gemini**, or **Ollama**, and delivers both an authenticated streaming news feed and an event-driven multi-channel alerting system to a Python CLI and a Kotlin/Jetpack Compose Android app (**MyNews**).

## Features

- **Unified ACL Filtering Rules (Personalization + Alerting)**:
  - Consolidates feed personalization and background alerting into one ordered ACL table (up to **20** rules per user, sorted ascending by numeric priority `1–9999`, first match wins) plus a configurable terminal **Default rule** (`allow` by default, or `deny` / `alert`):
    - **`allow`**: Show the article in your news feed (do not send an alert).
    - **`deny`**: Hide the article from your news feed **and** suppress alerts immediately (stops lower-priority rules).
    - **`alert`**: Show the article in your news feed (with an `ALERT` rule badge) **and** save to your Alerts inbox + dispatch to the rule's publish channels (`fcm`, `webhook`).
  - Batched evaluation via OpenAI's Decisions API (`POST /v1/decisions`, `gpt-6-luna`, `output_tokens: 0`) scores all active rule prompts in a single fast call; denied articles skip summarization completely.
- **Multi-feed ingestion & strict Government No-Scraping Guard**:
  - `google` (Google News regional edition `hl=en-{CC}&gl={CC}&ceid={CC}:en`) is the sole mandatory built-in feed.
  - All additional RSS/Atom feeds are user-configurable (up to 25 per account in Firestore `customFeeds`) with SSRF validation.
  - `extract.is_government_url()` strictly blocks HTML scraping of `*.gov`, `*.mil`, `*.fed.us`, `*.gc.ca`, `*.gov.<cc>`, `*.gob.<cc>`, `*.gouv.<cc>`, and `*.state.<st>.us` before request, after Google News link decoding, and across every redirect hop — government RSS items use only the published RSS title/snippet.
- **Event-driven Alert Bus with 30-day Retention (Kafka-pluggable)**:
  - Default `PubSubEventBus` on Google Cloud Pub/Sub (`contentfirewall-articles`, `contentfirewall-alerts-matched`, `contentfirewall-alerts-dlq` — all 30-day retention) with OIDC push subscriptions targeting scale-to-zero Cloud Run, plus Firestore 30-day TTL on `ingested_articles`, `alerts`, and `evaluated_articles`.
  - Optional drop-in `KafkaEventBus` (`EVENT_BUS_BACKEND=kafka`, `pip install 'contentfirewall[kafka]'`).
  - Decoupled publish channels: Android **FCM HTTP v1** push notifications (keyless ADC, cross-project IAM supported) and user-configured **Webhooks** (Slack, Discord, ntfy, or custom URLs).
- **Multi-provider LLM support**:
  - **OpenAI** (Cloud Run default): `gpt-6-luna` (`/v1/decisions`) for ACL triage + `gpt-4o-mini` (`/v1/responses`, `store=false`) for summaries.
  - **Google Gemini**: `gemini-3.8-flash` default.
  - **Ollama** (local CLI default): `gemma4:12b` (falls back to Gemini if unreachable at startup).
- **Structured Latency Metrics**:
  - Measures **feed fetch** (`feedFetchMs` / `feed_fetch_ms`), **decision evaluation** (`decisionMs` / `decision_ms`), and **summarization** (`summaryMs` / `summary_ms`) across the interactive feed, Pub/Sub relay/decision workers, Firestore alert records, Cloud Logging structured JSON (`jsonPayload.metricEvent`), and the Android diagnostics UI.
- **Hardened Authentication**:
  - `contentfirewall` enforces fail-closed Google ID token authentication + email allowlist on **every** route (including `/`) and disables `/docs`, `/redoc`, and `/openapi.json`.
  - `contentfirewall-alerts` enforces both Cloud Run IAM (`--no-allow-unauthenticated`) and app-level Google OIDC invoker verification.
- **Android client (`app/`)**:
  - Jetpack Compose + Material 3 app with Google Credential Manager Sign-In, proactive JWT expiry check + automatic re-authentication on `401`, full per-account preference isolation on sign-out/account switch, unified Filtering rules & Default rule editor, Alerts inbox with unread badge, grouped high-priority FCM notifications, and infinite scroll over NDJSON streams.

## Project Structure

```text
contentfirewall/
├── contentfirewall/          # Python backend, CLI, LLM providers, ACL & event bus
│   ├── acl.py                # Unified ACL Filtering Rules & Default rule evaluator
│   ├── decisions.py          # OpenAI Decisions API (gpt-6-luna) batched triage client
│   ├── event_bus.py          # Pluggable EventBus (Pub/Sub default, Kafka optional)
│   ├── relay.py              # Deduplicated RSS relay & batched multi-user decision consumer
│   ├── channels.py           # Decoupled FCM & Webhook publish channels
│   ├── alerts.py             # Immediate evaluation + 30d archive backfill & Cloud Tasks
│   ├── alerts_service.py     # IAM + OIDC-protected FastAPI alerts worker
│   ├── metrics.py            # Structured JSON latency metrics & percentile helpers
│   ├── fcm.py                # Keyless ADC FCM HTTP v1 client
│   ├── web.py                # Fail-closed Google ID token FastAPI streaming API
│   ├── auth.py               # Google ID token & OIDC invoker verification
│   ├── firestore_db.py       # Account-scoped Firestore persistence + 30d TTL
│   ├── feed.py               # Regional Google News & user-configurable RSS/Atom loader
│   ├── extract.py            # Google News link resolution, gov no-scrape guard, trafilatura
│   ├── cache.py              # In-memory session extraction cache
│   ├── pipeline.py           # Concurrent feed fetch + ACL + LLM analysis generator
│   ├── sentiment.py          # Ollama provider
│   ├── gemini.py             # Google Gemini provider
│   ├── openai_provider.py    # OpenAI provider
│   ├── cli.py                # CLI entry point (`contentfirewall` & `serve`)
│   └── benchmark.py          # Live RSS provider comparison CLI
├── app/                      # Kotlin / Jetpack Compose Android app ("MyNews")
├── benchmark/                # Saved dataset collector & latency benchmark scripts
├── tests/                    # Backend pytest suite
├── Dockerfile                # Shared container image (APP_MODULE selects web vs alerts)
├── deploy-cloud-run.{sh,ps1} # Deploy main `contentfirewall` Cloud Run API
├── deploy-alerts.{sh,ps1}    # Deploy `contentfirewall-alerts`, Pub/Sub, Scheduler, TTLs
├── cloud.config.example      # Template for local untracked cloud.config
├── test_deployed_service.py  # Live auth/IAM/endpoint verification script
└── DESIGN.md                 # Detailed architecture, mermaid diagram, and design notes
```

## Installation

Requires **Python 3.10+**.

```bash
# Core package + test dependencies
pip install -e ".[dev]"

# Optional extras (combine as needed)
pip install -e ".[gemini]"      # Google Gemini (google-genai, python-dotenv)
pip install -e ".[openai]"      # OpenAI + Firestore/Pub/Sub/Google auth
pip install -e ".[cloud]"       # Cloud Run backend + Pub/Sub + Cloud Tasks dependencies
pip install -e ".[kafka]"       # Optional Apache Kafka EventBus adapter (confluent-kafka)
pip install -e ".[benchmark]"   # Matplotlib plotting for dataset benchmarks
```

For local inference with Ollama, install [Ollama](https://ollama.com/) and pull the default model:

```bash
ollama pull gemma4:12b
```

## Configuration

Copy `.env.example` to `.env` for local API keys, and copy `cloud.config.example` to `cloud.config` for Google Cloud / OAuth / deployment settings (both `.env` and `cloud.config` are gitignored):

```env
GEMINI_API_KEY=
OPENAI_API_KEY=
```

### Environment Variables & `cloud.config`

Process environment variables take precedence over `cloud.config`.

| Variable | Description | Default |
| --- | --- | --- |
| `PROVIDER` | Default LLM provider (`ollama`, `gemini`, `openai`) | `openai` |
| `GOOGLE_CLIENT_ID` | Google OAuth 2.0 Web Client ID(s) (`;`-separated) for ID token audience verification and Android Sign-In | — |
| `ALLOWED_USERS` | Comma-separated allowlist of authorized user emails (fail-closed) | — |
| `GCP_PROJECT` / `GOOGLE_CLOUD_PROJECT` | Google Cloud project ID for Firestore, Pub/Sub, and deployment | active `gcloud` project |
| `GCP_REGION` | Cloud Run / Pub/Sub / Cloud Tasks / Scheduler region | `us-central1` |
| `CLOUD_RUN_SERVICE_NAME` | Main API Cloud Run service name | `contentfirewall` |
| `CLOUD_RUN_BASE_URL` | Deployed main API URL used by Android `BuildConfig` and `test_deployed_service.py` | `http://10.0.2.2:8000` |
| `ALERTS_SERVICE_NAME` | Alerts worker Cloud Run service name | `contentfirewall-alerts` |
| `ALERTS_SERVICE_URL` | Deployed alerts worker URL (invoked by Cloud Tasks / Scheduler / Pub/Sub) | — |
| `FIRESTORE_DATABASE` | Firestore database ID | `(default)` |
| `OPENAI_SECRET_NAME` | Secret Manager secret name holding `OPENAI_API_KEY` | — |
| `FCM_PROJECT_ID` | Firebase project ID for FCM HTTP v1 (may differ from `GCP_PROJECT` with cross-project IAM) | `GCP_PROJECT` |
| `EVENT_BUS_BACKEND` | Event bus adapter (`pubsub` or `kafka`) | `pubsub` |
| `RETENTION_DAYS` | Default retention in days for Pub/Sub topics and Firestore TTLs | `30` |
| `ALERT_USE_DECISION_MODEL` | Use OpenAI Decisions API (`gpt-6-luna`) for ACL triage | `true` |
| `ALERT_DECISION_MODEL` | Decisions API model ID | `gpt-6-luna` |
| `REQUIRE_OIDC_AUTH` | Enforce app-level OIDC invoker check on `contentfirewall-alerts` | `true` (in Cloud Run) |
| `ALLOWED_INVOKER_EMAILS` | Comma-separated service account emails allowed to invoke `contentfirewall-alerts` | compute SA |

## Usage

### CLI Mode

Analyze articles in the terminal and write JSON output to `results.json`:

```bash
# Default (Ollama if available, otherwise Gemini)
contentfirewall --limit 5

# Specify region and provider/model
contentfirewall --provider gemini --region US --limit 10 --out results.json
contentfirewall --provider openai --model gpt-4o-mini --limit 5
contentfirewall --feed-url https://example.com/rss/index.xml --limit 5
```

### API Server

Start the FastAPI backend locally:

```bash
contentfirewall --provider openai serve --host 127.0.0.1 --port 8000
```

#### Main API Endpoints (`contentfirewall`)

All routes require a valid Google ID token in `Authorization: Bearer <token>` from an email in `ALLOWED_USERS`.

| Method & Path | Description |
| --- | --- |
| `GET /` | Authenticated health check |
| `GET /api/feeds` | Returns built-in `google` feed plus the signed-in user's `customFeeds` |
| `GET /api/preferences` | Reads user preferences (including `filteringRules`, `defaultRuleAction`, `customFeeds`, webhook settings) |
| `PUT /api/preferences` | Saves preferences and enqueues an immediate `/tasks/evaluate-user` evaluation when alert-relevant rules/feeds change |
| `GET /api/articles` | Streams analyzed articles as `application/x-ndjson`, applying the user's Filtering rules + Default rule + optional search `hint` |
| `POST /api/devices/fcm-token` / `DELETE /api/devices/fcm-token` | Register or unregister an Android FCM device token |
| `GET /api/alerts`, `POST /api/alerts/{id}/read`, `POST /api/alerts/read-all` | Read and mark stored alerts as read |

#### Alerts Worker Endpoints (`contentfirewall-alerts`)

Protected by Cloud Run IAM (`--no-allow-unauthenticated`) and OIDC invoker verification (`REQUIRE_OIDC_AUTH=true`):

| Method & Path | Trigger | Description |
| --- | --- | --- |
| `POST /tasks/relay-feeds` | Cloud Scheduler (`*/30 * * * *`) | Polls deduplicated RSS feeds, archives new articles (30d TTL), publishes `ArticleIngested` |
| `POST /tasks/evaluate-user` | Cloud Tasks (on settings save) | Evaluates live feeds + 30d Firestore archive backfill for a user |
| `POST /pubsub/articles` | Pub/Sub push (`contentfirewall-articles`) | Batched `gpt-6-luna` ACL evaluation across all subscribed users; publishes `AlertMatched` |
| `POST /pubsub/channels/fcm` | Pub/Sub push (`contentfirewall-alerts-matched`) | Sends FCM HTTP v1 push notifications |
| `POST /pubsub/channels/webhook` | Pub/Sub push (`contentfirewall-alerts-matched`) | POSTs Slack/Discord/custom JSON webhook payloads with retry → DLQ |

## Android App (`app/`)

The Android client (**MyNews**, min SDK 24) is built with Kotlin, Jetpack Compose, Material 3, Android Credential Manager, and Firebase Cloud Messaging.

### Setup & Build

1. Add your Firebase configuration file at `app/google-services.json` (gitignored).
2. Copy `cloud.config.example` to `cloud.config` and set `GOOGLE_CLIENT_ID` and `CLOUD_RUN_BASE_URL`. `app/build.gradle.kts` injects both into `BuildConfig` at build time.
3. Build or run unit tests with Gradle:

```bash
./gradlew :app:assembleDebug
./gradlew :app:testDebugUnitTest
```

On Windows PowerShell, use `.\gradlew.bat` instead of `./gradlew`.

## Cloud Run Deployment

Populate `cloud.config` (copied from `cloud.config.example`) and deploy the alerts worker + Pub/Sub event bus first, followed by the main API:

```powershell
# Windows PowerShell
.\deploy-alerts.ps1
.\deploy-cloud-run.ps1
```

```bash
# Bash / macOS / Linux
./deploy-alerts.sh
./deploy-cloud-run.sh
```

Verify the deployed services:

```bash
# Verifies 401 on all unauthenticated API routes, 404 on disabled docs, and 403 on IAM-protected alerts worker
python test_deployed_service.py

# Full authenticated verification
python test_deployed_service.py --token <GOOGLE_ID_TOKEN>
```

## Metrics & Observability

Content Firewall records timing metrics for **feed fetching**, **decision evaluation**, and **summarization** across all pipelines:

- **Structured Cloud Logging (`jsonPayload.metricEvent`)**:
  - `relay_feeds` — `feedFetchMs`, `feedFetchStats` (`avgMs`/`p50Ms`/`p95Ms`/`maxMs`), `articleEnrichMs`, `totalMs`
  - `pubsub_article_decision` — `feedFetchMs`, `decisionMs`, `summaryMs`, `summaryStats`, `totalMs`
  - `evaluate_user_alerts` — `feedFetchMs`, `archiveFetchMs`, `decision`, `summary`, `totalMs`
  - `feed_stream` — `feedFetchMs`, `articleFetch`, `decision`, `summary`, action counts, `totalMs`
- **Firestore**: Stored on `users/{uid}.alertState.lastMetrics`, `users/{uid}/alerts/{alertId}.metrics`, and `ingested_articles/{id}.feedFetchMs`.
- **Android Diagnostics UI**: Enable **Show diagnostics** in Settings to view `feed · article · decision · summary` timings on each article card.

Query live metrics in **Cloud Console → Logging → Logs Explorer** with:

```text
resource.type="cloud_run_revision"
resource.labels.service_name=("contentfirewall" OR "contentfirewall-alerts")
jsonPayload.metricEvent:*
```

Or from the CLI:

```bash
gcloud logging read 'resource.type="cloud_run_revision" AND jsonPayload.metricEvent:*' \
  --project=<GCP_PROJECT> --limit=25 \
  --format='table(timestamp,resource.labels.service_name,jsonPayload.metricEvent,jsonPayload.feedFetchMs,jsonPayload.decisionMs,jsonPayload.decision.avgMs,jsonPayload.summaryMs,jsonPayload.summary.avgMs,jsonPayload.totalMs)'
```

## Testing

```bash
# Backend unit tests
python -m pytest tests/test_metrics.py tests/test_acl.py tests/test_extract_gov_guard.py tests/test_event_bus.py tests/test_relay_and_channels.py tests/test_decisions.py tests/test_alerts.py tests/test_auth_hardening.py tests/test_multi_feed.py tests/test_fcm.py tests/test_firestore_prefs.py tests/test_cloud_config.py

# Android unit tests
./gradlew :app:testDebugUnitTest
```

## Further Reading

See [`DESIGN.md`](DESIGN.md) for the full architecture diagram, module breakdown, Firestore 30-day TTL schema, and known limitations.
