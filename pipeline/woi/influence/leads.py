"""Name-only leads from individual donors to the companies they may be involved in.

A donation return gives a name and nothing that identifies the person, so a match
to a director or shareholder is a question for a reviewer, never a finding. Each
lead carries what the reviewer needs to judge it: whether middle names agree, how
many different people in our company records fit the name, and whether the role
overlapped the donations.

Coverage is partial. Company records were collected for organisations named in
MPs' registers of interests, diaries and donor returns, for companies found by
searching MPs' own names, and for NZX issuers. A donor with no lead may still
direct companies we have not looked up.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import NamedTuple

from ..names import fold, split_person
from .orgs import gazetteer_names, name_key

CORPORATE = re.compile(r"\b(?:limited|ltd|trustees?|nominees?|trust|company|incorporated|inc|partnership)\b", re.I)
JOINT = re.compile(r"&|/|\band\b", re.I)
GENERIC = re.compile(r"\b(?:new zealand|nz|limited|ltd|group|holdings|corporation|co-operative|cooperative|company|international|the)\b")


class PersonName(NamedTuple):
    first: str
    last: str
    middle: tuple[str, ...]


def person_name(raw: str) -> PersonName | None:
    """Comparable parts of a name, or None when it is too thin to compare (initials, couples, companies)."""
    raw = re.sub(r"\([^)]*\)", " ", raw or "")
    if JOINT.search(raw) or CORPORATE.search(raw):
        return None
    given, last = split_person(raw)
    parts = fold(given).replace("-", " ").split()
    if not parts or not last or len(parts[0]) < 2:
        return None
    return PersonName(parts[0], fold(last), tuple(parts[1:]))


def compare_middle(a: tuple[str, ...], b: tuple[str, ...]) -> str:
    """'agree', 'conflict', or 'silent' when either side gives no middle name. An initial agrees with its full name."""
    if not a or not b:
        return "silent"
    same = all(x == y or (1 in (len(x), len(y)) and x[0] == y[0]) for x, y in zip(a, b))
    return "agree" if same else "conflict"


def count_people(middles) -> int:
    """Fewest different people these middle names could belong to."""
    distinct: list[tuple[str, ...]] = []
    for m in sorted(set(middles), key=len, reverse=True):
        if not any(compare_middle(m, d) != "conflict" for d in distinct):
            distinct.append(m)
    return len(distinct)


def role_timing(role: dict, first_year: int | None, last_year: int | None) -> str:
    start, end = role["appointed_date"], role["ceased_date"]
    if not first_year or (start is None and end is None):
        return "unknown"
    if end and end.year < first_year:
        return "before"
    if start and start.year > last_year:
        return "after"
    # A start with no end is only a current role if the record does not call it a former one.
    if start is None or (end is None and re.search(r"former|ceased", role["role_title"] or "", re.I)):
        return "unknown"
    return "during"


def base_company(name: str) -> str:
    """'Vector Limited (in trust)' -> 'vector', to look a company record up among curated aliases.

    Only the company side is shortened: 'Steel Limited' must not become 'NZ Steel'.
    """
    s = GENERIC.sub(" ", fold(re.sub(r"\([^)]*\)", " ", name)))
    return re.sub(r"[\s-]+", " ", s).strip()


def register_company(name: str) -> str:
    """Company name without the NZX security label, so one issuer is one company."""
    return name_key(re.sub(r"\((?:in trust|shares|not trading|director)\)", " ", name, flags=re.I))


TIMING_ORDER = ["during", "unknown", "before", "after"]


def build_leads(cur, stats: Counter) -> None:
    cur.execute("""SELECT c.organization_id, o.name company, c.holder_raw_name, c.role, c.role_title, c.appointed_date, c.ceased_date
                   FROM company_roles c JOIN organizations o ON o.id = c.organization_id
                   WHERE c.holder_org_id IS NULL AND c.review_status <> 'rejected' AND c.role IN ('director','officer','shareholder')
                   ORDER BY c.organization_id, c.id""")
    holders: dict[tuple[str, str], list[tuple[tuple[str, ...], dict]]] = defaultdict(list)
    for r in cur.fetchall():
        n = person_name(r["holder_raw_name"])
        if n:
            holders[n.first, n.last].append((n.middle, r))

    cur.execute("SELECT name FROM politicians")
    politicians = {(n.first, n.last) for n in (person_name(r["name"]) for r in cur.fetchall()) if n}

    # Companies already in the influence register: by exact record, else by curated name.
    cur.execute("SELECT id, name_key, organization_id, category_basis FROM influence_entities WHERE kind='organisation'")
    by_key, by_org = {}, {}
    for e in cur.fetchall():
        by_key[e["name_key"]] = e["id"]
        if e["organization_id"]:
            by_org[e["organization_id"]] = e["id"]
    by_alias = {name_key(alias): by_key[name_key(name)] for alias, name in gazetteer_names() if name_key(name) in by_key}

    cur.execute("""SELECT e.id, e.name, e.category, MIN(a.year) first_year, MAX(a.year) last_year
                   FROM influence_entities e JOIN influence_activity a ON a.entity_id = e.id
                   WHERE e.kind='individual' AND e.review_status <> 'rejected' GROUP BY e.id""")
    donors, now = cur.fetchall(), datetime.now()
    keep: list[int] = []
    for d in donors:
        n = person_name(d["name"]) if d["category"] == "individual" else None
        if n is None:
            stats["donors_not_comparable"] += 1
            continue
        fits = [(compare_middle(n.middle, m), m, r) for m, r in holders.get((n.first, n.last), [])]
        fits = [f for f in fits if f[0] != "conflict"]
        if not fits:
            continue
        people = count_people(m for _, m, _ in fits)
        is_politician = (n.first, n.last) in politicians
        companies: dict[str, list] = defaultdict(list)
        for f in fits:
            companies[register_company(f[2]["company"])].append(f)
        stats["donors_with_company_leads"] += not is_politician
        stats["donors_with_leads_sharing_a_politicians_name"] += is_politician
        for key, rows in companies.items():
            org_id = min(r["organization_id"] for _, _, r in rows)
            entity = next((by_org[r["organization_id"]] for _, _, r in rows if r["organization_id"] in by_org), None)
            entity = entity or by_key.get(key) or by_alias.get(key) or by_alias.get(base_company(rows[0][2]["company"]))
            cur.execute("""INSERT INTO donor_company_leads (entity_id, organization_id, company_entity_id, holder_names, roles, name_agreement,
                               people_with_name, timing, same_name_as_politician, built_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                           ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id), company_entity_id=VALUES(company_entity_id), holder_names=VALUES(holder_names),
                               roles=VALUES(roles), name_agreement=VALUES(name_agreement), people_with_name=VALUES(people_with_name),
                               timing=VALUES(timing), same_name_as_politician=VALUES(same_name_as_politician), built_at=VALUES(built_at)""",
                        (d["id"], org_id, entity, "; ".join(sorted({r["holder_raw_name"] for _, _, r in rows}))[:512],
                         ", ".join(sorted({r["role"] for _, _, r in rows})),
                         "middle_names_agree" if any(a == "agree" for a, _, _ in rows) else "first_and_last_only", people,
                         min((role_timing(r, d["first_year"], d["last_year"]) for _, _, r in rows), key=TIMING_ORDER.index),
                         is_politician, now))
            keep.append(cur.lastrowid)
            stats["company_leads"] += 1
    marks = ",".join(["%s"] * len(keep)) or "0"
    cur.execute(f"DELETE FROM donor_company_leads WHERE review_status='unreviewed' AND id NOT IN ({marks})", keep)
