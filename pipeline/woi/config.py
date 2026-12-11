"""Paths and credentials for the Web of Influence pipeline.

Everything is overridable by environment variables so the same package runs
on the home server (parse/load/analyse) and on a researcher's PC (browser
collection only, no database needed).
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "deploy" / "php-api" / "migrations"

# Raw document store. On the server: ~/woi-data. On a PC the
# default is ./woi-data next to wherever you run the collector.
DATA_DIR = Path(os.environ.get("WOI_DATA", Path.home() / "woi-data" if (Path.home() / "woi-data").is_dir() else "woi-data")).resolve()
RAW_DIR = DATA_DIR / "raw"          # content-addressed, never edited
INBOX_DIR = DATA_DIR / "inbox"      # browser downloads land here, then `woi ingest`
WORK_DIR = DATA_DIR / "work"        # intermediate parse output (JSONL)
EXPORT_DIR = DATA_DIR / "exports"
PROFILE_DIR = DATA_DIR / "browser-profile"

DOCKER_ENV = Path(os.environ.get("WOI_DOCKER_ENV", Path.home() / "docker" / ".env"))

USER_AGENT = (
    "WebOfInfluence-research/0.1 (+https://github.com/SimonMcCallum/WebOfInfluenceWeb; "
    "academic research on NZ political finance)"
)


def _docker_env(key: str) -> str | None:
    if not DOCKER_ENV.is_file():
        return None
    for line in DOCKER_ENV.read_text().splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def _container_ip(name: str) -> str | None:
    """woi-db publishes no host port; the host can still reach its bridge IP."""
    try:
        out = subprocess.run(
            ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", name],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.split()
        return out[0] if out else None
    except (OSError, subprocess.SubprocessError):
        return None


def db_settings() -> dict:
    return {
        "host": os.environ.get("WOI_DB_HOST") or _container_ip("woi-db") or "127.0.0.1",
        "port": int(os.environ.get("WOI_DB_PORT", "3306")),
        "user": os.environ.get("WOI_DB_USER", "woi"),
        "password": os.environ.get("WOI_DB_PASSWORD") or _docker_env("WOI_DB_PASSWORD") or "",
        "database": os.environ.get("WOI_DB_NAME", "webofinfluence"),
    }
