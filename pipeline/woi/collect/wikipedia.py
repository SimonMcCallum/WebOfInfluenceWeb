"""Fetch Wikipedia articles (parsed HTML) into the inbox with provenance.

Wikipedia is a secondary source: good for the roster of who holds which seat
and portfolio right now, never for the financial facts themselves.
"""
from __future__ import annotations

import json

import requests

from .. import config
from ..store import save_bytes

API = "https://en.wikipedia.org/w/api.php"


def fetch_article(title: str, source_id: str = "wikipedia_roster") -> dict:
    r = requests.get(
        API,
        params={"action": "parse", "page": title, "prop": "text|revid", "format": "json",
                "formatversion": 2, "redirects": 1},
        headers={"User-Agent": config.USER_AGENT}, timeout=60,
    )
    r.raise_for_status()
    data = r.json()
    if "parse" not in data:
        raise RuntimeError(f"Wikipedia: no article {title!r}: {data.get('error')}")
    p = data["parse"]
    url = f"https://en.wikipedia.org/w/index.php?title={p['title'].replace(' ', '_')}&oldid={p['revid']}"
    path = save_bytes(
        config.INBOX_DIR / source_id, f"{p['title'].replace(' ', '_')}-{p['revid']}.json",
        json.dumps(p, ensure_ascii=False).encode(),
        {"source_id": source_id, "url": url, "title": p["title"], "revid": p["revid"],
         "content_type": "application/json"},
    )
    return {"path": path, "title": p["title"], "revid": p["revid"], "html": p["text"], "url": url}
