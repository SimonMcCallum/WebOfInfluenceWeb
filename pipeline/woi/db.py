"""Database access and schema migrations."""
from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import datetime

from . import config


def connect():
    import pymysql

    s = config.db_settings()
    return pymysql.connect(
        host=s["host"], port=s["port"], user=s["user"], password=s["password"],
        database=s["database"], charset="utf8mb4", autocommit=False,
        cursorclass=pymysql.cursors.DictCursor,
        # Several loaders run at once; REPEATABLE READ snapshots make one loader's
        # upserts/deletes fail on rows another loader committed meanwhile.
        init_command="SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED",
    )


@contextmanager
def transaction():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _statements(sql: str) -> list[str]:
    """Split a migration on ';' at end of line, dropping comment-only chunks."""
    body = "\n".join(l for l in sql.splitlines() if not l.lstrip().startswith("--"))
    return [s.strip() for s in re.split(r";\s*$", body, flags=re.M) if s.strip()]


def migrate(dry_run: bool = False) -> list[str]:
    """Apply deploy/php-api/migrations/NNN_*.sql not yet in schema_migrations.

    MySQL/MariaDB DDL auto-commits, so a failure mid-file leaves earlier
    statements applied; the version is recorded only when the whole file
    succeeds, and the error names the statement to fix by hand.
    """
    applied: list[str] = []
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version VARCHAR(64) PRIMARY KEY, applied_at DATETIME NOT NULL)"
            )
            cur.execute("SELECT version FROM schema_migrations")
            done = {r["version"] for r in cur.fetchall()}
        for path in sorted(config.MIGRATIONS_DIR.glob("[0-9][0-9][0-9]_*.sql")):
            version = path.stem
            if version in done:
                continue
            if dry_run:
                applied.append(version)
                continue
            with conn.cursor() as cur:
                for i, stmt in enumerate(_statements(path.read_text()), 1):
                    try:
                        cur.execute(stmt)
                    except Exception as e:
                        raise RuntimeError(f"{path.name} statement {i} failed: {e}\n{stmt[:300]}") from e
                cur.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (%s, %s)",
                    (version, datetime.now()),
                )
            conn.commit()
            applied.append(version)
    finally:
        conn.close()
    return applied
