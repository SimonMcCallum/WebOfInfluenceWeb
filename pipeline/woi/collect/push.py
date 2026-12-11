"""Copy collected files from a PC's inbox to the server's inbox over SSH.

Uses the system `scp` (bundled with OpenSSH on Linux, macOS and Windows 10+).
Files that copy successfully move to inbox-sent/ so a rerun only sends new ones.
"""
from __future__ import annotations

import shutil
import subprocess

from .. import config


def push(dest: str) -> int:
    sent_dir = config.DATA_DIR / "inbox-sent"
    sources = [d for d in config.INBOX_DIR.iterdir() if d.is_dir()] if config.INBOX_DIR.exists() else []
    if not sources:
        print(f"nothing to push in {config.INBOX_DIR}")
        return 0
    for src in sources:
        files = [f for f in src.iterdir() if f.is_file()]
        if not files:
            continue
        print(f"pushing {len(files)} file(s) from {src.name} → {dest}{src.name}/")
        host, _, remote_dir = dest.partition(":")
        subprocess.run(["ssh", host, f"mkdir -p '{remote_dir.rstrip('/')}/{src.name}'"], check=True)
        r = subprocess.run(["scp", "-q", *map(str, files), f"{dest.rstrip('/')}/{src.name}/"])
        if r.returncode != 0:
            print("  scp failed; files left in inbox")
            return r.returncode
        (sent_dir / src.name).mkdir(parents=True, exist_ok=True)
        for f in files:
            shutil.move(str(f), sent_dir / src.name / f.name)
    print("done. On the server run:  python -m woi ingest")
    return 0
