"""Load policy evidence: stakeholder groups (seed) and RIS documents → policy_items.

The responsible minister is whoever currently holds the RIS's ministerial
portfolio in ministerial_roles. Portfolios move in reshuffles, so the match
is recorded as a review task whenever the RIS was signed before the roster
snapshot could vouch for it (ministerial_roles has no start dates yet).
"""
from __future__ import annotations

import json

import yaml

from ..analysis.impacts import GROUPS_FILE
from ..db import transaction
from ..names import fold
from ..resolve import Resolver
from ..store import iter_raw

RIS_SOURCE = "regulatory_impact_statements"


def seed_groups() -> int:
    groups = yaml.safe_load(GROUPS_FILE.read_text())["groups"]
    with transaction() as conn, conn.cursor() as cur:
        for g in groups:
            cur.execute(
                """INSERT INTO stakeholder_groups (code, name, kind, anzsic_code, population_estimate, description)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON DUPLICATE KEY UPDATE name=VALUES(name), kind=VALUES(kind), anzsic_code=VALUES(anzsic_code),
                       population_estimate=VALUES(population_estimate), description=VALUES(description)""",
                (g["code"], g["name"], g["kind"], g.get("anzsic_code"), g.get("population_estimate"),
                 f"population source (UNVERIFIED): {g['source']}" if g.get("source") else None),
            )
    print(f"seeded {len(groups)} stakeholder groups")
    return len(groups)


def load_ris() -> None:
    with transaction() as conn:
        res = Resolver(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT person_id, portfolio FROM ministerial_roles WHERE role_title IN ('Minister','Prime Minister')")
            holders = {fold(r["portfolio"]): r["person_id"] for r in cur.fetchall()}
        n = 0
        for path, meta in iter_raw(RIS_SOURCE):
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM source_documents WHERE sha256=%s", (meta["sha256"],))
                row = cur.fetchone()
            if not row:
                continue
            doc_id = row["id"]
            if path.suffix == ".json":  # metadata only (no PDF published)
                meta = {**meta, **json.loads(path.read_text())}
            portfolio = (meta.get("portfolio") or "").split(",")[0].strip()
            minister = holders.get(fold(portfolio))
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO policy_items (kind, title, reference, portfolio, responsible_person_id,
                           announced_date, decided_date, status, url, ris_url, source_document_id)
                       VALUES ('cabinet_decision',%s,%s,%s,%s,%s,%s,'ris_published',%s,%s,%s)
                       ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id), title=VALUES(title), portfolio=VALUES(portfolio),
                           responsible_person_id=VALUES(responsible_person_id), decided_date=VALUES(decided_date),
                           ris_url=VALUES(ris_url), source_document_id=VALUES(source_document_id)""",
                    ((meta.get("title") or "")[:512], meta.get("reference") or meta["sha256"][:16], portfolio[:255] or None,
                     minister, meta.get("published_date"), meta.get("signed_date"), meta.get("page_url"),
                     meta.get("url") if path.suffix == ".pdf" else None, doc_id),
                )
                pid = cur.lastrowid
                cur.execute("UPDATE source_documents SET parse_status='parsed', published_date=%s WHERE id=%s",
                            (meta.get("published_date"), doc_id))
            if minister and pid:
                res.review("entity_match", "policy_items", pid,
                           f"Responsible minister for '{(meta.get('title') or '')[:120]}' ({portfolio}, signed {meta.get('signed_date')})",
                           {"portfolio": portfolio, "signed": meta.get("signed_date"), "agency": meta.get("agency")},
                           {"action": "confirm", "person_id": minister}, 6)
            n += 1
        print(f"loaded {n} RIS policy item(s)")
