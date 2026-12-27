import argparse
import json

from rich.console import Console
from rich.table import Table

from . import feed, sentiment
from .cache import SessionArticleCache
from .pipeline import analyze_feed, select_provider

COLORS = {"positive": "green", "neutral": "yellow", "negative": "red"}


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--provider", choices=("ollama", "gemini", "openai"), default="ollama")
    p.add_argument("--model", help="model name; defaults depend on the provider")
    p.add_argument("--ollama-url", default=sentiment.DEFAULT_OLLAMA_URL)
    p.add_argument("--feed-url", default=None, help="explicit feed URL; overrides --region and client region")
    p.add_argument("--region", help="two-letter country code for the Google News edition (console mode)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="contentfirewall")
    _common(parser)
    parser.add_argument("--out", default="results.json")
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="start the web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    cache = SessionArticleCache()

    if args.command == "serve":
        import uvicorn

        from .web import create_app

        uvicorn.run(
            create_app(args.model, args.ollama_url, args.feed_url, cache, provider=args.provider),
            host=args.host,
            port=args.port,
        )
        return 0

    provider, model = select_provider(args.provider, args.model, args.ollama_url)
    console = Console()
    table = Table(show_lines=True)
    for col in ("Title", "Sentiment", "Score", "Rationale", "Fetch", "LLM"):
        table.add_column(col, overflow="fold")
    results = []
    with console.status("Analyzing articles..."):
        try:
            for r in analyze_feed(
                args.limit, args.feed_url or feed.feed_url_for(args.region), model, args.ollama_url, None, cache,
                provider=provider,
            ):
                results.append(r)
                s = r["sentiment"]
                table.add_row(
                    r["title"],
                    f"[{COLORS[s]}]{s}[/]" if s else "-",
                    f"{r['score']:.2f}" if r["score"] is not None else "-",
                    r["rationale"] or f"[red]{r['error']}[/]",
                    f"{r['fetch_ms']} ms{' (cached)' if r['cached'] else ''}",
                    f"{r['llm_ms']} ms",
                )
        except RuntimeError as e:
            console.print(f"[red]{e}[/]")
            return 1
    console.print(table)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    console.print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
