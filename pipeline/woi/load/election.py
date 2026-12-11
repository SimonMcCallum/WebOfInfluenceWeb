"""Load the members and candidates of the 2026 election from Wikipedia.

Wikipedia is a secondary source, used for who stood and who won until the
Electoral Commission's own tables are collected. A new parliament has no
ministers until a government is sworn in, so no portfolios are written here.
"""
from __future__ import annotations

import re
from collections import Counter

from bs4 import BeautifulSoup

from ..collect.wikipedia import fetch_article
from ..db import transaction
from ..influence.parties import PartyIndex
from ..names import fold, split_person
from ..resolve import Resolver
from ..store import ingest_inbox

YEAR = 2026
PARLIAMENT_NO = 55
MEMBERS = "55th New Zealand Parliament"
BY_ELECTORATE = "Candidates in the 2026 New Zealand general election by electorate"
BY_LIST = "Party lists in the 2026 New Zealand general election"


def _text(cell) -> str:
    for sup in cell.select("sup"):
        sup.extract()
    return re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).strip()


def parse_members(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    for table in soup.select("table.wikitable"):
        if [_text(c) for c in table.select_one("tr").find_all(["th", "td"])][:1] != ["Member"]:
            continue
        out = []
        for tr in table.select("tr")[1:]:
            cells = [_text(c) for c in tr.find_all(["td", "th"])]
            if len(cells) == 4:
                out.append({"name": cells[0], "party": cells[2], "electorate": None if cells[3] == "List" else cells[3]})
        return out
    raise RuntimeError("no member table found: the article layout has changed")


def parse_electorates(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for table in soup.select("table.wikitable"):
        m = re.match(rf"{YEAR} general election ?: (.+)$", _text(table.select_one("tr")))
        if not m:
            continue
        for tr in table.select("tr"):
            name = tr.select_one("td.fn")
            if name is None:
                continue
            party = tr.select_one("td.org") or name.find_previous_sibling("td")
            cells = tr.find_all("td")
            after = [_text(c) for c in cells[cells.index(name) + 1:]]
            rank = next((int(t) for t in after if re.fullmatch(r"\d{1,3}", t)), None)
            out.append({"name": _text(name), "party": _text(party) if party else "Independent",
                        "electorate": m.group(1).strip(), "rank": rank})
    return out


def parse_lists(html: str) -> list[dict]:
    """List candidates: each table belongs to the party named in the heading above it."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for table in soup.select("table"):
        first = table.select_one("tr")
        heads = [fold(_text(c)) for c in first.find_all("th")] if first else []
        col = next((i for i, h in enumerate(heads) if h in ("name", "candidate")), None)
        heading = table.find_previous(["h2", "h3"])
        if col is None or heading is None:
            continue
        for tr in table.select("tr")[1:]:
            cells = tr.find_all(["td", "th"])
            if len(cells) <= col:
                continue
            rank, name = re.sub(r"\D", "", _text(cells[0])), _text(cells[col])
            if rank and " " in name:
                out.append({"name": name, "party": re.sub(r"\[.*?\]", "", _text(heading)).strip(), "electorate": None, "rank": int(rank)})
    return out


class PoliticianResolver:
    """Match a candidate to a known politician first, and only then to anyone else."""

    def __init__(self, conn):
        self.conn, self.all, self.pol = conn, Resolver(conn), Resolver(conn)
        self.all._load_people()
        with conn.cursor() as cur:
            cur.execute("""SELECT people_id id FROM candidate_overview UNION SELECT person_id FROM parliament_memberships
                           UNION SELECT person_id FROM ministerial_roles UNION SELECT person_id FROM candidacies""")
            ids = {r["id"] for r in cur.fetchall()}
        self.pol._people = [p for p in self.all._people if p[0] in ids]

    def __call__(self, name: str, context: str) -> int:
        pid = self.pol.person(name, create=False, context=context, priority=3)
        if pid is not None:
            return pid
        same = [p[0] for p in self.all._people if fold(name) in p[1]]
        if same:
            # (first, last) is unique in people, so the record must be shared until a person decides.
            pid = min(same)
            self.all.review("entity_match", "people", pid, f"Is candidate '{name}' the same person as the existing record?",
                            {"name": name, "context": context}, {"action": "confirm", "person_id": pid}, 3)
        else:
            first, last = split_person(name)
            with self.conn.cursor() as cur:
                cur.execute("INSERT INTO people (first_name, last_name) VALUES (%s,%s) ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)",
                            (first, last))
                pid = cur.lastrowid
            self.all._people.append((pid, {fold(f"{first} {last}")}, fold(last), fold(first)))
        self.pol._people += [p for p in self.all._people if p[0] == pid]
        return pid


def load_election(dry_run: bool = False) -> None:
    arts = {k: fetch_article(t) for k, t in (("members", MEMBERS), ("electorates", BY_ELECTORATE), ("lists", BY_LIST))}
    members = parse_members(arts["members"]["html"])
    electorate = parse_electorates(arts["electorates"]["html"])
    lists = parse_lists(arts["lists"]["html"])
    print(f"members {len(members)}, electorate candidates {len(electorate)}, list candidates {len(lists)}")
    if dry_run:
        for label, rows in (("members", members), ("electorates", electorate), ("lists", lists)):
            print(label, dict(Counter(r["party"] for r in rows)), rows[:2], sep="\n  ")
        return
    if len(members) < 120 or len(electorate) < 300:
        raise RuntimeError("far fewer rows than expected; not loading")

    with transaction() as conn:
        ingest_inbox(conn)
        doc, elec = {}, {}
        with conn.cursor() as cur:
            for k, a in arts.items():
                cur.execute("SELECT id FROM source_documents WHERE url=%s ORDER BY id DESC LIMIT 1", (a["url"],))
                doc[k] = (cur.fetchone() or {}).get("id")
            cur.execute("SELECT id, name FROM electorates")
            elec = {fold(r["name"]): r["id"] for r in cur.fetchall()}
            # Replace what an earlier run of this loader wrote.
            cur.execute("DELETE FROM candidacies WHERE election_year=%s AND source='wikipedia'", (YEAR,))
            cur.execute("DELETE FROM parliament_memberships WHERE parliament_no=%s", (PARLIAMENT_NO,))
        parties, who = PartyIndex(conn), PoliticianResolver(conn)

        def elec_id(name: str | None) -> int | None:
            if not name:
                return None
            if fold(name) not in elec:
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO electorates (name) VALUES (%s)", (name,))
                    elec[fold(name)] = cur.lastrowid
            return elec[fold(name)]

        for key, rows in (("electorates", electorate), ("lists", lists)):
            for c in rows:
                pid = who(c["name"], f"{YEAR} candidate, {c['party']}")
                with conn.cursor() as cur:
                    cur.execute("""INSERT INTO candidacies (person_id, election_year, party_id, electorate_id, list_rank, source, source_document_id)
                                   VALUES (%s,%s,%s,%s,%s,'wikipedia',%s)
                                   ON DUPLICATE KEY UPDATE list_rank=COALESCE(list_rank, VALUES(list_rank))""",
                                (pid, YEAR, parties.get(c["party"], create=True), elec_id(c["electorate"]), c["rank"], doc[key]))
        for m in members:
            pid = who(m["name"], f"{MEMBERS}: {m['party']}")
            with conn.cursor() as cur:
                cur.execute("""INSERT INTO parliament_memberships
                                   (person_id, parliament_no, party_id, electorate_id, is_list, start_date, source_document_id)
                               VALUES (%s,%s,%s,%s,%s,NULL,%s)""",
                            (pid, PARLIAMENT_NO, parties.get(m["party"], create=True), elec_id(m["electorate"]),
                             0 if m["electorate"] else 1, doc["members"]))
        with conn.cursor() as cur:
            cur.execute("UPDATE source_documents SET parse_status='parsed' WHERE id IN (%s,%s,%s)", tuple(doc.values()))
            cur.execute("""SELECT (SELECT COUNT(*) FROM candidacies WHERE election_year=%s) c,
                                  (SELECT COUNT(DISTINCT person_id) FROM parliament_memberships WHERE parliament_no=%s) m""", (YEAR, PARLIAMENT_NO))
            n = cur.fetchone()
        if n["m"] != len(members):
            raise RuntimeError(f"{len(members)} members resolved to {n['m']} people: two members share a record")
        print(f"loaded {n['c']} candidates and {n['m']} members of parliament {PARLIAMENT_NO}")
