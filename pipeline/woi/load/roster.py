"""Load the current Parliament's members and ministerial portfolios.

Source: the "54th New Zealand Parliament" Wikipedia article, member tables
grouped by party with section rows (Ministers in Cabinet, Ministers outside
Cabinet, Parliamentary Under-Secretaries, Members of Parliament, and
resigned/died/expelled). Portfolios come from the <li> items in the last
column. Rows are replaced wholesale on each load from this source.
"""
from __future__ import annotations

import re
from datetime import date

from bs4 import BeautifulSoup

from ..collect.wikipedia import fetch_article
from ..db import transaction
from ..names import canon_party, fold
from ..resolve import Resolver
from ..store import ingest_inbox

PARLIAMENT_NO = 54
PARLIAMENT_START = date(2023, 11, 28)  # Commission opening of the 54th Parliament
ARTICLE = "54th New Zealand Parliament"

SECTION_RANK = {
    "ministers in cabinet": "cabinet",
    "ministers outside cabinet": "outside_cabinet",
    "parliamentary under-secretaries": "under_secretary",
}
ROLE_RE = re.compile(r"^(Associate Minister|Minister|Parliamentary Under-Secretary|Deputy Prime Minister|Prime Minister)\b(.*)$")


def parse_members(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for table in soup.select("table.wikitable"):
        head = table.select_one("tr")
        party_hdr = head.get_text(" ", strip=True) if head else ""
        party = canon_party(party_hdr)
        if not party:
            continue
        section = ""
        for tr in table.select("tr")[1:]:
            cells = tr.find_all(["td", "th"])
            if len(cells) == 1:
                section = cells[0].get_text(" ", strip=True).lower()
                continue
            if len(cells) < 6 or cells[0].name == "th":
                continue
            name_cell, elec_cell, term_cell, port_cell = cells[3], cells[4], cells[5], cells[-1]
            link = name_cell.select_one("a[href^='/wiki/']")
            status = "current"
            for word in ("resigned", "died", "expelled"):
                if word in section:
                    status = word
            portfolios = [li.get_text(" ", strip=True) for li in port_cell.select("li")] or \
                         [t for t in port_cell.get_text("\n", strip=True).split("\n") if t]
            out.append({
                "name": name_cell.get_text(" ", strip=True),
                "wiki": link["href"].removeprefix("/wiki/") if link else None,
                "party": party,
                "electorate": elec_cell.get_text(" ", strip=True) or None,
                "term": term_cell.get_text(" ", strip=True),
                "section": section,
                "status": status,
                "rank_group": SECTION_RANK.get(section),
                "portfolios": portfolios,
            })
    return out


def load_roster(dry_run: bool = False) -> None:
    art = fetch_article(ARTICLE)
    members = parse_members(art["html"])
    current = [m for m in members if m["status"] == "current"]
    print(f"parsed {len(members)} members ({len(current)} current) from rev {art['revid']}")
    if dry_run:
        for m in members:
            print(f"  {m['status']:8} {m['party']:24} {m['name']:28} {m['electorate'] or '(list)':24} {m['rank_group'] or ''} {len(m['portfolios'])} roles")
        return

    with transaction() as conn:
        doc = [d for d in ingest_inbox(conn) if d.get("revid") == art["revid"]]
        doc_id = doc[0]["id"] if doc else None
        res = Resolver(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT id, name FROM parties")
            party_ids = {r["name"]: r["id"] for r in cur.fetchall()}
            cur.execute("SELECT id, name FROM electorates")
            elec_ids = {fold(r["name"]): r["id"] for r in cur.fetchall()}
            # Replace everything previously loaded from this source
            cur.execute("""DELETE pm FROM parliament_memberships pm JOIN source_documents s ON s.id = pm.source_document_id
                           WHERE s.source_id='wikipedia_roster' AND pm.parliament_no=%s""", (PARLIAMENT_NO,))
            cur.execute("""DELETE mr FROM ministerial_roles mr JOIN source_documents s ON s.id = mr.source_document_id
                           WHERE s.source_id='wikipedia_roster'""")
        n_roles = 0
        for m in current:
            pid = res.person(m["name"], context=f"{ARTICLE} rev {art['revid']}: {m['party']}", priority=3)
            elec_id = None
            if m["electorate"]:
                elec_id = elec_ids.get(fold(m["electorate"]))
                if elec_id is None:
                    with conn.cursor() as cur:
                        cur.execute("INSERT INTO electorates (name) VALUES (%s)", (m["electorate"],))
                        elec_id = elec_ids[fold(m["electorate"])] = cur.lastrowid
            with conn.cursor() as cur:
                cur.execute("UPDATE people SET wikipedia_title=COALESCE(wikipedia_title,%s) WHERE id=%s", (m["wiki"], pid))
                cur.execute(
                    """INSERT INTO parliament_memberships
                       (person_id, parliament_no, party_id, electorate_id, is_list, start_date, source_document_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (pid, PARLIAMENT_NO, party_ids.get(m["party"]), elec_id, 0 if m["electorate"] else 1,
                     PARLIAMENT_START, doc_id),
                )
                for p in m["portfolios"]:
                    mm = ROLE_RE.match(p)
                    if not mm or not m["rank_group"]:
                        continue
                    title = mm.group(1)
                    portfolio = re.sub(r"^(of|for|the)\s+", "", mm.group(2).strip()) or title
                    cur.execute(
                        """INSERT IGNORE INTO ministerial_roles
                           (person_id, portfolio, role_title, rank_group, start_date, source_document_id)
                           VALUES (%s,%s,%s,%s,NULL,%s)""",
                        (pid, portfolio[:255], title, m["rank_group"], doc_id),
                    )
                    n_roles += 1
        print(f"loaded {len(current)} memberships and {n_roles} ministerial roles (source_document #{doc_id})")
