"""Loads non-secret local cloud settings from an untracked cloud.config file.

Process environment variables always take precedence over cloud.config so
Cloud Run deployments and CLI overrides continue to work as expected.
"""

from __future__ import annotations

import os
from pathlib import Path

CONFIG_FILENAME = "cloud.config"


def _resolve_config_path(path: str | os.PathLike[str] | None = None) -> Path | None:
    if path is not None:
        candidate = Path(path)
        return candidate if candidate.is_file() else None

    env_path = os.environ.get("CLOUD_CONFIG_PATH")
    if env_path:
        candidate = Path(env_path)
        return candidate if candidate.is_file() else None

    for directory in (Path.cwd(), Path(__file__).resolve().parent.parent):
        candidate = directory / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    return None


def load_cloud_config(path: str | os.PathLike[str] | None = None) -> dict[str, str]:
    """Parse KEY=VALUE pairs from cloud.config, returning an empty dict if absent."""
    config_path = _resolve_config_path(path)
    if config_path is None:
        return {}

    values: dict[str, str] = {}
    for raw_line in config_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def get_cloud_config(
    key: str,
    default: str | None = None,
    path: str | os.PathLike[str] | None = None,
) -> str | None:
    """Return a cloud config value, preferring process env vars over cloud.config."""
    if key in os.environ:
        return os.environ[key]
    value = load_cloud_config(path).get(key)
    if value:
        return value
    return default
