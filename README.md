# Content Firewall

Content Firewall fetches news articles from Google News and curated RSS feeds, extracts full article text and lead images, and uses an LLM (**Ollama**, **Google Gemini**, or **OpenAI**) to summarize each article, rate its sentiment, and evaluate it against an optional semantic filter or personalization prompt.

It includes a Python CLI, an authenticated FastAPI streaming backend with Firestore-backed user preferences, a Kotlin/Jetpack Compose Android app (**MyNews**), provider benchmarking tools, and Google Cloud Run deployment scripts.

## Features

- **Multi-feed ingestion**: Supports regional Google News editions (`hl=en-{CC}&gl={CC}&ceid={CC}:en`) alongside CBS News, NBC News, Vox, Business Insider, The New Yorker, and custom `--feed-url` feeds, fetched concurrently, interleaved, and deduplicated by link.
- **Article extraction & caching**: Resolves Google News redirect links, extracts article body text (up to 6,000 chars) and lead images with `trafilatura`, falls back gracefully to headline + RSS snippet when publishers block scraping, and caches extractions in memory per session.
- **Multi-provider structured LLM analysis**: Returns validated JSON containing `sentiment` (`positive` / `neutral` / `negative`), `score` (`-1` to `1`), `rationale`, `summary`, and optional `matches` boolean for semantic filtering.
  - **Ollama** (local, default `gemma4:12b`, falls back to Gemini if unreachable at startup)
  - **Google Gemini** (default `gemini-3.8-flash`)
  - **OpenAI** (default `gpt-4o-mini` via the Responses API with `store=false`)
- **Streaming HTTP API**: Streams results incrementally as NDJSON (`application/x-ndjson`) with Google ID token authentication, email allowlisting, and Cloud Firestore preference sync.
- **Android client (`app/`)**: Jetpack Compose app with Google Sign-In (Credential Manager), infinite scroll over NDJSON streams, sentiment & match filter chips, per-user personalization prompts, and in-memory image caching.
- **Benchmarking**: Compare latency and reliability across local Ollama models and cloud providers on live feeds or a saved article dataset, complete with median/P95 charts.

## Project Structure

```text
contentfirewall/
├── contentfirewall/          # Python backend, CLI, LLM providers, and FastAPI app
│   ├── cli.py                # CLI entry point (`contentfirewall` & `serve`)
│   ├── web.py                # FastAPI streaming API & preference endpoints
│   ├── auth.py               # Google ID token verification & user allowlist
│   ├── firestore_db.py       # Cloud Firestore user preference persistence
│   ├── feed.py               # Regional Google News & multi-RSS feed loader
│   ├── extract.py            # Google News link resolution & trafilatura scraping
│   ├── cache.py              # In-memory session extraction cache
│   ├── pipeline.py           # Concurrent fetch + analysis generator
│   ├── sentiment.py          # Ollama provider
│   ├── gemini.py             # Google Gemini provider
│   ├── openai_provider.py    # OpenAI provider
│   ├── benchmark.py          # Live RSS provider comparison CLI
│   └── static/               # Static web UI assets (HTML/CSS/JS)
├── app/                      # Kotlin / Jetpack Compose Android app ("MyNews")
├── benchmark/                # Saved dataset collector & latency benchmark scripts
├── tests/                    # Backend pytest suite
├── Dockerfile                # Container image for Cloud Run
├── deploy-cloud-run.sh       # Bash Cloud Run deployment script
├── deploy-cloud-run.ps1      # PowerShell Cloud Run deployment script
├── cloud.config.example      # Template for local untracked cloud.config
├── test_deployed_service.py  # End-to-end verification script for deployed API
└── DESIGN.md                 # Detailed architecture and design notes
```

## Installation

Requires **Python 3.10+**.

```bash
# Core package + test dependencies
pip install -e ".[dev]"

# Optional extras (combine as needed)
pip install -e ".[gemini]"      # Google Gemini (google-genai, python-dotenv)
pip install -e ".[openai]"      # OpenAI + Firestore/Google auth
pip install -e ".[cloud]"       # Cloud Run backend dependencies
pip install -e ".[benchmark]"   # Matplotlib plotting for dataset benchmarks
```

For local inference with Ollama, install [Ollama](https://ollama.com/) and pull the default model:

```bash
ollama pull gemma4:12b
```

## Configuration

Copy `.env.example` to `.env` for API keys, and copy `cloud.config.example` to `cloud.config` for Google Cloud / OAuth / deployment settings (both `.env` and `cloud.config` are gitignored):

```env
GEMINI_API_KEY=
OPENAI_API_KEY=
```

### Environment Variables & `cloud.config`

Process environment variables take precedence over `cloud.config`.

| Variable | Description | Default |
| --- | --- | --- |
| `PROVIDER` | Default LLM provider for `contentfirewall.web:app` (`ollama`, `gemini`, `openai`) | `openai` |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | API key for Gemini (`.env` takes precedence over process env) | — |
| `OPENAI_API_KEY` | API key for OpenAI (`.env` takes precedence over process env) | — |
| `GOOGLE_CLIENT_ID` | Google OAuth 2.0 Web Client ID(s) (`;`-separated) for ID token audience verification and Android Sign-In | — |
| `ALLOWED_USERS` | Comma-separated allowlist of authorized user emails | — |
| `GCP_PROJECT` / `GOOGLE_CLOUD_PROJECT` | Google Cloud project ID for Firestore & deployment | active `gcloud` project |
| `GCP_REGION` | Cloud Run deployment region | `us-central1` |
| `CLOUD_RUN_SERVICE_NAME` | Cloud Run service name | `contentfirewall` |
| `CLOUD_RUN_BASE_URL` | Deployed Cloud Run URL used by the Android app and `test_deployed_service.py` | `http://10.0.2.2:8000` (Android) |
| `FIRESTORE_DATABASE` | Firestore database ID for user preferences | `(default)` |
| `OPENAI_SECRET_NAME` | Secret Manager secret name holding `OPENAI_API_KEY` | — |
| `PORT` | Container HTTP listen port | `8080` |

## Usage

### CLI Mode

Analyze articles in the terminal and write JSON output to `results.json`:

```bash
# Default (Ollama if available, otherwise Gemini)
contentfirewall --limit 5

# Specify region and provider/model
contentfirewall --provider gemini --region US --limit 10 --out results.json
contentfirewall --provider openai --model gpt-4o-mini --limit 5
contentfirewall --feed-url https://www.vox.com/rss/index.xml --limit 5
```

Common flags (placed before `serve` when running the server):
- `--limit` — Number of articles to analyze in console mode (default: `10`)
- `--provider` — `ollama`, `gemini`, or `openai` (default: `ollama`)
- `--model` — Override provider default model
- `--ollama-url` — Ollama base URL (default: `http://localhost:11434`)
- `--feed-url` — Explicit RSS feed URL (overrides `--region`)
- `--region` — Two-letter ISO 3166 country code for Google News edition (e.g., `US`, `IN`)
- `--out` — JSON output path in console mode (default: `results.json`)

### API Server

Start the FastAPI backend locally:

```bash
contentfirewall --provider openai serve --host 127.0.0.1 --port 8000
```

#### HTTP Endpoints

All `/api/*` endpoints require a valid Google ID token in `Authorization: Bearer <token>` from an email listed in `ALLOWED_USERS`.

| Method & Path | Description |
| --- | --- |
| `GET /` | Health check (`{"status": "ok", "service": "contentfirewall-api"}`) |
| `GET /api/feeds` | Returns available feed IDs and the server's default selection |
| `GET /api/preferences` | Reads the signed-in user's preferences from Firestore |
| `PUT /api/preferences` | Saves user preferences (`personalizationEnabled`, `personalizationPrompt`, `selectedFeeds`, `batchSize`, `loadOnStart`, `showDiagnostics`, `debugMode`) |
| `GET /api/articles` | Streams analyzed articles as `application/x-ndjson`. Query params: `limit` (`1–50`), `offset` (`0–1000`), `hint` (max `500` chars), `region` (2-letter code), `feeds` (comma-separated IDs) |

#### Built-in Feed IDs

`google` (Google News) is the sole built-in mandatory feed (plus `custom` when `--feed-url` is configured on the server). All other RSS feeds are optional and user-configurable (up to 25 per user) via `customFeeds` in `PUT /api/preferences` or Android Settings → **Add custom RSS feed**, stored per user in Firestore.

## Android App (`app/`)

The Android client (**MyNews**, min SDK 24) is built with Kotlin, Jetpack Compose, Material 3, and Android Credential Manager for Google Sign-In.

### Setup & Build

1. Add your Firebase/Google configuration file at `app/google-services.json`.
2. Copy `cloud.config.example` to `cloud.config` and set `GOOGLE_CLIENT_ID` (your OAuth 2.0 Web Client ID) and `CLOUD_RUN_BASE_URL` (your Cloud Run URL or local backend). `app/build.gradle.kts` injects both into `BuildConfig` at build time.
3. Build or run unit tests with Gradle:

```bash
./gradlew :app:assembleDebug
./gradlew :app:testDebugUnitTest
```

On Windows PowerShell, use `.\gradlew.bat` instead of `./gradlew`.

## Cloud Run Deployment

The repository includes a `Dockerfile` and deployment scripts for Google Cloud Run that read project settings from your untracked `cloud.config` (copied from `cloud.config.example`), enable required GCP APIs, mount `OPENAI_API_KEY` from Secret Manager (`OPENAI_SECRET_NAME`), and configure Firestore and auth environment variables.

```bash
# Bash / macOS / Linux (reads cloud.config; env vars override)
./deploy-cloud-run.sh
```

```powershell
# Windows PowerShell (reads cloud.config; env vars override)
.\deploy-cloud-run.ps1
```

Populate `GOOGLE_CLIENT_ID`, `ALLOWED_USERS`, `FIRESTORE_DATABASE`, and `OPENAI_SECRET_NAME` in `cloud.config` before deploying.

Verify a deployed service with:

```bash
# Uses CLOUD_RUN_BASE_URL from cloud.config (or pass --url explicitly)
python test_deployed_service.py

# Full authenticated verification (feeds, Firestore preferences, NDJSON streaming)
python test_deployed_service.py --token <GOOGLE_ID_TOKEN>
```

## Benchmarking

### Live RSS Comparison

Fetch a batch of live RSS articles once and compare Ollama, Gemini, and OpenAI on the exact same inputs:

```bash
python -m contentfirewall.benchmark --limit 5 --region US --hint "technology policy"
```

### Saved Dataset Benchmarks & Charts

1. Collect a reproducible local article dataset (`benchmark/data/articles.jsonl`):

```bash
python -m benchmark.collect_articles
```

2. Run benchmarks and generate JSON reports + median/P95 latency PNGs under `benchmark/results/`:

```bash
pip install -e ".[benchmark,gemini,openai]"

# Compare all providers (Ollama models come from benchmark/ollama_models.json)
python -m benchmark.benchmark_articles

# Compare only local Ollama models, disabling thinking where supported
python -m benchmark.benchmark_articles --ollama-only --no-think
```

Each Ollama model runs a single warm-up request (recording warm-up wall time and `load_duration`) before the timed suite.

## Testing

```bash
# Backend unit & API tests
pytest

# Android unit tests
./gradlew :app:testDebugUnitTest
```

## Further Reading

See [`DESIGN.md`](DESIGN.md) for deeper architecture notes, concurrency details, and known limitations.
