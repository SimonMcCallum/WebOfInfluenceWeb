"""Content-addressed raw document store with a sidecar manifest.

Every downloaded file is kept byte-for-byte under raw/<source_id>/<sha256>.<ext>
with a JSON sidecar describing where it came from. Facts loaded into the
database carry source_document_id so any claim on the site can be traced to
the exact PDF/page it was read from.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import shutil
import socket
from datetime import datetime, timezone
from pathlib import Path

from . import config


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_sidecar(path: Path, meta: dict) -> Path:
    side = path.with_name(path.name + ".meta.json")
    side.write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    return side


def save_bytes(dest_dir: Path, filename: str, data: bytes, meta: dict) -> Path:
    """Used by collectors (PC or server) to drop a file into an inbox folder."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in filename)[:150] or "download"
    path = dest_dir / safe
    if path.exists() and hashlib.sha256(data).hexdigest() != sha256_file(path):
        stem, suf = path.stem, path.suffix
        path = dest_dir / f"{stem}-{hashlib.sha256(data).hexdigest()[:8]}{suf}"
    path.write_bytes(data)
    meta = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "fetched_at": now_iso(),
        "fetched_by": socket.gethostname(),
        **meta,
    }
    write_sidecar(path, meta)
    return path


def ingest_inbox(conn=None, source_id: str | None = None) -> list[dict]:
    """Move inbox/<source_id>/* into raw/ and register them in source_documents.

    With source_id, only that source's folder is ingested (other collectors may
    still be writing to theirs).
    """
    results = []
    root = config.INBOX_DIR / source_id if source_id else config.INBOX_DIR
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.name.endswith(".meta.json"):
            continue
        side = f.with_name(f.name + ".meta.json")
        meta = json.loads(side.read_text()) if side.exists() else {}
        src = meta.get("source_id") or f.relative_to(config.INBOX_DIR).parts[0]
        digest = sha256_file(f)
        ext = f.suffix.lower() or (mimetypes.guess_extension(meta.get("content_type", "")) or "")
        dest = config.RAW_DIR / src / f"{digest}{ext}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.move(str(f), dest)
        else:
            f.unlink()
        meta.update({"sha256": digest, "bytes": dest.stat().st_size, "source_id": src,
                     "original_name": f.name, "archive_path": str(dest.relative_to(config.DATA_DIR))})
        write_sidecar(dest, meta)
        if side.exists():
            side.unlink()
        doc_id = register(conn, meta) if conn is not None else None
        results.append({"id": doc_id, "path": dest, **meta})
    return results


def register(conn, meta: dict) -> int:
    """Insert (or find) the source_documents row for a stored file."""
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM source_documents WHERE sha256=%s", (meta["sha256"],))
        row = cur.fetchone()
        if row:
            return row["id"]
        cur.execute(
            """INSERT INTO source_documents
               (source_id, url, title, sha256, content_type, bytes, published_date,
                period_start, period_end, fetched_at, fetched_by, archive_path)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                meta.get("source_id"), meta.get("url"), (meta.get("title") or meta.get("link_text") or "")[:512] or None,
                meta["sha256"], meta.get("content_type"), meta.get("bytes"), meta.get("published_date"),
                meta.get("period_start"), meta.get("period_end"),
                (meta.get("fetched_at") or "")[:19].replace("T", " ") or None,
                meta.get("fetched_by"), meta.get("archive_path"),
            ),
        )
        return cur.lastrowid


def iter_raw(source_id: str):
    """Yield (path, meta) for every stored document of a source."""
    for side in sorted((config.RAW_DIR / source_id).glob("*.meta.json")):
        path = side.with_name(side.name[: -len(".meta.json")])
        if path.exists():
            yield path, json.loads(side.read_text())
