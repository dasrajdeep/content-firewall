"""Structured latency metrics helpers for feed fetching, decision evaluation, and summarization."""

from __future__ import annotations

import json
import logging
import math
import sys
import time
from typing import Any, Iterable

metrics_logger = logging.getLogger("contentfirewall.metrics")
metrics_logger.setLevel(logging.INFO)
if not any(getattr(h, "_cf_metrics_handler", False) for h in metrics_logger.handlers):
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setLevel(logging.INFO)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    setattr(_handler, "_cf_metrics_handler", True)
    metrics_logger.addHandler(_handler)


def elapsed_ms(start_perf: float) -> int:
    """Return non-negative elapsed wall time in integer milliseconds."""
    return max(0, round((time.perf_counter() - start_perf) * 1000))


def _percentile(sorted_vals: list[int], pct: float) -> int:
    if not sorted_vals:
        return 0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = max(0, min(len(sorted_vals) - 1, math.ceil((pct / 100.0) * len(sorted_vals)) - 1))
    return sorted_vals[rank]


def summarize_durations(values: Iterable[int | float | None]) -> dict[str, int | float]:
    """Compute count, total, avg, p50, p95, and max duration statistics (in ms)."""
    clean = sorted(max(0, round(float(v))) for v in values if isinstance(v, (int, float)))
    if not clean:
        return {
            "count": 0,
            "totalMs": 0,
            "avgMs": 0.0,
            "p50Ms": 0,
            "p95Ms": 0,
            "maxMs": 0,
        }
    total = sum(clean)
    return {
        "count": len(clean),
        "totalMs": total,
        "avgMs": round(total / len(clean), 1),
        "p50Ms": _percentile(clean, 50.0),
        "p95Ms": _percentile(clean, 95.0),
        "maxMs": clean[-1],
    }


def emit_metric_log(event: str, payload: dict[str, Any]) -> None:
    """Emit a structured JSON log record parsed automatically into jsonPayload by Cloud Logging."""
    record = {"severity": "INFO", "metricEvent": event, **payload}
    try:
        metrics_logger.info(json.dumps(record, sort_keys=True, default=str))
    except Exception:
        metrics_logger.info("metricEvent=%s", event)
