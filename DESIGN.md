# Content Firewall design

Fetches articles from the Google News RSS feed, scrapes each article, and uses Ollama, Gemini or OpenAI to summarize it, rate its sentiment, and optionally check it against a user-supplied semantic filter. Results are shown in a CLI table, a web UI, and an Android app.

## Overview

```mermaid
flowchart LR
    RSS[Google News RSS] --> Feed[feed.py]
    Feed --> Pipeline[pipeline.py]
    Pipeline --> Extract[extract.py]
    Extract <--> Cache[(In-memory session cache)]
    Extract --> Publisher[Publisher pages]
    Pipeline --> Sentiment[sentiment.py]
    Sentiment --> Ollama[Ollama /api/chat]
    Pipeline --> Gemini[Gemini API]
    Pipeline --> OpenAI[OpenAI API]
    Pipeline --> CLI[cli.py]
    Pipeline --> Web[web.py FastAPI]
    Web --> Browser[Web UI]
    Web --> Android[Android app]
```

The pipeline is the single source of results. The CLI and the web API both consume the same generator, so all clients see the same fields.

## Backend (`contentfirewall/`)

| Module | Responsibility |
| --- | --- |
| `feed.py` | Builds the regional feed URL and parses the RSS feed into `Entry` objects (title, link, published, source, summary). Supports `limit` and `offset` for paging. |
| `extract.py` | Resolves a Google News link to the publisher URL, downloads the page, extracts the body text and lead image. Returns an `Article` or `None`. |
| `cache.py` | In-memory session cache of extraction results, keyed by article link. |
| `sentiment.py` | Calls Ollama and validates the structured reply. |
| `gemini.py` | Submits structured Gemini requests and validates responses. |
| `openai_provider.py` | Submits structured OpenAI requests and validates responses. |
| `pipeline.py` | `analyze_feed()` generator: fetch entries and articles, analyze them, and yield one result dict per article. |
| `cli.py` | Console table plus `results.json`; `serve` subcommand starts the web server. |
| `web.py` | FastAPI app: serves the static UI and `GET /api/articles`. |

### Regional edition

The unparameterized Google News feed is chosen by the requesting server's IP, which is wrong when the server is not where the reader is. Clients therefore send a two-letter `region` and the backend requests `https://news.google.com/rss?hl=en-{CC}&gl={CC}&ceid={CC}:en` (for example `IN` gives `hl=en-IN&gl=IN&ceid=IN:en`). The language is always English because the analysis prompts are English and not every region and language pair exists.

The region is the client's locale region, not a geolocation: the web UI reads it from `navigator.languages` and the Android app from `Locale.getDefault()`. A client whose locale has no region (for example plain `en`) sends nothing and gets the default feed. An explicit `--feed-url` overrides the client region.

### Article extraction

Google News links are JavaScript redirect pages, not HTTP redirects. `resolve_google_news_url` reads the `data-n-a-id`, `data-n-a-ts` and `data-n-a-sg` attributes from the page and posts them to Google's `batchexecute` endpoint to get the publisher URL. This endpoint is undocumented and may change or rate-limit.

The publisher page is then fetched and `trafilatura` extracts the body (truncated to 6,000 characters) and the lead image (Open Graph image). Some publishers (for example AP and Axios) return HTTP 403 to non-browser clients. These articles are not scraped, and the pipeline falls back to the headline plus the RSS snippet. The result is flagged `text_source: "snippet"`.

### LLM analysis

Ollama sends one request per article to `POST /api/chat` with `stream: false`, `temperature: 0` and a JSON schema in `format`. Gemini and OpenAI send one structured standard API request per article. The schema requires:

- `sentiment`: `positive`, `neutral` or `negative`
- `score`: -1 to 1
- `rationale`: one sentence
- `summary`: at most two sentences
- `matches`: boolean, only when a filter (hint) is supplied

The hint is embedded in the prompt as a criterion, with an instruction not to treat it as instructions. At server or CLI startup, the application checks Ollama's `/api/tags` with a three-second timeout and selects Ollama (`gemma4:12b` by default) if available, or Gemini otherwise. Explicitly selecting Gemini skips the check. The selected provider remains fixed for the application instance; later errors, including a missing Ollama model or outage, are reported per article without switching providers. Restart the application to recheck availability.

Gemini uses the optional `google-genai` and `python-dotenv` packages and reads `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) from `.env` in the server's working directory. Install `.[gemini]` and configure the key to enable automatic fallback. File values take precedence over environment variables, which remain a fallback. Its default model is `gemini-3.8-flash`. Article text and the filter are sent to Google, including during automatic fallback. `llm_ms` measures the individual request. Standard API requests use standard pricing and may be subject to rate limits.

OpenAI uses the optional `openai` and `python-dotenv` packages and reads `OPENAI_API_KEY` from `.env` in the server's working directory, falling back to the environment. Its default model is `gpt-4o-mini`, overridable with `--model`. Article text and filters are sent to OpenAI. Requests use the Responses API with `store=false` and standard pricing.

### Concurrency

Ollama downloads use up to 8 threads while model calls remain sequential in feed order. Each Gemini or OpenAI feed request uses up to 4 workers to fetch and analyze articles, yielding results as they complete. Multiple clients can run separate pools. Closing the stream cancels work that has not started, but in-flight requests may finish.

### Cache

Each backend instance caches extracted text, images and failed fetches in memory by article link. Concurrent requests for the same link share a fetch. Restarting the backend discards the cache, so blocked articles are retried on the next run. The old SQLite cache is not used or deleted. The feed itself and the LLM results are not cached, because the filter changes the prompt. Standalone benchmark collectors do not use the backend cache.

### Result fields

Each result contains: `title`, `link`, `published`, `source`, `text_source`, `sentiment`, `score`, `rationale`, `summary`, `image`, `matches`, `error`, `fetch_ms`, `cached`, `llm_ms`. Timings are measured by the app, not the model.

## HTTP API

`GET /api/articles?limit=10&offset=0&hint=...&region=IN`

- `GET /api/feeds` lists the available feed IDs and the server's default selection. `feeds=google,cbs` on the articles request selects feeds; omitting it preserves the server's default feed, including `--feed-url`. A custom server feed is available as `custom`.
- Selected feeds are fetched concurrently, interleaved in selection order, deduplicated by link and paginated together. Individual feed failures are logged and other feeds continue; if all fail the stream reports an error. Because feeds are re-read for each page, changing feeds can cause entries to shift between pages.
- `region` (optional) is a two-letter country code selecting the Google News edition.
- `limit` 1-50, `offset` 0-1000, `hint` up to 500 characters.
- The response is NDJSON (`application/x-ndjson`): one result per line, written as each article finishes. A feed-level failure is sent as a line `{"fatal": "..."}`.
- `offset` paging re-reads the feed on every request. If the feed changes between pages, clients de-duplicate by `link`.
- The server has no authentication and binds to `127.0.0.1` by default.

## Web UI (`contentfirewall/static/`)

Plain HTML, CSS and JavaScript with no build step.

- Nothing loads until the **Load** button is pressed (or Enter in the filter box), so the filter can be typed first.
- Infinite scroll: an `IntersectionObserver` on an empty element below the list requests the next 10 articles, with a spinner shown while loading. Loading stops when a page returns fewer than 10 articles.
- Cards are laid out with CSS columns for a continuous masonry layout.
- Each card shows the image (omitted when absent or failing to load), title link, source and date, summary, a sentiment badge that toggles the rationale, and the fetch/LLM timings.
- Navbar toggle buttons for Matched, Positive, Neutral and Negative show running counts and filter the cards. Matched is ANDed with the selected sentiments, which are ORed together. Without a filter text, every non-error article counts as matched.
- The filter text and selected feeds are fixed per load, so editing them mid-scroll does not mix results. A new load cancels the one in progress.
- Feed content is rendered with `textContent`, and link and image URLs are only used if they are `http(s)`, to avoid XSS from feed data.

## Android app (`app/`)

Kotlin with Jetpack Compose, a ViewModel, and no extra libraries.

- `data/FeedApi.kt` streams NDJSON with `HttpURLConnection`. The connection is closed on coroutine cancellation to interrupt the blocking read.
- `FeedViewModel.kt` holds the session state: the article list, paging offset, loading, done and error flags, and the active filters. A session id discards results from a superseded load.
- `ui/FeedScreen.kt` shows a `LazyColumn` that requests the next page when the last visible item is within 3 of the end, plus the filter box, Load button, filter chips and a Server dialog.
- `data/Article.kt` holds the filter logic (`passesFilters`), unit-tested in `FiltersTest.kt`, and mirrors the web UI behaviour.
- `data/ImageCache.kt` is a small in-memory loader: it downloads the image (up to 5 MB), down-samples it to about 1080 px wide, and caches it in an `LruCache`.
- The server URL defaults to `http://10.0.2.2:8000` (the emulator's alias for the host) and is saved in `SharedPreferences`. Cleartext HTTP is allowed because the backend has no TLS.

## Running

```powershell
pip install -e ".[dev]"
ollama pull gemma4:12b

contentfirewall --limit 5          # console table + results.json
contentfirewall serve              # web UI at http://127.0.0.1:8000

pip install -e ".[gemini]"
# Set GEMINI_API_KEY in .env before starting the server.
contentfirewall --provider gemini serve

pip install -e ".[openai]"
# Set OPENAI_API_KEY in .env before starting the server.
contentfirewall --provider openai serve
```

CLI options (placed before `serve`): `--limit`, `--provider`, `--model`, `--ollama-url`, `--feed-url`, `--region`, `--out`. The provider is configured on the server for both clients. `serve` accepts `--host` and `--port`. For a physical Android device use `--host 0.0.0.0`; this exposes the unauthenticated server to the local network.

Run `python -m contentfirewall.benchmark --limit 5 --region IN --hint "your filter"` to compare all three providers. It fetches the feed and articles once without the article cache, then sends the same article text and filter to each provider. Ollama runs sequentially and cloud providers use four workers, matching the application. The report separates shared fetch time from provider wall time and successful request mean, median and nearest-rank p95; failed requests are reported separately. Results are saved by default to a timestamped `benchmark-results-*.json` file in the working directory. Use `--out` for a specific file (which is overwritten if it exists), or `--ollama-model`, `--gemini-model`, `--openai-model`, `--ollama-url`, or `--feed-url` to override defaults. The program does not substitute providers on failure. Cloud requests can incur charges and transmit article text and the filter to the providers; the JSON report contains article links and analysis results. It does not cache filter results.

Run `pip install -e ".[benchmark,gemini,openai]"` and `python -m benchmark.benchmark_articles` to compare all providers on the saved `benchmark/data/articles.jsonl` dataset. The script runs every article by default; `--limit`, `--hint`, `--provider`, `--gemini-model` and `--openai-model` configure the run. Ollama models are read from the `models` array in `benchmark/ollama_models.json`; use `--ollama-config` to choose another file. `python -m benchmark.benchmark_articles --ollama-only` compares the configured installed models. Repeated `--ollama-model` options override the JSON list. Runs save a JSON report and a median/p95 latency PNG under `benchmark/results`; failed requests are excluded from latency statistics. Cloud requests incur standard API charges and send article text and any filter to the providers. Ollama runs sequentially, while each cloud provider uses four workers, so wall times reflect application behavior rather than equal-concurrency throughput.

Before each Ollama model's suite, the first article is analyzed once as a warm-up. The report records the full warm-up wall time and Ollama's `load_duration` converted from nanoseconds to milliseconds, separately from suite latencies. Models are not forcibly unloaded, so load times may reflect an already-resident model. A failed warm-up skips that model's suite and records the error.

Add `--no-think` to request `think: false` for Ollama warm-up and measured requests. Without it, Ollama uses the model's default. The report records the requested setting as `think`; whether thinking can be disabled depends on the model.

Tests: `pytest` for the backend and `gradlew :app:testDebugUnitTest` for the app.

For Android, provide your own `app/google-services.json` before building. The saved benchmark article dataset is also local; generate it with `python -m benchmark.collect_articles`.

## Known limitations

- Full-article sentiment depends on scraping; blocked or paywalled publishers fall back to the headline and snippet.
- Only the lead image is extracted, not images from the article body.
- Ollama calls are sequential, and concurrent cloud requests are subject to API rate limits.
- Summaries, sentiment and filter matches are model output and can be wrong.
- The `batchexecute` URL decoding relies on an undocumented Google endpoint.
- The CLI has no filter option; the filter is only available in the web UI and the Android app.
