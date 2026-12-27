import argparse
import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from contentfirewall import gemini, openai_provider, sentiment
from contentfirewall.benchmark import benchmark_provider

ROOT = Path(__file__).resolve().parent
DEFAULT_DATASET = ROOT / "data" / "articles.jsonl"
DEFAULT_RESULTS = ROOT / "results"
DEFAULT_OLLAMA_CONFIG = ROOT / "ollama_models.json"


def load_ollama_models(path: Path) -> list[str]:
    with path.open(encoding="utf-8") as source:
        config = json.load(source)
    if not isinstance(config, dict) or not isinstance(config.get("models"), list) or not config["models"]:
        raise ValueError("expected a non-empty 'models' array")
    if any(not isinstance(model, str) or not model.strip() for model in config["models"]):
        raise ValueError("every model must be a non-empty string")
    return list(dict.fromkeys(model.strip() for model in config["models"]))


def load_articles(path: Path, limit: int | None) -> list[tuple[dict, str]]:
    articles = []
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON on line {line_number}") from exc
            if not isinstance(record, dict) or not all(isinstance(record.get(key), str) and record[key].strip() for key in ("title", "url", "text", "text_source")):
                raise ValueError(f"Missing article fields on line {line_number}")
            metadata = {
                "title": record["title"], "link": record["url"],
                "text_source": record["text_source"], "fetch_ms": None,
            }
            articles.append((metadata, record["text"]))
            if limit is not None and len(articles) == limit:
                break
    if not articles:
        raise ValueError("Dataset contains no articles")
    return articles


def plot_results(reports: list[dict], output: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axis = plt.subplots(figsize=(max(8, len(reports) * 2.2), 5), layout="constrained")
    positions = list(range(len(reports)))
    for metric, label, offset, color in (("median_ms", "Median", -0.18, "#176b6a"), ("p95_ms", "P95", 0.18, "#bd592a")):
        for index, report in enumerate(reports):
            value = report[metric]
            if value is not None:
                axis.bar(index + offset, value / 1000, width=0.36, color=color, label=label if index == 0 else None)
    labels = [f"{report['provider']}\n{report['model']}\n{report['succeeded']} ok / {report['failed']} failed"
              + (f" / {report['skipped']} skipped" if report.get("skipped") else "") for report in reports]
    axis.set_xticks(positions, labels)
    axis.set_ylabel("Seconds per successful request")
    axis.set_title("Article analysis latency")
    axis.grid(axis="y", alpha=0.2)
    from matplotlib.patches import Patch
    axis.legend(handles=[Patch(color="#176b6a", label="Median"), Patch(color="#bd592a", label="P95")])
    figure.savefig(output, dpi=160)
    plt.close(figure)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark LLM processing of saved RSS articles.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--limit", type=int, help="use the first N articles; default is the entire dataset")
    parser.add_argument("--provider", action="append", choices=("ollama", "gemini", "openai"), help="provider to benchmark; repeat to select multiple")
    parser.add_argument("--ollama-only", action="store_true", help="compare only local Ollama models")
    parser.add_argument("--ollama-model", action="append", help="Ollama model to benchmark; repeat to override the config")
    parser.add_argument("--ollama-config", type=Path, default=DEFAULT_OLLAMA_CONFIG, help="JSON file listing Ollama models")
    parser.add_argument("--ollama-url", default=sentiment.DEFAULT_OLLAMA_URL)
    parser.add_argument("--no-think", action="store_true", help="request Ollama models to disable thinking")
    parser.add_argument("--gemini-model", default=gemini.DEFAULT_MODEL)
    parser.add_argument("--openai-model", default=openai_provider.DEFAULT_MODEL)
    parser.add_argument("--hint", help="semantic filter applied to each request")
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS)
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.ollama_only and args.provider:
        parser.error("--ollama-only cannot be combined with --provider")
    providers = ["ollama"] if args.ollama_only else list(dict.fromkeys(args.provider or ["ollama", "gemini", "openai"]))
    if args.ollama_model and "ollama" not in providers:
        parser.error("--ollama-model requires the Ollama provider")
    if args.no_think and "ollama" not in providers:
        parser.error("--no-think requires the Ollama provider")
    try:
        import matplotlib
    except ImportError:
        parser.exit(2, "Install plotting dependencies with pip install -e '.[benchmark]'.\n")
    try:
        articles = load_articles(args.dataset, args.limit)
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(1, f"Unable to load dataset: {exc}\n")
    try:
        ollama_models = list(dict.fromkeys(args.ollama_model)) if args.ollama_model else (
            load_ollama_models(args.ollama_config) if "ollama" in providers else []
        )
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(2, f"Unable to load Ollama model config: {exc}\n")
    models = {
        "ollama": ollama_models,
        "gemini": [args.gemini_model],
        "openai": [args.openai_model],
    }
    print(f"Loaded {len(articles)} articles: {dict(Counter(item[0]['text_source'] for item in articles))}", flush=True)
    reports = []
    for provider in providers:
        for model in models[provider]:
            warmup = None
            if provider == "ollama":
                print(f"Warming Ollama model: {model}...", flush=True)
                start = time.perf_counter()
                try:
                    warmup_options = {"think": False} if args.no_think else {}
                    _, load_ms = sentiment.analyze_with_timing(articles[0][1], model, args.ollama_url, args.hint, **warmup_options)
                    warmup = {"elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
                              "load_ms": load_ms, "error": None}
                except sentiment.OllamaError as exc:
                    warmup = {"elapsed_ms": round((time.perf_counter() - start) * 1000, 2),
                              "load_ms": None, "error": str(exc)}
                if warmup["error"]:
                    print(f"  Warm-up failed: {warmup['error']}; skipping suite.", flush=True)
                    reports.append({"provider": provider, "model": model, "workers": 1,
                                    "elapsed_ms": 0, "succeeded": 0, "failed": 0, "skipped": len(articles),
                                    "mean_ms": None, "median_ms": None, "p95_ms": None,
                                    "results": [], "warmup": warmup, "think": False if args.no_think else None})
                    continue
                load_text = f"{warmup['load_ms'] / 1000:.3f}s" if warmup["load_ms"] is not None else "unavailable"
                print(f"  Model load: {load_text}; warm-up request: {warmup['elapsed_ms'] / 1000:.2f}s", flush=True)
            print(f"Running {provider}: {model} ({len(articles)} requests)...", flush=True)
            options = {"think": False} if provider == "ollama" and args.no_think else {}
            report = benchmark_provider(provider, model, args.ollama_url, args.hint, articles, **options)
            if provider == "ollama":
                report["think"] = False if args.no_think else None
            if warmup is not None:
                report["warmup"] = warmup
            reports.append(report)
            print(f"  {report['succeeded']} succeeded, {report['failed']} failed; total {report['elapsed_ms'] / 1000:.2f}s", flush=True)
    args.results_dir.mkdir(parents=True, exist_ok=True)
    name = f"article-benchmark-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    json_path = args.results_dir / f"{name}.json"
    plot_path = args.results_dir / f"{name}.png"
    report_data = {
        "dataset": str(args.dataset.resolve()), "article_count": len(articles),
        "text_sources": dict(Counter(item[0]["text_source"] for item in articles)),
        "filter_applied": bool(args.hint), "providers": reports,
    }
    with json_path.open("x", encoding="utf-8") as output:
        json.dump(report_data, output, ensure_ascii=False, indent=2)
    plot_results(reports, plot_path)
    print(f"Results: {json_path}\nPlot: {plot_path}", flush=True)
    return int(any(report["failed"] or report.get("warmup", {}).get("error") for report in reports))


if __name__ == "__main__":
    raise SystemExit(main())