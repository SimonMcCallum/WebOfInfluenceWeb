"""`woi status`: what is in the database and the raw store."""
from __future__ import annotations

from .. import config
from ..db import connect

TABLES = [
    "people", "organizations", "donors", "donations", "party_donations", "parliament_memberships",
    "ministerial_roles", "meetings", "meeting_participants", "interest_declarations", "company_roles",
    "securities", "security_prices", "holding_disclosures", "policy_items", "policy_impacts",
    "candidacies", "politicians", "influence_entities", "influence_activity", "donor_company_leads",
    "source_documents", "review_tasks",
]


def print_status() -> None:
    conn = connect()
    try:
        with conn.cursor() as cur:
            for t in TABLES:
                try:
                    cur.execute(f"SELECT COUNT(*) n FROM `{t}`")
                    print(f"  {t:24} {cur.fetchone()['n']:>8}")
                except Exception as e:  # table not migrated yet
                    print(f"  {t:24} {'—':>8}  ({e.args[-1] if e.args else e})")
            cur.execute("SELECT source_id, COUNT(*) n, SUM(parse_status='parsed') parsed FROM source_documents GROUP BY source_id")
            rows = cur.fetchall()
            if rows:
                print("\n  documents by source:")
                for r in rows:
                    print(f"    {r['source_id']:32} {r['n']:>5} ({r['parsed'] or 0} parsed)")
            cur.execute("SELECT task_type, COUNT(*) n FROM review_tasks WHERE status='open' GROUP BY task_type")
            for r in cur.fetchall():
                print(f"  open review tasks: {r['task_type']} = {r['n']}")
    finally:
        conn.close()
    inbox = [p for p in config.INBOX_DIR.rglob("*") if p.is_file() and not p.name.endswith(".meta.json")] if config.INBOX_DIR.exists() else []
    print(f"\n  data dir {config.DATA_DIR}; {len(inbox)} file(s) waiting in inbox/")
