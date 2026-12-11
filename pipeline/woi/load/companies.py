"""Load cached Companies Register pages into organizations / company_roles.

Source: app.companiesoffice.govt.nz pages fetched by `woi companies collect`
(see collect/companies.py); this module never touches the network. Three
passes, all idempotent:

1. Company lookup. Every organisation named in the pecuniary register
   (directorships, other companies, company-like trusts, organisations seeking
   funding), the ministerial diaries or the donor lists is matched against the
   register search. Only an exact normalised-name match is used; anything
   else becomes a review_task listing the candidates.
2. Officers and owners. For each matched company: current and former
   directors and current share allocations go into company_roles. People are
   linked only to existing rows (Resolver.person create=False); corporate
   shareholders are resolved to, or created as, organisations.
3. MP name search. Every current MP's name is searched among directors and
   shareholders. Each company where the exact name appears becomes
   company_roles rows (person_id set, review_status 'unreviewed') plus a
   priority-1 review task saying whether the MP's latest pecuniary return
   names that company. These are NAME MATCHES ONLY: common names collide, and
   only a human comparing the director's locality with what is known of the
   MP can confirm one. Nothing here asserts that an MP failed to declare.

Residential addresses are never written to the database; review payloads
carry the locality (suburb/town) only.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pymysql
from rapidfuzz import fuzz

from .. import config
from ..collect.companies import (
    SOURCE_ID, Register, company_key, company_search_url, company_targets, directors_url, is_name_hit,
    mp_targets, parse_company_search, parse_directors, parse_person_search, parse_shareholdings,
    person_search_url, pick_company, shareholdings_url,
)
from ..db import transaction
from ..names import norm_org
from ..resolve import Resolver
from ..store import ingest_inbox

CONF_EXACT_NAME = 0.5    # same surname + first given name: a lead, not a fact
CONF_VARIANT_NAME = 0.3  # 'Chris' vs 'Christopher'
COMPANY_CATEGORIES = ("company_directorships", "other_companies", "trusts", "orgs_seeking_govt_funding")


def nice_name(name: str) -> str:
    """'FONTERRA FARMER CUSTODIAN LIMITED' -> 'Fonterra Farmer Custodian Limited'."""
    if not name.isupper():
        return name
    words = []
    for w in (w[:1].upper() + w[1:].lower() for w in name.split(" ")):
        words.append(w.upper() if w.upper() in {"NZ", "UK", "USA", "LLC", "PTY", "II", "III", "ANZ", "ASB", "BNZ"} else w)
    return " ".join(words)


class Loader:
    def __init__(self, conn):
        self.conn = conn
        self.reg = Register(offline=True)
        self.now = datetime.now().replace(microsecond=0)
        self.used_docs: set[int] = set()
        self.stats: dict[str, int] = {}
        self._refresh()

    def _refresh(self):
        """(Re)read the lookups; also used after a rolled-back unit."""
        conn = self.conn
        self.res = Resolver(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT id, url FROM source_documents WHERE source_id=%s", (SOURCE_ID,))
            self.doc_ids = {r["url"]: r["id"] for r in cur.fetchall()}
            cur.execute("SELECT id, name, company_number FROM organizations")
            rows = cur.fetchall()
        self.by_number = {r["company_number"]: r["id"] for r in rows if r["company_number"]}
        self.number_of = {r["id"]: r["company_number"] for r in rows}
        self.by_key: dict[str, int] = {}
        for r in rows:
            self.by_key.setdefault(company_key(r["name"]), r["id"])

    def atomic(self, fn):
        """Run one unit (an organisation, a company, an MP) and commit it.

        Other loaders write organizations/source_documents at the same time;
        MariaDB then reports 1020/1213 for this unit, which is rolled back and
        redone once against freshly read lookups (every write is an upsert).
        """
        for attempt in (1, 2):
            try:
                out = fn()
                self.conn.commit()
                return out
            except pymysql.err.OperationalError as e:
                if attempt == 2 or e.args[0] not in (1020, 1205, 1213):
                    raise
                self.conn.rollback()
                self.bump("units_retried")
                self._refresh()

    def bump(self, k: str, n: int = 1):
        self.stats[k] = self.stats.get(k, 0) + n

    def page(self, url: str, title: str = ""):
        html = self.reg.get(url, title)
        doc = self.doc_ids.get(url)
        if doc:
            self.used_docs.add(doc)
        return html, doc

    # ── organisations ────────────────────────────────────────────────────
    def org_for_company(self, name: str, number: str, *, status: str | None = None) -> int:
        """Existing org by company number or exact name; otherwise a new row."""
        oid = self.by_number.get(number)
        rkey = company_key(name, register=True)
        if oid is None and len(rkey.split()) > 1:  # bare words ('LINZ') are not identities
            oid = self.by_key.get(rkey)
            if oid is not None and self.number_of.get(oid) not in (None, number):
                oid = None  # same name, different registered entity
        with self.conn.cursor() as cur:
            if oid is None:
                cur.execute("SELECT id, company_number FROM organizations WHERE name=%s", (nice_name(name)[:255],))
                row = cur.fetchone()
                if row and row["company_number"] in (None, number):
                    oid = row["id"]
                elif row:
                    cur.execute("INSERT INTO organizations (name, normalized_name, company_number, status) "
                                "VALUES (%s,%s,%s,%s)", (f"{nice_name(name)} ({number})"[:255], norm_org(name), number, status))
                    oid = cur.lastrowid
                    self.bump("orgs_created")
                else:
                    cur.execute("INSERT INTO organizations (name, normalized_name, company_number, status) "
                                "VALUES (%s,%s,%s,%s)", (nice_name(name)[:255], norm_org(name), number, status))
                    oid = cur.lastrowid
                    self.bump("orgs_created")
            cur.execute("UPDATE organizations SET company_number=COALESCE(company_number,%s), "
                        "status=COALESCE(%s,status) WHERE id=%s", (number, status, oid))
        self.by_number.setdefault(number, oid)
        self.number_of[oid] = self.number_of.get(oid) or number
        self.by_key.setdefault(company_key(name, register=True), oid)
        return oid

    # ── company_roles upsert ─────────────────────────────────────────────
    def upsert_role(self, org_id, role, raw_name, *, person_id=None, holder_org_id=None, role_title=None,
                    shares=None, pct=None, appointed=None, ceased=None, confidence=None, doc_id=None) -> int:
        """One row per (company, role, holder[, allocation]) across both page types."""
        with self.conn.cursor() as cur:
            if role == "shareholder" and role_title and role_title.startswith("Allocation"):
                cur.execute("""SELECT cr.id FROM company_roles cr JOIN source_documents s ON s.id=cr.source_document_id
                                WHERE s.source_id=%s AND cr.organization_id=%s AND cr.role=%s
                                  AND cr.holder_raw_name=%s AND cr.role_title=%s""",
                            (SOURCE_ID, org_id, role, raw_name[:512], role_title))
            else:
                cur.execute("""SELECT cr.id FROM company_roles cr JOIN source_documents s ON s.id=cr.source_document_id
                                WHERE s.source_id=%s AND cr.organization_id=%s AND cr.role=%s AND cr.holder_raw_name=%s
                                  AND (cr.role_title IS NULL OR cr.role_title NOT LIKE 'Allocation%%')
                                  AND (cr.role='director' OR cr.role_title <=> %s)
                                  AND (cr.appointed_date <=> %s OR cr.appointed_date IS NULL OR %s IS NULL)
                                  AND (cr.ceased_date <=> %s OR cr.ceased_date IS NULL OR %s IS NULL)""",
                            (SOURCE_ID, org_id, role, raw_name[:512], role_title, appointed, appointed, ceased, ceased))
            row = cur.fetchone()
            if row:
                cur.execute("""UPDATE company_roles SET person_id=COALESCE(person_id,%s),
                                 holder_org_id=COALESCE(holder_org_id,%s), role_title=COALESCE(%s,role_title),
                                 shares=COALESCE(%s,shares), share_pct=COALESCE(%s,share_pct),
                                 appointed_date=COALESCE(appointed_date,%s), ceased_date=COALESCE(%s,ceased_date),
                                 match_confidence=COALESCE(match_confidence,%s), retrieved_at=%s,
                                 source_document_id=COALESCE(%s,source_document_id)
                               WHERE id=%s""",
                            (person_id, holder_org_id, role_title, shares, pct, appointed, ceased, confidence,
                             self.now, doc_id, row["id"]))
                self.bump("roles_updated")
                return row["id"]
            cur.execute("""INSERT INTO company_roles
                           (organization_id, person_id, holder_org_id, holder_raw_name, role, role_title, shares,
                            share_pct, appointed_date, ceased_date, match_confidence, review_status,
                            source_document_id, retrieved_at)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'unreviewed',%s,%s)""",
                        (org_id, person_id, holder_org_id, raw_name[:512], role, role_title, shares, pct,
                         appointed, ceased, confidence, doc_id, self.now))
            self.bump(f"roles_inserted_{role}")
            return cur.lastrowid

    # ── pass 1: which register entity is each organisation? ──────────────
    def match_companies(self, limit=None) -> list[tuple[int, dict]]:
        matched, report = [], {"exact": [], "ambiguous": []}
        targets = company_targets(self.conn)
        self.stats["company_targets"] = len(targets)
        for t in targets[:limit] if limit else targets:
            kind, match, others = self.atomic(lambda t=t: self._match_one(t))
            if kind == "exact":
                matched.append((t["id"], match))
                report["exact"].append((t, match))
            elif kind == "ambiguous":
                report["ambiguous"].append((t, others))
        self.report = report
        return matched

    def _match_one(self, t):
        url = company_search_url(t["query"])
        html, doc = self.page(url)
        if html is None:
            self.bump("company_not_collected")
            return "not_collected", None, []
        kind, match, others = pick_company(t["name"], parse_company_search(html))
        self.bump(f"company_{kind}")
        if kind == "exact":
            self._set_identity(t, match, others, url)
        elif kind == "ambiguous":
            self.res.review(
                "entity_match", "organizations", t["id"],
                f"Companies Register: which entity is '{t['name']}'?",
                {"name": t["name"], "searched_for": t["query"], "referenced_by": t["sources"],
                 "search_url": url, "source_document_id": doc,
                 "candidates": [{k: c.get(k) for k in ("name", "company_number", "nzbn", "status",
                                                        "entity_type_label", "score")} for c in others]},
                {"action": "choose_company", "organization_id": t["id"],
                 "options": [c["company_number"] for c in others]}, 4)
        return kind, match, others

    def _set_identity(self, t, match, others, url):
        n = match["company_number"]
        if t["company_number"] and t["company_number"] != n:
            self.res.review("entity_match", "organizations", t["id"],
                            f"Companies Register: '{t['name']}' already has company number {t['company_number']}",
                            {"name": t["name"], "existing": t["company_number"], "register_match": match, "search_url": url},
                            {"action": "check_company_number", "organization_id": t["id"]}, 3)
            return
        with self.conn.cursor() as cur:
            cur.execute("""UPDATE organizations SET company_number=%s, nzbn=COALESCE(nzbn,%s),
                             entity_type=CASE WHEN entity_type IS NULL OR entity_type='company' THEN %s ELSE entity_type END,
                             status=%s WHERE id=%s""",
                        (n, match["nzbn"], match["entity_type"], match["status"], t["id"]))
        self.by_number.setdefault(n, t["id"])
        self.number_of[t["id"]] = n
        self.bump("orgs_identified")
        if others:
            self.res.review("entity_match", "organizations", t["id"],
                            f"Companies Register: '{t['name']}' matched the registered {n}; same-name removed entities exist",
                            {"name": t["name"], "chosen": match, "others": others, "search_url": url},
                            {"action": "confirm", "company_number": n}, 7)

    # ── pass 2: directors and shareholders of matched companies ──────────
    def load_officers(self, matched):
        for org_id, m in matched:
            self.atomic(lambda org_id=org_id, m=m: self._officers_one(org_id, m))

    def _officers_one(self, org_id, m):
        n, cname = m["company_number"], m["name"]
        html, doc = self.page(directors_url(n))
        if html is None:
            self.bump("directors_not_collected")
        else:
            for d in parse_directors(html):
                pid = self.res.person(d["name"].title(), create=False,
                                      context=f"Companies Register: director of {cname} ({n})")
                self.upsert_role(org_id, "director", d["name"], person_id=pid,
                                 role_title="Former director" if d["former"] else "Director",
                                 appointed=d["appointed"], ceased=d["ceased"],
                                 confidence=CONF_EXACT_NAME if pid else None, doc_id=doc)
        html, doc = self.page(shareholdings_url(n))
        if html is None:
            self.bump("shareholdings_not_collected")
            return
        sh = parse_shareholdings(html)
        total = len(sh["allocations"])
        for a in sh["allocations"]:
            joint = len(a["holders"]) > 1
            title = f"Allocation {a['no']} of {total}" + (" (joint)" if joint else "") + \
                    (" — largest parcels only" if sh["extensive"] else "")
            for h in a["holders"]:
                holder_org = pid = None
                if h["company_number"]:
                    holder_org = self.org_for_company(h["name"], h["company_number"])
                elif not _looks_corporate(h["name"]):
                    pid = self.res.person(h["name"].title(), create=False,
                                          context=f"Companies Register: shareholder of {cname} ({n})")
                self.upsert_role(org_id, "shareholder", h["name"], person_id=pid, holder_org_id=holder_org,
                                 role_title=title[:255], shares=a["shares"], pct=a["pct"],
                                 confidence=CONF_EXACT_NAME if pid else None, doc_id=doc)

    # ── pass 3: current MPs searched by name ─────────────────────────────
    def mp_hits(self, limit=None) -> list[dict]:
        mps = mp_targets(self.conn)
        self.stats["mps"] = len(mps)
        info = self._mp_info()
        hits = []
        for mp in mps[:limit] if limit else mps:
            hits += self.atomic(lambda mp=mp: self._mp_one(mp, info))
        return hits

    def _mp_one(self, mp, info) -> list[dict]:
        hits, seen, found = [], set(), []
        for q in mp["queries"]:
            url = person_search_url(q)
            html, doc = self.page(url)
            if html is None:
                self.bump("mp_search_not_collected")
                continue
            for e in parse_person_search(html):
                kind = is_name_hit(mp, e)
                key = (e["company_number"], e["register_name"].lower())
                if not kind or key in seen:
                    continue
                seen.add(key)
                found.append((e, kind, url, doc))
        mi = info.get(mp["id"], {})
        # Register full names (with middle names) that sit on a company the MP did declare:
        # a hint for the reviewer, not proof, that other hits under that full name are the MP.
        corroborated = {e["register_name"].lower() for e, *_ in found
                        if _declared_years(mi.get("decl", []), e["company_number"], e["company_name"])}
        for e, kind, url, doc in found:
            hits.append(self._record_hit(mp, mi, e, kind, url, doc,
                                         corroborated=e["register_name"].lower() in corroborated))
        return hits

    def _mp_info(self) -> dict:
        with self.conn.cursor() as cur:
            cur.execute("""SELECT pm.person_id, pa.name party, el.name electorate
                             FROM parliament_memberships pm LEFT JOIN parties pa ON pa.id=pm.party_id
                             LEFT JOIN electorates el ON el.id=pm.electorate_id
                            WHERE pm.parliament_no=54 AND pm.end_date IS NULL""")
            info = {r["person_id"]: r for r in cur.fetchall()}
            cur.execute(f"""SELECT i.person_id, i.register_year, i.category_code, i.raw_text, i.counterparty_name,
                                   i.organization_id, o.company_number
                              FROM interest_declarations i LEFT JOIN organizations o ON o.id=i.organization_id
                             WHERE i.category_code IN ({','.join(['%s'] * len(COMPANY_CATEGORIES))})""",
                        COMPANY_CATEGORIES)
            for r in cur.fetchall():
                info.setdefault(r["person_id"], {}).setdefault("decl", []).append(r)
            cur.execute("SELECT person_id, MAX(register_year) y FROM interest_declarations GROUP BY person_id")
            for r in cur.fetchall():
                info.setdefault(r["person_id"], {})["latest_year"] = r["y"]
        return info

    def _record_hit(self, mp, info, e, kind, url, doc, corroborated=False) -> dict:
        n, cname = e["company_number"], e["company_name"]
        org_id = self.org_for_company(cname, n, status="removed" if e["company_removed"] else None)
        conf = CONF_EXACT_NAME if kind == "exact" else CONF_VARIANT_NAME
        role_ids = [self.upsert_role(org_id, r["role"], e["register_name"], person_id=mp["id"], role_title=r["label"],
                                     appointed=r["appointed"], ceased=r["ceased"], pct=r["share_pct"],
                                     confidence=conf, doc_id=doc) for r in e["roles"]]
        latest = info.get("latest_year")
        decl = info.get("decl", [])

        in_latest = [d for d in decl if d["register_year"] == latest and _names_company(d, n, cname, org_id)]
        any_year = _declared_years(decl, n, cname, org_id)
        # Returns paraphrase names ('... Equestrian Limited' for '... Equestrian Services Limited'):
        # near-identical lines in the latest return are shown, never counted as a declaration.
        rk = company_key(cname, register=True)
        similar = [d for d in decl if d["register_year"] == latest and d not in in_latest and d["counterparty_name"]
                   and fuzz.token_sort_ratio(company_key(d["counterparty_name"]), rk) >= 85]
        current = not e["company_removed"] and any(not r["former"] for r in e["roles"])
        mp_name = f"{mp['first_name']} {mp['last_name']}"
        roles_txt = " & ".join(r["label"] for r in e["roles"]) or "role"
        payload = {
            "warning": "UNVERIFIED NAME MATCH. Same surname and first given name only; confirm identity "
                       "(director locality vs the MP's electorate/known home region) before using.",
            "mp": {"person_id": mp["id"], "name": mp_name, "party": info.get("party"),
                   "electorate": info.get("electorate") or "(list MP)"},
            "register_name": e["register_name"], "match_type": kind,
            "company": {"name": cname, "company_number": n, "organization_id": org_id,
                        "removed": e["company_removed"]},
            "roles": [{"role": r["role"], "label": r["label"], "detail": r["detail"],
                       "appointed": str(r["appointed"]) if r["appointed"] else None,
                       "ceased": str(r["ceased"]) if r["ceased"] else None,
                       "locality": r["locality"]} for r in e["roles"]],
            "role_current": current,
            "latest_register_year": latest,
            "declared_in_register": bool(in_latest),
            "declared_entries": [d["raw_text"] for d in in_latest],
            "similar_entries_in_latest_return": [d["raw_text"] for d in similar],
            "declared_in_years": any_year,
            "same_register_name_on_a_declared_company": corroborated,
            "search_url": url, "source_document_id": doc, "company_role_ids": role_ids,
        }
        self._review_refresh(role_ids[0] if role_ids else None,
                             f"UNVERIFIED name match: {mp_name} ↔ {e['register_name']} — {roles_txt}, {cname} ({n})",
                             payload, {"action": "confirm_or_reject_identity", "person_id": mp["id"],
                                       "company_role_ids": role_ids})
        self.bump("mp_hit_rows", len(role_ids))
        return payload

    def _review_refresh(self, subject_id, title, payload, suggestion):
        """Priority-1 task; a still-open one gets the fresh payload (reviewed ones are left alone)."""
        with self.conn.cursor() as cur:
            cur.execute("SELECT id, status FROM review_tasks WHERE task_type='entity_match' "
                        "AND subject_table='company_roles' AND title=%s", (title[:512],))
            row = cur.fetchone()
            if row:
                if row["status"] == "open":
                    cur.execute("UPDATE review_tasks SET payload=%s, suggestion=%s, subject_id=%s WHERE id=%s",
                                (json.dumps(payload, ensure_ascii=False, default=str),
                                 json.dumps(suggestion, ensure_ascii=False), subject_id, row["id"]))
                return
        self.res.review("entity_match", "company_roles", subject_id, title, payload, suggestion, 1)

    def mark_parsed(self):
        if self.used_docs:
            with self.conn.cursor() as cur:
                cur.execute(f"UPDATE source_documents SET parse_status='parsed' WHERE id IN "
                            f"({','.join(str(i) for i in self.used_docs)})")


def _names_company(d: dict, number: str, name: str, org_id: int | None = None) -> bool:
    """Does a pecuniary-register line refer to this register company?"""
    return bool((org_id and d["organization_id"] == org_id) or d["company_number"] == number
                or (d["counterparty_name"] and company_key(d["counterparty_name"]) == company_key(name, register=True)))


def _declared_years(decl: list[dict], number: str, name: str, org_id: int | None = None) -> list[int]:
    return sorted({d["register_year"] for d in decl if _names_company(d, number, name, org_id)})


def _looks_corporate(name: str) -> bool:
    import re
    return bool(re.search(r"\b(limited|ltd|trustee|trustees|nominees|custodian|inc|incorporated|pty|llc|plc|"
                          r"corporation|company|trust|bank|fund)\b", name, re.I))


def run(limit: int | None = None) -> dict:
    with transaction() as conn:
        ingest_inbox(conn, SOURCE_ID)
    with transaction() as conn:
        ld = Loader(conn)
        matched = ld.match_companies(limit)
        ld.load_officers(matched)
        hits = ld.mp_hits(limit)
        stats = dict(ld.stats, matched_companies=len(matched), mp_hits=len(hits))
        report = ld.report
    # Separate short transaction: other loaders write source_documents concurrently.
    with transaction() as conn:
        ld.conn = conn
        ld.mark_parsed()
    path = write_summary(stats, report, hits)
    print(json.dumps(stats, indent=1))
    print(f"summary: {path}")
    return stats


def write_summary(stats: dict, report: dict, hits: list[dict]) -> Path:
    out = config.EXPORT_DIR / "companies_summary.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    L = [
        "# Companies Register — summary",
        "",
        f"Generated {datetime.now():%Y-%m-%d %H:%M} from cached app.companiesoffice.govt.nz pages "
        "(source_id `companies_register`).",
        "",
        "## Counts",
        "",
        "| | n |", "|---|---:|",
    ]
    for k in ("company_targets", "company_exact", "company_ambiguous", "company_none", "company_not_collected",
              "orgs_identified", "orgs_created", "roles_inserted_director", "roles_inserted_shareholder",
              "roles_updated", "mps", "mp_hits", "mp_hit_rows"):
        L.append(f"| {k.replace('_', ' ')} | {stats.get(k, 0)} |")
    L += ["", "## Matched companies (exact normalised name)", "",
          "| Organisation (as referenced) | Register entity | Number | Status | Referenced by |", "|---|---|---|---|---|"]
    for t, m in sorted(report["exact"], key=lambda x: x[0]["name"].lower()):
        L.append(f"| {t['name']} | {m['name']} | {m['company_number']} | {m['status']} | {', '.join(t['sources'])} |")
    L += ["", "## Ambiguous — review tasks created", "",
          "| Organisation | Candidates |", "|---|---|"]
    for t, cands in sorted(report["ambiguous"], key=lambda x: x[0]["name"].lower()):
        L.append(f"| {t['name']} | " + "; ".join(f"{c['name']} ({c['company_number']}, {c['status']})" for c in cands[:5]) + " |")
    L += ["", "## MP name hits — ALL UNVERIFIED", "",
          "Every hit below is a **name match only** (same surname and first given name, or a long form of the "
          "MP's short first name) in the register's director/shareholder search. Common names collide: an MP "
          "with a common name collects dozens of strangers' companies. None of these has been confirmed to be "
          "the MP. 'Declared' compares the company with the MP's latest pecuniary return (as at 31 January); "
          "ceased roles, removed companies and roles taken up after that date would not be expected there. "
          "'Full name on a declared company' means the exact register name, middle names included, also "
          "appears on a company the MP declared in some year: a lead for the reviewer, not proof. A "
          "priority-1 review task exists for each hit.", "",
          "### Per MP", "",
          "| MP | Party | Electorate | Hits | Current roles | In latest return | Current, not in latest return (nor a similar name) | …of which full name on a declared company |",
          "|---|---|---|---:|---:|---:|---:|---:|"]
    per = {}
    for h in hits:
        per.setdefault(h["mp"]["name"], []).append(h)
    for name in sorted(per, key=lambda n: (-len(per[n]), n)):
        hs = per[name]
        m = hs[0]["mp"]
        cur_und = [h for h in hs if h["role_current"] and not h["declared_in_register"]
                   and not h["similar_entries_in_latest_return"]]
        L.append(f"| {name} | {m['party'] or '—'} | {m['electorate']} | {len(hs)} | "
                 f"{sum(h['role_current'] for h in hs)} | {sum(h['declared_in_register'] for h in hs)} | "
                 f"{len(cur_und)} | {sum(h['same_register_name_on_a_declared_company'] for h in cur_und)} |")

    def row(h):
        roles = "; ".join(f"{r['label']} {r['detail']}".strip() for r in h["roles"])
        locs = ", ".join(sorted({r["locality"] for r in h["roles"] if r["locality"]})) or "—"
        return (f"| {h['mp']['name']} | {h['register_name']} | {h['match_type']} | {h['company']['name']} "
                f"({h['company']['company_number']}){' [removed]' if h['company']['removed'] else ''} | {roles} | "
                f"{locs} | {'yes' if h['role_current'] else 'no'} | "
                f"{'yes' if h['declared_in_register'] else 'similar name' if h['similar_entries_in_latest_return'] else 'NO'}"
                f" ({h['latest_register_year'] or '—'}) | "
                f"{', '.join(map(str, h['declared_in_years'])) or '—'} | "
                f"{'yes' if h['same_register_name_on_a_declared_company'] else 'no'} |")

    head = ["| MP | Register name | Match | Company (number) | Roles | Locality | Role current? | "
            "In latest return | Declared in years | Full name on a declared company |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    key = lambda h: (h["mp"]["name"], h["company"]["name"])
    short = [h for h in hits if h["role_current"] and not h["declared_in_register"]
             and not h["similar_entries_in_latest_return"] and h["same_register_name_on_a_declared_company"]]
    L += ["", "### Short list for review (UNVERIFIED): current role, not in the latest return, full register "
              "name also on a company the MP declared", ""] + head + [row(h) for h in sorted(short, key=key)]
    L += ["", "### All hits (UNVERIFIED)", ""] + head + [row(h) for h in sorted(hits, key=key)]
    out.write_text("\n".join(L) + "\n")
    return out
