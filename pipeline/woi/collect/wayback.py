"""Fetch documents from the Internet Archive's copies of bot-walled sites.

web.archive.org serves the original bytes at /web/<timestamp>id_/<url>, which
works from the server without a browser. Coverage is partial (whatever the
archive happened to crawl), so this fills the database quickly while the
headed collector fills the gaps. The sidecar keeps the ORIGINAL url as `url`
so documents dedupe against later direct downloads by content hash.
"""
from __future__ import annotations

import time
from urllib.parse import unquote

import requests

from .. import config
from ..store import save_bytes

CDX = "https://web.archive.org/cdx/search/cdx"


def _get(url: str, **kw) -> requests.Response:
    """archive.org refuses connections when hit too fast; back off and retry."""
    for wait in (30, 60, 120, 300, 600):
        try:
            r = requests.get(url, headers={"User-Agent": config.USER_AGENT}, **kw)
            if r.status_code not in (429, 503):
                r.raise_for_status()
                return r
        except (requests.ConnectionError, requests.Timeout) as e:
            print(f"  .. archive.org unavailable ({type(e).__name__}); waiting {wait}s")
        time.sleep(wait)
    raise RuntimeError(f"archive.org kept refusing {url}")


def list_captures(prefix: str, pattern: str) -> list[dict]:
    # Bot-walled sites sometimes got archived as their challenge page (a 200
    # text/html at a .pdf URL); filtering before collapse picks a real capture.
    r = _get(CDX, params={
        "url": prefix, "matchType": "prefix",
        "filter": [f"original:{pattern}", "statuscode:200", "!mimetype:text/html"],
        "collapse": "urlkey", "fl": "original,timestamp,mimetype,length",
    }, timeout=300)
    out = []
    for line in r.text.splitlines():
        parts = line.split(" ")
        if len(parts) == 4:
            out.append(dict(zip(("url", "timestamp", "mimetype", "length"), parts)))
    return out


def _known_urls(source_id: str) -> set[str]:
    import json
    known = set()
    for d in (config.RAW_DIR / source_id, config.INBOX_DIR / source_id):
        for side in d.glob("*.meta.json") if d.exists() else []:
            known.add(json.loads(side.read_text()).get("url"))
    return known


def fetch(source_id: str, prefixes: list[str], pattern: str, delay: float = 6.0) -> int:
    known = _known_urls(source_id)
    n = 0
    for prefix in prefixes:
        caps = list_captures(prefix, pattern)
        print(f"{prefix}: {len(caps)} capture(s)")
        for c in caps:
            if c["url"] in known:
                continue
            raw = f"https://web.archive.org/web/{c['timestamp']}id_/{c['url']}"
            try:
                r = _get(raw, timeout=120)
            except (requests.RequestException, RuntimeError) as e:
                print(f"  !! {e}")
                continue
            name = unquote(c["url"].rsplit("/", 1)[-1])
            save_bytes(config.INBOX_DIR / source_id, name, r.content, {
                "source_id": source_id, "url": c["url"], "archive_url": raw,
                "title": name.rsplit(".", 1)[0], "content_type": c["mimetype"], "via": "wayback",
                "wayback_timestamp": c["timestamp"],
            })
            n += 1
            print(f"  saved {name}")
            time.sleep(delay)
    return n
