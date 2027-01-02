# Content Firewall Design

Content Firewall fetches articles from Google News and user-configured RSS/Atom feeds, extracts article content (while strictly blocking HTML scraping of government websites), analyzes each item with **Ollama**, **Google Gemini**, or **OpenAI**, and delivers both an authenticated streaming news feed and an event-driven multi-channel alerting system to a Python CLI and a Kotlin/Jetpack Compose Android app (**MyNews**).

---

## System Architecture

```mermaid
flowchart TB
    subgraph Client["Android App (MyNews)"]
        UI["Jetpack Compose UI\n(Feed, Settings, Custom RSS, Alerts Inbox)"]
        Auth["Google Credential Manager\n(Auto-refresh on expiry / 401)"]
        FCMClient["ContentFirewallMessagingService\n(Grouped High-Priority Notifications)"]
    end

    subgraph API["Cloud Run: contentfirewall (scale-to-zero)"]
        Web["FastAPI API\nFail-closed Google ID Token auth on all routes\n/docs, /redoc, /openapi.json disabled"]
    end

    subgraph Triggers["Async Triggers"]
        Tasks["Cloud Tasks Queue\n(on alert settings save)"]
        Sched["Cloud Scheduler\n(every 30 min)"]
    end

    subgraph Bus["Event Bus: Cloud Pub/Sub (30d retention, Kafka-pluggable)"]
        T1[("contentfirewall-articles\n(30d retention)")]
        T2[("contentfirewall-alerts-matched\n(30d retention)")]
        DLQ[("contentfirewall-alerts-dlq\n(30d retention)")]
    end

    subgraph Worker["Cloud Run: contentfirewall-alerts (IAM + OIDC)"]
        Relay["POST /tasks/relay-feeds\n(Deduplicated RSS relay +\ngov no-scrape guard)"]
        Dec["POST /pubsub/articles\n(Batched gpt-6-luna Decisions API +\nmatch-only gpt-4o-mini summary)"]
        Backfill["POST /tasks/evaluate-user\n(Immediate eval + 30d backfill)"]
        ChFCM["POST /pubsub/channels/fcm"]
        ChHook["POST /pubsub/channels/webhook"]
    end

    subgraph Data["Storage & External APIs"]
        FS[("Cloud Firestore\nusers/{uid} (prefs, customFeeds)\nusers/{uid}/devices\nusers/{uid}/alerts (30d TTL)\nusers/{uid}/evaluated_articles (30d TTL)\ningested_articles (30d TTL)")]
        OAI["OpenAI / Gemini / Ollama\ngpt-6-luna (/v1/decisions)\ngpt-4o-mini (/v1/responses)"]
        FCM["FCM HTTP v1 API\n(Keyless ADC / cross-project IAM)"]
        Hook["User Webhook\n(Slack / Discord / ntfy / custom)"]
    end

    UI & Auth -->|"Bearer Google ID Token"| Web
    Web -->|"Read/Write prefs, alerts, tokens"| FS
    Web -->|"Live NDJSON stream\n(/api/articles)"| OAI
    Web -->|"Enqueue OIDC task"| Tasks

    Tasks -->|"OIDC POST"| Backfill
    Sched -->|"OIDC POST"| Relay

    Relay -->|"Archive new items (30d TTL)"| FS
    Relay -->|"Publish ArticleIngested"| T1
    T1 -->|"OIDC Push"| Dec

    Dec -->|"1 batched call / article\n(up to 190 users)"| OAI
    Dec -->|"Store matches (30d TTL)"| FS
    Dec -->|"Publish AlertMatched"| T2
    Backfill -->|"Read 30d archive + eval"| FS
    Backfill -->|"Publish AlertMatched"| T2

    T2 -->|"OIDC Push Sub 1"| ChFCM
    T2 -->|"OIDC Push Sub 2"| ChHook
    T2 -.->|"5 retries w/ backoff"| DLQ

    ChFCM -->|"OAuth2 ADC"| FCM --> FCMClient
    ChHook -->|"JSON POST"| Hook
```

Both Cloud Run services (`contentfirewall` and `contentfirewall-alerts`) are built from the same `Dockerfile`, selected via `APP_MODULE` (`contentfirewall.web:app` vs. `contentfirewall.alerts_service:app`), and scale to zero when idle.

---

## Backend Modules (`contentfirewall/`)

| Module | Responsibility |
| --- | --- |
| `feed.py` | Mandatory built-in Google News regional feed (`google`), SSRF-safe `validate_custom_feed_url()` / `normalize_custom_feeds()`, `validate_webhook_url()`, and concurrent multi-feed RSS/Atom fetching (`fetch_entries`, `fetch_merged_entries`). |
| `extract.py` | Google News `batchexecute` URL resolution, manual redirect traversal, strict `is_government_url()` no-scraping guard, and `trafilatura` text/image extraction. |
| `cache.py` | Per-process in-memory `SessionArticleCache` deduplicating concurrent scrapes by article link. |
| `sentiment.py` | Local Ollama `/api/chat` provider with structured JSON schema output. |
| `gemini.py` | Google Gemini structured analysis provider (`gemini-3.8-flash` default). |
| `openai_provider.py` | OpenAI Responses API structured analysis provider (`gpt-4o-mini`, `store=false`). |
| `acl.py` | Unified ACL-indexed Filtering Rules engine (`normalize_filtering_rules`, `effective_filtering_policy`, `has_alert_rules`, `compute_policy_hash`, `rule_matches_feed_urls`, `evaluate_filtering_acl`) consolidating feed personalization and alerting with `allow`, `deny`, `alert` actions plus a configurable catch-all Default rule. |
| `decisions.py` | OpenAI Decisions API (`POST /v1/decisions`, `gpt-6-luna`, `output_tokens: 0`) for single-user and multi-user/multi-rule batched triage (`predicate`, `choice`, `score`), plus match-only `summarize_alert_match()`. |
| `pipeline.py` | `analyze_feed()` streaming generator used by CLI and `GET /api/articles`. |
| `auth.py` | Fail-closed Google ID token verification (`require_authenticated_user`) and defense-in-depth Google OIDC service-account verification (`require_oidc_invoker`). |
| `cloud_config.py` | Config loader reading environment variables first, falling back to untracked local `cloud.config`. |
| `firestore_db.py` | Account-scoped Firestore persistence for preferences, custom feeds, FCM device tokens, alerts, evaluated-article deduplication, and 30-day TTL `ingested_articles`. |
| `event_bus.py` | Pluggable `EventBus` abstraction (`PubSubEventBus` default, optional `KafkaEventBus` adapter, `InMemoryEventBus` for tests) and Pub/Sub push envelope decoding. |
| `relay.py` | Deduplicated RSS relay agent (`relay_all_feeds`) and batched multi-user decision consumer (`process_ingested_article_event`). |
| `channels.py` | Decoupled alert delivery handlers: Android FCM (`deliver_fcm_channel`) and user-configured Webhooks (`deliver_webhook_channel`). |
| `fcm.py` | Lightweight keyless FCM HTTP v1 client using `google-auth` ADC, with automatic `UNREGISTERED` token detection. |
| `alerts.py` | Immediate user alert evaluation on settings save (with 30-day Firestore archive backfill) and Cloud Tasks OIDC dispatcher. |
| `web.py` | Authenticated FastAPI API service (`contentfirewall`). |
| `alerts_service.py` | IAM + OIDC-protected FastAPI worker service (`contentfirewall-alerts`). |
| `cli.py` | Console table + `results.json` runner and `serve` subcommand. |
| `benchmark.py` | Live RSS provider latency/reliability comparison CLI. |

---

## Feeds, Extraction & Government No-Scraping Policy

### Feeds
- **`google` (Google News)** is the sole mandatory built-in feed (`https://news.google.com/rss?hl=en-{CC}&gl={CC}&ceid={CC}:en`, using the client's 2-letter ISO locale region).
- All additional RSS/Atom feeds are **user-configurable** (up to 25 per user), stored per account in `users/{uid}.preferences.customFeeds` as `[{id, name, url}]` where `id = "custom_" + sha256(url)[:12]`.
- `validate_custom_feed_url()` enforces `http://`/`https://`, rejects whitespace, and blocks SSRF targets (`localhost`, `.local`, `.internal`, `metadata.google.internal`, private/loopback/link-local IPs).

### Article Extraction & No-Scraping Guard
- Google News links are JavaScript redirect pages decoded via `resolve_google_news_url()` (`batchexecute` endpoint).
- **Strict Government Website Guard (`extract.is_government_url`)**: HTML scraping is blocked for `*.gov`, `*.mil`, `*.fed.us`, `*.gc.ca`, `*.gov.<cc>`, `*.gob.<cc>`, `*.gouv.<cc>`, and `*.state.<st>.us`.
  - Checked **before** any HTTP request, **after** decoding `news.google.com` links, and on **every redirect hop** (`allow_redirects=False`, max 5 hops).
  - Zero HTML scrape requests are ever sent to government websites. Official RSS/Atom feeds continue working using only the feed's published `title`, `summary`, `published`, and `link` (`text_source: "rss_only"` / `"snippet"`).
- Non-government articles are parsed with `trafilatura` (body truncated to 6,000 chars + Open Graph lead image); blocked or paywalled publishers fall back gracefully to `title + RSS snippet`.

---

## LLM Analysis & Decisions API Alert Triage

### Interactive Feed Analysis (`pipeline.py`)
Used by `GET /api/articles` and the CLI. Produces structured JSON per article:
- `sentiment`: `positive` | `neutral` | `negative`
- `score`: `-1.0` to `1.0`
- `rationale`: one sentence
- `summary`: up to two sentences
- `matches`: boolean (when a search hint or user personalization prompt is active)

Providers:
- **OpenAI** (default in Cloud Run): `gpt-4o-mini` via Responses API (`store=false`), up to 4 concurrent workers.
- **Google Gemini**: `gemini-3.8-flash`, up to 4 concurrent workers.
- **Ollama** (local CLI default): `gemma4:12b` via `/api/chat` (falls back to Gemini at startup if unreachable; up to 8 fetch threads, sequential inference).

### Unified ACL Filtering Rules (`acl.py`, `decisions.py`, `pipeline.py`)
Feed personalization and alerting are consolidated into a single ordered ACL table per user: up to **20 Filtering rules** (`preferences.filteringRules`), sorted ascending by numeric `priority` (`1–9999`, e.g., `#10`, `#20`, `#30`), followed by a configurable terminal **Default rule** (`preferences.defaultRuleAction`, defaulting to `allow`):

| Action | Shown in News Feed (`GET /api/articles`) | Background Alert (`contentfirewall-alerts`) |
| --- | --- | --- |
| **`allow`** | Yes (`filter_action: "allow"`, `matches: true`) | No (suppresses lower-priority `alert` rules) |
| **`deny`** | No (`filter_action: "deny"`, `matches: false`; skips summary LLM call) | No (immediately blocks lower-priority rules) |
| **`alert`** | Yes (`filter_action: "alert"`, `matches: true`, `ALERT` badge) | Yes (saved to Firestore Alerts inbox + fanned out to rule's `channels`) |

- **First-match-wins + Default rule**:
  - `acl.evaluate_filtering_acl()` walks enabled rules in ascending `priority` order; the first rule with `matchProbability >= rule.threshold` (default `0.75`) decides the article's fate.
  - If no explicit rule matches, the terminal **Default rule** (`allow`, `deny`, or `alert`) applies (`allow` by default so new users see their feeds without alert spam; set to `deny` for strict allowlist mode, or `alert` to alert on everything not explicitly denied/allowed).
  - **Per-rule options**: optional `feeds` scope (empty = all user feeds), custom `threshold` (`0.1–0.99`), `enabled` toggle, and per-rule `channels` (`["fcm", "webhook"]` for `alert` rules).
  - **Legacy migration**: unmigrated accounts with older `personalizationPrompt` / `alertPrompt` / `alertRules` fields are transparently synthesized into unified Filtering rules on read.
- **Batched `gpt-6-luna` Decisions API (`output_tokens: 0`)**:
  1. Both live feed filtering (`pipeline.py`, OpenAI provider) and the Pub/Sub alert consumer (`relay.py`) call `evaluate_article_for_rules()`, packing a shared `sentiment` (`choice`) question plus all active rule prompts (`predicate` `match_i` + `score` `urgency_i`) into a **single** `/v1/decisions` request per article (up to 190 rule evaluations per batch, within the 400-question limit).
  2. Denied articles skip `gpt-4o-mini` summarization completely. Only allowed/alerted feed articles call `gpt-4o-mini` for summaries (and optional ad-hoc search-bar `hint` filtering), and only `alert` matches in `contentfirewall-alerts` invoke `summarize_alert_match()` and store `ruleId`, `rulePriority`, `ruleName`, and `ruleAction`.
- Non-OpenAI providers (`gemini` / `ollama`) evaluate rules sequentially in priority order with first-match-wins early exit.

---

## Event-Driven Relay, 30-Day Retention & Publish Channels

### Event Bus (`event_bus.py`)
All asynchronous alert events flow through an `EventBus` interface:
- **Default (`EVENT_BUS_BACKEND=pubsub`)**: Google Cloud Pub/Sub topics with **30-day message retention (`2592000s`)** and OIDC-authenticated Push Subscriptions targeting scale-to-zero Cloud Run (no always-on brokers or consumer VMs):
  - `contentfirewall-articles` → `contentfirewall-articles-decision-sub` → `POST /pubsub/articles`
  - `contentfirewall-alerts-matched` → `contentfirewall-alerts-fcm-sub` → `POST /pubsub/channels/fcm`
  - `contentfirewall-alerts-matched` → `contentfirewall-alerts-webhook-sub` → `POST /pubsub/channels/webhook`
  - `contentfirewall-alerts-dlq` (dead-letter topic after 5 exponential-backoff retries, `10s–600s`)
- **Optional Kafka Adapter (`EVENT_BUS_BACKEND=kafka`)**: Drop-in `KafkaEventBus` using `confluent-kafka` (`pip install 'contentfirewall[kafka]'`) when pointing at an Apache Kafka cluster.

### 30-Day Firestore Data Model & TTL
All user data is strictly isolated by verified Google `sub` ID (`users/{userId}`):

| Collection / Document | Contents | Retention |
| --- | --- | --- |
| `users/{userId}` | `email`, `displayName`, `preferences` (`filteringRules`, `defaultRuleAction`, `selectedFeeds`, `customFeeds`, `alertsEnabled` auto-synced from `alert` rules, `webhookEnabled`, `webhookUrl`, `region`, `batchSize`, `loadOnStart`, `showDiagnostics`, `debugMode`), `alertState` | Persistent |
| `users/{userId}/devices/{tokenHash}` | Android FCM registration tokens (`token`, `platform`, `updatedAt`); auto-pruned on `UNREGISTERED` or sign-out | Persistent |
| `users/{userId}/alerts/{alertId}` | Idempotent matched alerts (`sha256(link\|promptHash)[:24]`), decision metadata (`matchProbability`, `urgency`, `deliveryTier`), `read`, per-channel delivery status (`channels.fcm`, `channels.webhook`), `expiresAt` | **30-day Firestore TTL** |
| `users/{userId}/evaluated_articles/{evalId}` | Per-`(link, promptHash)` deduplication markers preventing repeated LLM calls on unchanged feeds, `expiresAt` | **30-day Firestore TTL** |
| `ingested_articles/{urlHash}` | Shared archive of normalized articles (`link`, `title`, `summary`, `text`, `textSource`, `feedUrls`, `ingestedAt`, `expiresAt`) powering deduplicated relay and 30-day retroactive backfill on prompt change | **30-day Firestore TTL** |

### Publish Channels (`channels.py`)
- **Android FCM (`POST /pubsub/channels/fcm`)**: Sends high-priority data-only FCM HTTP v1 messages using keyless Application Default Credentials (supporting cross-project IAM via `FCM_PROJECT_ID`).
- **User Webhook (`POST /pubsub/channels/webhook`)**: Independently POSTs a JSON payload containing `"text"` (Slack), `"content"` (Discord), and structured `"alert"` fields to the user's validated `webhookUrl` (blocking private IPs and government domains). Returns HTTP 500 on transient 5xx/429/network errors so Pub/Sub retries with backoff before DLQ; permanent 4xx errors are recorded and acknowledged.

---

## Security & Authentication

- **`contentfirewall` API**:
  - Global FastAPI dependency `Depends(require_authenticated_user)` protects **every route** (including `GET /` and all `/api/*` routes).
  - `/docs`, `/redoc`, and `/openapi.json` are disabled (`404`).
  - `auth.py` **fails closed** (`503`) if `GOOGLE_CLIENT_ID` or `ALLOWED_USERS` is unset, rejects `email_verified=False` (`401`), and enforces the email allowlist (`403`).
- **`contentfirewall-alerts` Worker**:
  - Protected by **two independent layers**:
    1. Cloud Run IAM (`--no-allow-unauthenticated`; `roles/run.invoker` granted only to the project's compute service account for Cloud Tasks, Cloud Scheduler, and Pub/Sub).
    2. FastAPI app-level `Depends(require_oidc_invoker)` (`REQUIRE_OIDC_AUTH=true`, `ALLOWED_INVOKER_EMAILS`) verifying Google OIDC Bearer tokens and issuer/email claims.
  - `/docs`, `/redoc`, and `/openapi.json` are disabled.

---

## HTTP API Reference

### `contentfirewall` (Google ID Token Bearer Auth)
- `GET /` — Authenticated health check (`{"status": "ok", "service": "contentfirewall-api"}`).
- `GET /api/feeds` — Built-in `google` feed plus the signed-in user's `customFeeds`.
- `GET /api/preferences` / `PUT /api/preferences` — Read/save user preferences (including `customFeeds`, `filteringRules`, `defaultRuleAction`, `webhookEnabled`, `webhookUrl`); updating alert-relevant filtering rules or feeds enqueues an immediate Cloud Task to `/tasks/evaluate-user`.
- `GET /api/articles` — Streams NDJSON analyzed articles (`limit` `1–50`, `offset` `0–1000`, `hint`, `region`, `feeds`). Sends an initial `: heartbeat` comment to keep long connections alive.
- `POST /api/devices/fcm-token` / `DELETE /api/devices/fcm-token` — Register or remove an Android FCM device token.
- `GET /api/alerts`, `POST /api/alerts/{alert_id}/read`, `POST /api/alerts/read-all` — Read and manage stored alerts.

### `contentfirewall-alerts` (Cloud Run IAM + OIDC Invoker Auth)
- `GET /` — Health check.
- `POST /tasks/relay-feeds` — Scheduled every 30 min by Cloud Scheduler; polls deduplicated feeds, archives new items, and publishes `ArticleIngested`.
- `POST /tasks/evaluate-user` — Triggered via Cloud Tasks on settings update; scans live feeds + 30-day archive backfill and publishes `AlertMatched`.
- `POST /tasks/evaluate-all` — Legacy direct batch evaluation endpoint.
- `POST /pubsub/articles` — Pub/Sub push handler running batched `gpt-6-luna` triage.
- `POST /pubsub/channels/fcm` — Pub/Sub push handler for Android FCM delivery.
- `POST /pubsub/channels/webhook` — Pub/Sub push handler for Webhook delivery.

---

## Android App (`app/`)

Kotlin + Jetpack Compose + Material 3 + Android Credential Manager + Firebase Cloud Messaging (`minSdk 24`, `targetSdk 34`).

- **Auth & Automatic Token Refresh** (`auth/GoogleAuthManager.kt`, `FeedViewModel.kt`, `MainActivity.kt`):
  - Google Sign-In via Credential Manager (`GetGoogleIdOption` with auto-select, falling back to `GetSignInWithGoogleOption`).
  - Proactive JWT `exp` check (60s skew) on foreground (`onStart`) and before requests, plus `Mutex`-coalesced automatic re-sign-in and single retry on HTTP `401` (`UnauthorizedException`). Canceling re-auth clears the expired session and routes cleanly to `SignInScreen`.
  - Signing out or switching Google accounts calls `resetLocalUserPreferences()`, clearing all local preferences, custom feeds, articles, and alerts so accounts never bleed state on a shared device.
- **Feed & Settings UI** (`ui/FeedScreen.kt`, `data/FeedApi.kt`, `data/ImageCache.kt`):
  - Streams NDJSON pages over `HttpURLConnection`, closing the socket on coroutine cancellation.
  - Settings dialog supports batch size, mandatory Google News + optional user-added/removable custom RSS feeds, unified **Filtering rules** (ordered ACL rules with `ALLOW` / `DENY` / `ALERT` actions, `-10`/`+10` priority steppers, terminal **Default rule** selector, automatic Android 13+ `POST_NOTIFICATIONS` prompt when an `ALERT` action is added, and optional Webhook channel URL), diagnostics, and debug sentiment pills.
- **Notifications & Alerts Inbox** (`notifications/ContentFirewallMessagingService.kt`, `notifications/AlertNotificationHelper.kt`):
  - Receives high-priority data-only FCM payloads in foreground and background, displays grouped `BigTextStyle` notifications on channel `contentfirewall_alerts`, and opens the article in Chrome Custom Tabs while marking the alert read on tap.
  - Top-bar bell button with unread badge opens the in-app Alerts inbox backed by `GET /api/alerts`.

---

## Deployment & Testing

- **Cloud Run & Event Bus**:
  - `.\deploy-alerts.ps1` / `./deploy-alerts.sh`: Enables APIs (`run`, `firestore`, `secretmanager`, `cloudbuild`, `artifactregistry`, `cloudtasks`, `cloudscheduler`, `pubsub`), configures IAM (including cross-project FCM and Pub/Sub OIDC/DLQ permissions), provisions 30-day Pub/Sub topics and Firestore TTL policies, deploys `contentfirewall-alerts`, creates OIDC push subscriptions, and configures Cloud Scheduler.
  - `.\deploy-cloud-run.ps1` / `./deploy-cloud-run.sh`: Deploys `contentfirewall` wired to `ALERTS_SERVICE_URL` and `CLOUD_TASKS_QUEUE` using `--env-vars-file`.
- **Automated Tests**:
  - Backend: `python -m pytest` (unit tests for gov no-scrape guard, event bus, relay & channels, Decisions API, alerts, auth hardening, custom feeds, FCM, Firestore prefs, and cloud config).
  - Android: `.\gradlew.bat :app:testDebugUnitTest :app:assembleDebug` (tests for filters, personalization hints, JWT expiry, custom feed IDs, and notification formatting).
  - Live deployment check: `python test_deployed_service.py` (verifies `401` on all unauthenticated API routes, `404` on disabled docs endpoints, and `403` on IAM-protected `contentfirewall-alerts`).
- **Benchmarking**:
  - Live RSS comparison: `python -m contentfirewall.benchmark --limit 5 --region US --hint "..."`
  - Saved dataset benchmarks: `python -m benchmark.collect_articles` and `python -m benchmark.benchmark_articles` (supports `--ollama-only` and `--no-think`).

---

## Known Limitations

- Government websites (`*.gov`, `*.mil`, etc.) are intentionally never HTML-scraped; analysis and alerting on those items rely solely on the RSS/Atom title and snippet.
- Non-government paywalled or bot-blocking publishers also fall back to headline + RSS snippet, and only the Open Graph lead image is extracted.
- `resolve_google_news_url()` relies on Google's undocumented `batchexecute` endpoint.
- Deduplication is per `(link, promptHash)`; two different outlets reporting the same breaking story under different URLs may both match unless story-level deduplication is added.
- Summaries, sentiment, and Decisions API probabilities are model outputs and can occasionally misclassify edge cases.
