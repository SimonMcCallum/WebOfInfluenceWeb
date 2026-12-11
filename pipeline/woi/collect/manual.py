"""Import files you downloaded by hand (in your everyday browser) into the inbox.

For sites that block even a person driving the collector's browser: download
the PDFs/spreadsheets normally into a folder, then

    python -m woi import <folder> <source_id> [--url-prefix https://...]

Each file is copied to inbox/<source_id>/ with a sidecar recording the original
filename, its modified time and that it was collected manually. Files already
imported (same SHA-256) are skipped.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

from .. import config
from ..store import save_bytes

EXTS = {".pdf", ".xlsx", ".xls", ".csv", ".docx", ".doc", ".html", ".htm"}


def import_folder(folder: str, source_id: str, url_prefix: str | None = None) -> int:
    root = Path(folder).expanduser()
    if not root.is_dir():
        print(f"not a folder: {root}")
        return 2
    seen_file = config.DATA_DIR / "collector-state" / f"manual-{source_id}.sha256"
    seen_file.parent.mkdir(parents=True, exist_ok=True)
    seen = set(seen_file.read_text().split()) if seen_file.exists() else set()
    n = skipped = 0
    with seen_file.open("a") as log:
        for f in sorted(root.rglob("*")):
            if not f.is_file() or f.suffix.lower() not in EXTS or f.name.endswith(".meta.json"):
                continue
            data = f.read_bytes()
            h = hashlib.sha256(data).hexdigest()
            if h in seen:
                skipped += 1
                continue
            meta = {
                "source_id": source_id,
                "collector": "manual-import",
                "original_name": f.name,
                "file_modified_at": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(),
                "link_text": f.stem.replace("_", " ").replace("-", " "),
            }
            if url_prefix:
                meta["url"] = url_prefix.rstrip("/") + "/" + f.name
            save_bytes(config.INBOX_DIR / source_id, f.name, data, meta)
            log.write(h + "\n")
            seen.add(h)
            n += 1
    print(f"imported {n} file(s) into {config.INBOX_DIR / source_id} ({skipped} already imported)")
    print("Next: python -m woi push")
    return 0
