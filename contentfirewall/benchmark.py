import argparse
import json
import math
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from rich.console import Console
from rich.table import Table

from . import feed, gemini, openai_provider, sentiment
from .pipeline import FETCH_WORKERS, GEMINI_WORKERS, _article_text, _prepare_entry


def prepare_articles(feed_url: str, limit: int) -> list[tuple[dict, str]]:
    entries = feed.fetch_entries(feed_url, limit)
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        fetched = list(pool.map(lambda entry: _article_text(entry.link, None), entries))
    return [_prepare_entry(entry, *item) for entry, item in zip(entries, fetched)]


def _analyze(provider: str, model: str, ollama_url: str, hint: str | None, item: tuple[dict, str], think: bool | None = None) -> dict:
    metadata, text = item
    result = {key: metadata[key] for key in ("title", "link", "text_source", "fetch_ms")}
    start = time.perf_counter()
    try:
        if provider == "ollama":
            analysis = (sentiment.analyze(text, model, ollama_url, hint, think=think) if think is not None
                        else sentiment.analyze(text, model, ollama_url, hint))
        elif provider == "gemini":
            analysis = gemini.analyze(text, model, hint)
        else:
            analysis = openai_provider.analyze(text, model, hint)
        result.update(analysis)
        result["error"] = None
    except (sentiment.OllamaError, gemini.GeminiError, openai_provider.OpenAIError) as exc:
        result["error"] = str(exc)
    result["llm_ms"] = round((time.perf_counter() - start) * 1000, 2)
    return result


def benchmark_provider(provider: str, model: str, ollama_url: str, hint: str | None, articles: list[tuple[dict, str]], *, think: bool | None = None) -> dict:
    workers = 1 if provider == "ollama" else GEMINI_WORKERS
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_analyze, provider, model, ollama_url, hint, item, think) for item in articles]
        results = [future.result() for future in as_completed(futures)]
    elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
    timings = sorted(result["llm_ms"] for result in results if result["error"] is None)
    return {
        "provider": provider,
        "model": model,
        "workers": workers,
        "elapsed_ms": elapsed_ms,
        "succeeded": len(timings),
        "failed": len(results) - len(timings),
        "mean_ms": round(statistics.mean(timings), 2) if timings else None,
        "median_ms": round(statistics.median(timings), 2) if timings else None,
        "p95_ms": timings[math.ceil(len(timings) * 0.95) - 1] if timings else None,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare providers using the same real RSS articles.")
    parser.add_argument("--limit", type=int, default=5, help="number of articles (default: 5)")
    parser.add_argument("--region", help="two-letter Google News region")
    parser.add_argument("--feed-url", help="RSS feed URL; overrides --region")
    parser.add_argument("--hint", help="semantic filter applied to every provider")
    parser.add_argument("--ollama-url", default=sentiment.DEFAULT_OLLAMA_URL)
    parser.add_argument("--ollama-model", default=sentiment.DEFAULT_MODEL)
    parser.add_argument("--gemini-model", default=gemini.DEFAULT_MODEL)
    parser.add_argument("--openai-model", default=openai_provider.DEFAULT_MODEL)
    parser.add_argument("--out", help="JSON output file (default: timestamped benchmark-results file)")
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 50:
        parser.error("--limit must be between 1 and 50")
    if args.region and (len(args.region) != 2 or not args.region.isascii() or not args.region.isalpha()):
        parser.error("--region must be a two-letter country code")
    console = Console()
    feed_url = args.feed_url or feed.feed_url_for(args.region)
    start = time.perf_counter()
    try:
        articles = prepare_articles(feed_url, args.limit)
    except Exception as exc:
        console.print(f"Feed or article fetching failed: {type(exc).__name__}")
        return 1
    fetch_ms = round((time.perf_counter() - start) * 1000, 2)
    if not articles:
        console.print("The feed returned no articles.")
        return 1
    console.print(f"Fetched {len(articles)} articles in {fetch_ms / 1000:.2f}s; "
                  f"{sum(item[0]['text_source'] == 'snippet' for item in articles)} use RSS snippets.")
    reports = []
    for provider, model in (("ollama", args.ollama_model), ("gemini", args.gemini_model), ("openai", args.openai_model)):
        console.print(f"Running {provider} ({model})...")
        reports.append(benchmark_provider(provider, model, args.ollama_url, args.hint, articles))
    table = Table("Provider", "Model", "OK / Errors", "Total", "Mean", "Median", "P95")
    for report in reports:
        fmt = lambda value: f"{value / 1000:.2f}s" if value is not None else "-"
        table.add_row(report["provider"], report["model"], f"{report['succeeded']} / {report['failed']}",
                      fmt(report["elapsed_ms"]), fmt(report["mean_ms"]), fmt(report["median_ms"]), fmt(report["p95_ms"]))
        for result in report["results"]:
            if result["error"]:
                console.print(f"{report['provider']} | {result['title']}: {result['error']}")
    console.print(table)
    output_path = args.out or f"benchmark-results-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}.json"
    with open(output_path, "w" if args.out else "x", encoding="utf-8") as output:
        json.dump({"feed_url": feed_url, "article_count": len(articles), "fetch_ms": fetch_ms,
                   "filter_applied": bool(args.hint), "providers": reports}, output, indent=2, ensure_ascii=False)
    console.print(f"Wrote {output_path}")
    return int(any(report["failed"] for report in reports))


if __name__ == "__main__":
    raise SystemExit(main())