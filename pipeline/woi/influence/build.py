"""`woi influence build`: politicians, entities and the activity ledger.

Everything here is derived from loaded records, so it can be rerun at any time.
Entities keep their ids and review decisions; the ledger is replaced.
"""
from __future__ import annotations

import csv
from collections import Counter
from datetime import datetime

from .. import config
from ..db import transaction
from .leads import build_leads
from .orgs import NOT_EXTERNAL, classify_donor, clean_donor, contact_kind, find_orgs, has_address, name_key
from .parties import PartyIndex

POLITICIAN_SQL = """
SELECT p.id, TRIM(CONCAT(p.first_name, ' ', p.last_name)) name,
       (SELECT MAX(parliament_no) FROM parliament_memberships m WHERE m.person_id = p.id) latest_parliament,
       EXISTS(SELECT 1 FROM parliament_memberships m WHERE m.person_id = p.id AND m.parliament_no = 54) was_54,
       EXISTS(SELECT 1 FROM ministerial_roles r WHERE r.person_id = p.id) minister
FROM people p
WHERE p.id IN (SELECT person_id FROM candidacies UNION SELECT person_id FROM parliament_memberships
               UNION SELECT person_id FROM ministerial_roles UNION SELECT candidate_person_id FROM donations)"""


def build() -> Counter:
    stats: Counter = Counter()
    unmatched: Counter = Counter()
    with transaction() as conn, conn.cursor() as cur:
        parties = PartyIndex(conn)
        cur.execute("""INSERT IGNORE INTO candidacies (person_id, election_year, party_id, electorate_id, source)
                       SELECT people_id, year, party_id, electorate_id, 'candidate_return' FROM candidate_overview""")
        party_of = _politicians(cur, parties, stats)
        ents = Entities(cur)
        cur.execute("DELETE FROM influence_activity")
        _party_money(cur, ents, parties, stats)
        _candidate_money(cur, ents, party_of, stats)
        _diaries(cur, ents, party_of, stats, unmatched)
        cur.execute("""DELETE FROM influence_entities WHERE review_status='unreviewed'
                       AND id NOT IN (SELECT entity_id FROM influence_activity)""")
        stats["stale_entities_removed"] = cur.rowcount
        _link_companies(cur, stats)
        build_leads(cur, stats)
    config.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    with (config.EXPORT_DIR / "unmatched_meeting_titles.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["entries", "title"])
        w.writerows((n, t) for t, n in unmatched.most_common())
    for k, v in stats.items():
        print(f"  {k:34} {v:>7}")
    return stats


def _politicians(cur, parties: PartyIndex, stats: Counter) -> dict[int, int | None]:
    cur.execute("SELECT person_id, election_year, party_id, electorate_id FROM candidacies ORDER BY election_year")
    stood: dict[int, list] = {}
    for r in cur.fetchall():
        stood.setdefault(r["person_id"], []).append(r)
    cur.execute("SELECT person_id, parliament_no, party_id, electorate_id FROM parliament_memberships ORDER BY parliament_no")
    sat = {r["person_id"]: r for r in cur.fetchall()}
    current = max((r["parliament_no"] for r in sat.values()), default=None)
    cur.execute(POLITICIAN_SQL)
    rows, now, party_of = cur.fetchall(), datetime.now(), {}
    cur.execute("DELETE FROM politicians")
    for p in rows:
        runs = stood.get(p["id"], [])
        # A sitting member's seat comes from the roster; everyone else's from their last candidacy.
        is_current = p["latest_parliament"] == current
        last = sat[p["id"]] if is_current or (p["id"] in sat and not runs) else (runs[-1] if runs else {})
        party_of[p["id"]] = party = parties.of(last.get("party_id"))
        years = [r["election_year"] for r in runs]
        cur.execute("""INSERT INTO politicians (person_id, name, party_id, electorate_id, is_current_mp, was_mp_54, is_minister_54,
                           first_election, last_election, elections_contested, built_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (p["id"], p["name"], party, last.get("electorate_id"), is_current, p["was_54"], p["minister"],
                     min(years, default=None), max(years, default=None), len(years), now))
        stats["politicians"] += 1
        stats["current_mps"] += is_current
    return party_of


class Entities:
    def __init__(self, cur):
        self.cur = cur
        cur.execute("SELECT id, kind, name_key FROM influence_entities")
        self.ids = {(r["kind"], r["name_key"]): r["id"] for r in cur.fetchall()}

    def get(self, kind: str, name: str, category: str, basis: str) -> int | None:
        key = name_key(name)[:255]
        if not key:
            return None
        external = category not in NOT_EXTERNAL
        if (kind, key) not in self.ids:
            self.cur.execute("""INSERT INTO influence_entities (kind, name, name_key, category, category_basis, is_external)
                                VALUES (%s,%s,%s,%s,%s,%s)""", (kind, name[:255], key, category, basis, external))
            self.ids[kind, key] = self.cur.lastrowid
        elif basis == "curated":  # outranks an earlier guess, never a person's decision
            self.cur.execute("""UPDATE influence_entities SET name=%s, category=%s, category_basis='curated', is_external=%s
                                WHERE id=%s AND review_status='unreviewed' AND category_basis<>'manual'""",
                             (name, category, external, self.ids[kind, key]))
        return self.ids[kind, key]

    def donor(self, raw: str) -> int | None:
        name = clean_donor(raw)
        kind, category, basis = classify_donor(name)
        if basis == "curated":
            from .orgs import find_curated
            name = find_curated(name)[0].name
        if kind == "individual" and (has_address(name) or len(name_key(name)) < 4):
            category = "unreadable_name"
        return self.get(kind, name, category, basis)


def _add(cur, **row) -> None:
    cols = ", ".join(row)
    cur.execute(f"INSERT IGNORE INTO influence_activity ({cols}) VALUES ({', '.join(['%s'] * len(row))})", tuple(row.values()))


def _donor_name(r: dict) -> str:
    return (r["org_name"] or f"{r['first_name'] or ''} {r['last_name'] or ''}").strip()


def _party_money(cur, ents: Entities, parties: PartyIndex, stats: Counter) -> None:
    cur.execute("SELECT DISTINCT party_id, year FROM party_donations WHERE return_type='annual' AND superseded=0 AND is_aggregate=0")
    annual = {(parties.of(r["party_id"]), r["year"]) for r in cur.fetchall()}
    cur.execute("""SELECT pd.*, d.first_name, d.last_name, d.org_name FROM party_donations pd JOIN donors d ON d.id = pd.donor_id
                   WHERE pd.superseded=0 AND pd.is_aggregate=0 AND pd.kind IN ('donation','loan','contribution')""")
    for r in cur.fetchall():
        eid = ents.donor(_donor_name(r))
        if eid is None:
            stats["party_rows_without_name"] += 1
            continue
        party = parties.of(r["party_id"])
        # A large gift is notified within days and appears again in the annual return.
        repeated = r["return_type"] == "notice" and (party, r["year"]) in annual
        _add(cur, entity_id=eid, party_id=party, activity="party_loan" if r["kind"] == "loan" else "party_donation",
             activity_date=r["date_received"], year=r["year"], amount=r["amount"], counts_in_total=not repeated,
             description=f"{r['return_type']} return" + (f", via {r['via_name']}" if r["via_name"] else ""), match_method="donor_return",
             source_table="party_donations", source_row_id=r["id"], source_document_id=r["source_document_id"], source_page=r["source_page"])
        stats["party_money_rows"] += 1
        stats["notices_repeated_in_annual"] += repeated


def _candidate_money(cur, ents: Entities, party_of: dict, stats: Counter) -> None:
    cur.execute("SELECT x.*, d.first_name, d.last_name, d.org_name FROM donations x JOIN donors d ON d.id = x.donor_id ORDER BY x.id")
    seen = set()
    for r in cur.fetchall():
        eid = ents.donor(_donor_name(r))
        if eid is None:
            stats["candidate_rows_without_name"] += 1
            continue
        # Most 2011 returns were loaded twice. Keep both rows, count one.
        same = (r["donor_id"], r["candidate_person_id"], r["date"], r["amount"], r["location"], r["notes"])
        repeated = same in seen
        seen.add(same)
        stats["candidate_rows_repeated"] += repeated
        _add(cur, entity_id=eid, person_id=r["candidate_person_id"], party_id=party_of.get(r["candidate_person_id"]),
             activity="candidate_donation", activity_date=r["date"], year=int(r["year"]), amount=r["amount"], counts_in_total=not repeated,
             description=r["money_or_goods_services"], match_method="donor_return", source_table="donations", source_row_id=r["id"])
        stats["candidate_money_rows"] += 1


def _diaries(cur, ents: Entities, party_of: dict, stats: Counter, unmatched: Counter) -> None:
    cur.execute("SELECT id, date, type, title, with_text, minister_person_id, source_document_id, source_page FROM meetings")
    for m in cur.fetchall():
        title = (m["title"] or "").strip()
        kind = contact_kind(m["type"], title)
        if kind is None:
            stats["diary_media_or_internal"] += 1
            continue
        orgs = find_orgs(title, m["with_text"] or "")
        stats["diary_entries_with_organisation" if orgs else "diary_entries_unmatched"] += 1
        if not orgs:
            unmatched[title] += 1
        for org in orgs:
            eid = ents.get("organisation", org.name, org.category, org.basis)
            if eid is None:
                continue
            _add(cur, entity_id=eid, person_id=m["minister_person_id"], party_id=party_of.get(m["minister_person_id"]),
                 activity="diary_contact", contact_kind=kind, activity_date=m["date"], year=m["date"].year if m["date"] else None,
                 description=title[:512], match_method=org.basis, source_table="meetings", source_row_id=m["id"],
                 source_document_id=m["source_document_id"], source_page=m["source_page"])
            stats["diary_contacts"] += 1


def _link_companies(cur, stats: Counter) -> None:
    """Attach an NZBN only when the full registered name agrees, never on the shortened form."""
    cur.execute("SELECT id, name, nzbn, company_number FROM organizations ORDER BY nzbn IS NULL, id")
    reg: dict[str, dict] = {}
    for o in cur.fetchall():
        reg.setdefault(name_key(o["name"]), o)
    cur.execute("SELECT id, name_key FROM influence_entities WHERE kind='organisation'")
    for e in cur.fetchall():
        o = reg.get(e["name_key"]) or {}
        cur.execute("UPDATE influence_entities SET organization_id=%s, nzbn=%s, company_number=%s WHERE id=%s",
                    (o.get("id"), o.get("nzbn"), o.get("company_number"), e["id"]))
        stats["entities_with_company_record"] += bool(o.get("nzbn") or o.get("company_number"))


EXPORTS = {
    "politicians": "SELECT * FROM v_influence_politicians ORDER BY is_current_mp DESC, name",
    "organisations": """SELECT * FROM v_influence_entities WHERE kind='organisation'
                        ORDER BY party_donations + candidate_donations DESC, meetings DESC""",
    "individual_donors": """SELECT * FROM v_influence_entities WHERE kind='individual'
                            ORDER BY party_donations + candidate_donations DESC""",
    # Name-only matches for a reviewer to check, strongest first. Not findings.
    "donor_company_leads_UNCONFIRMED": """SELECT * FROM v_donor_company_leads ORDER BY same_name_as_politician,
                                          people_with_name, timing, donated DESC, donor, company""",
    "donor_minister_overlap": "SELECT * FROM v_influence_overlap ORDER BY donated DESC",
    "activity": """SELECT a.id, e.name entity, e.kind, e.category, a.activity, a.contact_kind, a.activity_date, a.year, a.amount,
                          a.counts_in_total, p.name politician, pa.name party, a.description, a.match_method, s.url source_url, a.source_page
                   FROM influence_activity a JOIN influence_entities e ON e.id = a.entity_id
                   LEFT JOIN politicians p ON p.person_id = a.person_id LEFT JOIN parties pa ON pa.id = a.party_id
                   LEFT JOIN source_documents s ON s.id = a.source_document_id ORDER BY a.activity, a.activity_date""",
}


def export() -> None:
    out = config.EXPORT_DIR / "influence"
    out.mkdir(parents=True, exist_ok=True)
    with transaction() as conn, conn.cursor() as cur:
        for name, sql in EXPORTS.items():
            cur.execute(sql)
            header, rows = [c[0] for c in cur.description], cur.fetchall()
            with (out / f"{name}.csv").open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(header)
                w.writerows(r.values() for r in rows)
            print(f"  {out / name}.csv  {len(rows)} rows")
