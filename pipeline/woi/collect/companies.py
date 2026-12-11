"""NZ Companies Register: company lookup, directors, shareholders, people search.

Source: the public web register at app.companiesoffice.govt.nz (Companies
Office, MBIE). The pages are server-rendered HTML and need no key:

  companies/search?q=<name>                company search: number, NZBN, status, type
  companies/<n>/directors                  current AND former directors, with dates
  companies/<n>/shareholdings              current share allocations (largest parcels
                                           only for listed/"extensive" companies;
                                           the web view has no historic holders)
  individual/search?q=<First Last>&roleType=ALL
                                           every director/shareholder role (current
                                           and former) held under a matching name

Politeness: one request at a time, >= DELAY seconds apart, exponential back-off
on 429/5xx. Every page is kept in the raw store (source_id companies_register)
and looked up by URL first, so nothing is fetched twice; the loader runs
entirely from that cache.

Privacy: the pages carry residential addresses. They stay in the raw store
only; parsers here reduce an address to its locality (suburb/town) and nothing
else leaves this module.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup
from rapidfuzz import fuzz

from .. import config
from ..names import fold
from ..store import save_bytes

SOURCE_ID = "companies_register"
BASE = "https://app.companiesoffice.govt.nz/companies/app/ui/pages"
# The register serves the same HTML to any client; a browser UA just avoids
# being treated as an unknown bot. We do not evade anything: a challenge page
# or 403 stops the run (see RegisterBlocked).
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/128.0 Safari/537.36")
DELAY = 2.5
BACKOFF = (30, 60, 120, 300, 600)


class RegisterBlocked(RuntimeError):
    """The register answered with something other than its normal pages."""


# ── URLs ──────────────────────────────────────────────────────────────────
def company_search_url(name: str) -> str:
    return f"{BASE}/companies/search?q={quote_plus(name)}&mode=standard&advancedPanel=false&start=0&limit=50"


def person_search_url(name: str) -> str:
    return (f"{BASE}/individual/search?q={quote_plus(name)}&mode=standard&advancedPanel=false"
            f"&roleType=ALL&start=0&limit=200")


def directors_url(company_number: str) -> str:
    return f"{BASE}/companies/{company_number}/directors"


def shareholdings_url(company_number: str) -> str:
    return f"{BASE}/companies/{company_number}/shareholdings"


# ── cached, polite fetcher ────────────────────────────────────────────────
class Register:
    """URL-keyed view of the raw store; fetches only what is not there yet."""

    def __init__(self, offline: bool = False, delay: float = DELAY):
        self.offline = offline
        self.delay = delay
        self.fetched = 0
        self._last = 0.0
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": BROWSER_UA, "Accept-Language": "en-NZ,en;q=0.9"})
        self._index: dict[str, Path] = {}
        for d in (config.RAW_DIR / SOURCE_ID, config.INBOX_DIR / SOURCE_ID):
            for side in sorted(d.glob("*.meta.json")) if d.exists() else []:
                url = json.loads(side.read_text()).get("url")
                path = side.with_name(side.name[: -len(".meta.json")])
                if url and path.exists():
                    self._index[url] = path

    def cached(self, url: str) -> bool:
        return url in self._index

    def get(self, url: str, title: str) -> str | None:
        """HTML for url from the store, else fetched (None when offline and not cached)."""
        path = self._index.get(url)
        if path is not None and path.exists():
            return path.read_text(encoding="utf-8", errors="replace")
        if self.offline:
            return None
        html = self._fetch(url)
        name = re.sub(r"^.*/pages/", "", url)
        self._index[url] = save_bytes(config.INBOX_DIR / SOURCE_ID, f"{name}.html", html.encode("utf-8"), {
            "source_id": SOURCE_ID, "url": url, "title": title[:500], "content_type": "text/html",
        })
        self.fetched += 1
        return html

    def _fetch(self, url: str) -> str:
        for wait in (0, *BACKOFF):
            if wait:
                print(f"  .. register busy; waiting {wait}s")
                time.sleep(wait)
            gap = self.delay - (time.monotonic() - self._last)
            if gap > 0:
                time.sleep(gap)
            self._last = time.monotonic()
            try:
                r = self._session.get(url, timeout=60)
            except (requests.ConnectionError, requests.Timeout) as e:
                print(f"  .. {type(e).__name__} on {url}")
                continue
            if r.status_code == 429 or r.status_code >= 500:
                continue
            if r.status_code != 200:
                raise RegisterBlocked(f"HTTP {r.status_code} for {url}")
            if "registerSearchPanel" not in r.text and "entityTabs" not in r.text:
                raise RegisterBlocked(f"unexpected page (challenge?) for {url}: {r.text[:300]!r}")
            return r.text
        raise RegisterBlocked(f"register kept refusing {url}")


# ── small text helpers ────────────────────────────────────────────────────
def _text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip() if el else ""


def parse_date(s: str | None) -> date | None:
    m = re.search(r"\d{1,2} [A-Z][a-z]{2} \d{4}", s or "")
    return datetime.strptime(m.group(0), "%d %b %Y").date() if m else None


def locality(address: str) -> str | None:
    """'12 Some Street, Remuera, Auckland, 1050, New Zealand' -> 'Remuera, Auckland'.

    Drops the country, postcode, and any part with a digit (street, RD, PO
    box, level), keeping at most the last two place names.
    """
    parts = [p.strip() for p in (address or "").split(",") if p.strip()]
    # A country only ever follows a postcode on these pages.
    country = parts.pop() if len(parts) >= 2 and re.fullmatch(r"\d{4,}", parts[-2]) else None
    places = [p for p in parts if not re.search(r"\d", p)]
    places = list(dict.fromkeys(places))[-2:]
    out = ", ".join(places) or None
    if out and country and fold(country) != "new zealand":
        out = f"{out} ({country})"
    return out


ENTITY_TYPES = {
    "nz limited company": "ltd_company",
    "nz unlimited company": "unlimited_company",
    "nz co-operative company": "coop_company",
    "overseas asic company": "overseas_asic_company",
    "overseas non-asic company": "overseas_company",
}


def entity_type_code(label: str) -> str:
    key = (label or "").strip().lower()
    return ENTITY_TYPES.get(key) or re.sub(r"[^a-z0-9]+", "_", key).strip("_")[:64] or None


# ── company-name matching ─────────────────────────────────────────────────
def clean_org_name(name: str) -> str:
    """Strip register-of-interests annotations: '(in trust)', '(not trading)', 'C/- ...'."""
    s = re.sub(r"\([^)]*\)", " ", name or "")
    s = re.sub(r"\bC/-.*$", " ", s)
    return re.sub(r"\s+", " ", s).strip(" ,.-")


def company_key(name: str, register: bool = False) -> str:
    """Strict normalisation for 'exact' company matches (legal suffix only).

    Names quoted in declarations/diaries lose their '(in trust)'-style notes;
    a register name keeps its brackets' words, which are part of the legal
    name ('BALLANCE AGRI-NUTRIENTS (KAPUNI) LIMITED').
    """
    s = re.sub(r"[()]", " ", name or "") if register else clean_org_name(name)
    s = fold(s.replace("&", " and ").replace("+", " and "))
    s = s.replace("-", " ")
    s = re.sub(r"\bltd\b", "limited", s)
    s = re.sub(r"\bnew zealand\b", "nz", s)
    s = re.sub(r"\bco operative\b", "cooperative", s)
    s = re.sub(r"^the\s+", "", s)
    s = re.sub(r"\s+limited$", "", s)
    return re.sub(r"\s+", " ", s).strip()


def pick_company(org_name: str, results: list[dict]) -> tuple[str, dict | None, list[dict]]:
    """('exact', match, others) | ('ambiguous', None, candidates) | ('none', None, [])."""
    key = company_key(org_name)                       # '(in trust)'-style notes dropped
    full = company_key(org_name, register=True)       # bracket words kept: '(NZ)', '(2017)'
    has_suffix = bool(COMPANYISH.search(org_name or ""))
    exact, weak = [], []
    for r in results:
        rk = company_key(r["name"], register=True)
        if rk == full or rk == key:
            # One bare word ('MoT', 'LINZ', 'APA (in trust)', 'Services') names a government agency
            # or a listed group as often as the shell company that owns the name: never auto-match.
            (exact if len(rk.split()) > 1 or has_suffix else weak).append(r)
    if not exact and weak:
        return "ambiguous", None, [dict(r, score=100.0, note="single-word name") for r in weak]
    if len(exact) == 1:
        return "exact", exact[0], []
    if len(exact) > 1:
        live = [r for r in exact if r["status"] == "registered"]
        if len(live) == 1:
            return "exact", live[0], [r for r in exact if r is not live[0]]
        return "ambiguous", None, exact
    scored = sorted(((fuzz.token_set_ratio(key, company_key(r["name"], register=True)), r) for r in results),
                    key=lambda t: -t[0])
    cands = [dict(r, score=s) for s, r in scored if s >= 85][:8]
    return ("ambiguous", None, cands) if cands else ("none", None, [])


# ── page parsers ──────────────────────────────────────────────────────────
def parse_company_search(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for a in soup.select("#registerSearchResultsPanel a.link[href*='viewCompanyDetails']"):
        name = _text(a.select_one(".entityName"))
        info = a.select_one(".entityInfo")
        etype = _text(info.select_one(".entityType")) if info else ""
        txt = _text(info)
        num = re.search(r"\((\d+)\)", txt)
        nzbn = re.search(r"NZBN:\s*(\d{13})", txt)
        status = txt.replace(etype, "")
        status = re.sub(r"\([^)]*\)", "", status).strip().lower().replace(" ", "_") or None
        if num:
            out.append({"name": name, "company_number": num.group(1), "nzbn": nzbn.group(1) if nzbn else None,
                        "status": status, "entity_type_label": etype, "entity_type": entity_type_code(etype)})
    return out


def _person_name(raw: str) -> str:
    """'Brent  John GOLDSACK' or 'GOLDSACK, Brent John' -> 'Brent John GOLDSACK'."""
    raw = re.sub(r"\s+", " ", raw).strip()
    if "," in raw:
        last, first = [p.strip() for p in raw.split(",", 1)]
        raw = f"{first} {last}"
    return raw


def parse_directors(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    panel = soup.select_one("#directorsPanel")
    out = []
    for td in panel.select("td.director, div.director") if panel else []:
        rows = {}
        for row in td.select("div.row"):
            lab = row.select_one("label")
            if lab and lab.get("for"):
                rows[lab["for"]] = _text(row).replace(_text(lab), "", 1).strip()
        if not rows.get("fullName"):
            continue
        out.append({
            "name": _person_name(rows["fullName"]),
            "appointed": parse_date(rows.get("appointmentDate")),
            "ceased": parse_date(rows.get("ceasedDate")),
            "former": td.find_parent("div", class_="historic") is not None,
            "locality": locality(rows.get("residentialAddress", "")),
        })
    return out


def parse_shareholdings(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    panel = soup.select_one("#shareholdersPanel")
    total = None
    extensive = bool(panel and panel.select_one(".yesLabel"))
    if panel:
        for lab in panel.select("label"):
            if "Total Number of Shares" in lab.get_text():
                sp = lab.find_next_sibling("span")
                total = int(re.sub(r"\D", "", sp.get_text())) if sp and re.search(r"\d", sp.get_text()) else None
    allocations = []
    for det in panel.select(".allocationDetail") if panel else []:
        no = _text(det.select_one(".allocationNumber"))
        shares = det.select_one("input[name=shares]")
        pct = re.search(r"([\d.]+)%", _text(det.select_one(".shareLabel")))
        values = det.select("div.labelValue")
        holders = []
        # holder name and holder address alternate; a name cell either links
        # to the holding company or is plain text (an individual).
        for i in range(0, len(values), 2):
            cell = values[i]
            link = cell.select_one("a[href*='/companies/']")
            name = _text(cell)
            num = re.search(r"/companies/(\d+)", link["href"]) if link else None
            holders.append({"name": _person_name(name) if not num and "," in name else name,
                            "company_number": num.group(1) if num else None})
        allocations.append({
            "no": int(no) if no.isdigit() else len(allocations) + 1,
            "shares": int(shares["value"]) if shares and shares.get("value", "").isdigit() else None,
            "pct": float(pct.group(1)) if pct else None,
            "holders": holders,
        })
    return {"total_shares": total, "extensive": extensive, "allocations": allocations}


def parse_person_search(html: str) -> list[dict]:
    """One entry per (register name, company) with every role held there."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for res in soup.select("#registerSearchResultsPanel div.indResult"):
        reg_name = _text(res.select_one("h5"))
        surname, _, given = reg_name.partition(",")
        for li in res.select("li"):
            a = li.select_one("a[href*='../companies/']")
            num = re.search(r"companies/(\d+)", a["href"]) if a else None
            if not num:
                continue
            company = _text(a)
            removed = "(Removed)" in company
            company = re.sub(r"\s*\(\d+\)\s*(\(Removed\))?\s*$", "", company).strip()
            roles = []
            for det in li.select("div.indResultDetails"):
                label = _text(det.select_one("a"))
                detail = _text(det.select_one("span"))
                kind = "director" if "director" in label.lower() else "shareholder"
                ceased = parse_date(detail) if re.search(r"Resigned|Ceased", detail) else None
                pct = re.search(r"([\d.]+)%", detail)
                roles.append({
                    "role": kind, "label": label, "detail": detail,
                    "former": bool(re.search(r"Ceased|Former", label)),
                    "appointed": parse_date(detail) if "Appointed" in detail else None,
                    "ceased": ceased,
                    "share_pct": float(pct.group(1)) if pct else None,
                    "locality": locality(_text(det.select_one(".roleAddress"))),
                })
            out.append({"register_name": _person_name(reg_name), "surname": surname.strip(),
                        "given": given.strip(), "company_number": num.group(1), "company_name": company,
                        "company_removed": removed, "roles": roles})
    return out


# ── what to look up ───────────────────────────────────────────────────────
DECL_CATEGORIES = ("company_directorships", "other_companies", "trusts", "orgs_seeking_govt_funding")
COMPANYISH = re.compile(r"\b(limited|ltd)\b", re.I)
# Bodies that are never on the Companies Register (parties, electorate
# committees, government, unions, societies, trusts, schools...).
NOT_A_COMPANY = re.compile(
    r"\b(party|labour|national|nznp|electorate|branch|committee|ministry|minister|ministers|department|"
    r"council|union|ambassador|embassy|high commission|government|govt|parliament|regional|association|"
    r"society|incorporated|inc|school|university|trust|charitable|foundation|club|board|authority|"
    r"commission|office|agency|police|defence|hospital|iwi|runanga|rūnanga|marae|federation)\b", re.I)


def company_targets(conn) -> list[dict]:
    """Organisations named in declarations, diaries and donor lists that may be companies."""
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT o.id, o.name, o.company_number, GROUP_CONCAT(DISTINCT x.src ORDER BY x.src) AS sources
              FROM organizations o JOIN (
                SELECT organization_id oid, CONCAT('register:', category_code) src FROM interest_declarations
                 WHERE organization_id IS NOT NULL AND category_code IN ({','.join(['%s'] * len(DECL_CATEGORIES))})
                UNION ALL SELECT organization_id, 'meeting' FROM meeting_participants WHERE organization_id IS NOT NULL
                UNION ALL SELECT organization_id, 'donor' FROM donors WHERE organization_id IS NOT NULL
              ) x ON x.oid = o.id
             GROUP BY o.id ORDER BY o.id""", DECL_CATEGORIES)
        rows = cur.fetchall()
    out = []
    for r in rows:
        srcs = set(r["sources"].split(","))
        name = clean_org_name(r["name"])
        if len(name) < 3:
            continue
        strong = srcs & {"register:company_directorships", "register:other_companies",
                         "register:orgs_seeking_govt_funding"}
        if not strong and not COMPANYISH.search(name) and NOT_A_COMPANY.search(name):
            continue
        if srcs == {"register:trusts"} and not COMPANYISH.search(name):
            continue
        out.append({**r, "query": name, "sources": sorted(srcs)})
    return out


# Common English short forms; the register holds full legal names.
GIVEN_VARIANTS = {
    "chris": ["christopher"], "matt": ["matthew"], "nick": ["nicholas"], "mike": ["michael"],
    "dan": ["daniel"], "tim": ["timothy"], "tom": ["thomas"], "sam": ["samuel"], "ben": ["benjamin"],
    "andy": ["andrew"], "rob": ["robert"], "jim": ["james"], "steve": ["stephen", "steven"],
    "greg": ["gregory"], "jo": ["joanne", "josephine"], "liz": ["elizabeth"], "kate": ["katherine", "catherine"],
    "cam": ["cameron"], "nicky": ["nicola"],
}


def mp_targets(conn, parliament_no: int = 54) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT p.id, p.first_name, p.last_name, p.also_known_as
                         FROM people p JOIN parliament_memberships pm ON pm.person_id = p.id
                        WHERE pm.parliament_no = %s AND pm.end_date IS NULL ORDER BY p.id""", (parliament_no,))
        rows = cur.fetchall()
    for r in rows:
        first = r["first_name"].split(" ")[0] if r["first_name"] else ""
        givens = [first] + GIVEN_VARIANTS.get(fold(first), [])
        r["given_names"] = [fold(g) for g in givens if g]
        last = r["last_name"].title() if r["last_name"].isupper() else r["last_name"]
        queries = []
        for g in givens:
            if g:
                q = f"{g[0].upper()}{g[1:]} {last}"
                queries.append(q)
                if fold(q) != q.lower():  # macrons/diaeresis: search the ASCII form too
                    queries.append(" ".join(w.capitalize() for w in fold(q).split()))
        r["queries"] = list(dict.fromkeys(queries))
    return rows


def is_name_hit(mp: dict, entry: dict) -> str | None:
    """'exact' when surname matches and the first registered given name is the MP's;
    'variant' when it is a long form of the MP's short name. Middle names may differ."""
    if fold(entry["surname"]) != fold(mp["last_name"]):
        return None
    given = fold(entry["given"]).split(" ")
    if not given or not given[0]:
        return None
    if given[0] == mp["given_names"][0]:
        return "exact"
    if given[0] in mp["given_names"][1:]:
        return "variant"
    return None


# ── the collector ─────────────────────────────────────────────────────────
def collect(limit: int | None = None, mps_only: bool = False, companies_only: bool = False) -> dict:
    from ..db import connect, transaction
    from ..store import ingest_inbox

    conn = connect()
    try:
        targets = company_targets(conn)
        mps = mp_targets(conn)
    finally:
        conn.close()
    reg = Register()
    stats = {"searched": 0, "exact": 0, "ambiguous": 0, "none": 0, "mp_searches": 0}
    try:
        if not mps_only:
            for i, t in enumerate(targets[:limit] if limit else targets, 1):
                html = reg.get(company_search_url(t["query"]), f"Companies Register search: {t['query']}")
                stats["searched"] += 1
                kind, match, _ = pick_company(t["name"], parse_company_search(html))
                stats[kind] += 1
                if match:
                    n = match["company_number"]
                    reg.get(directors_url(n), f"Directors: {match['name']} ({n})")
                    reg.get(shareholdings_url(n), f"Shareholdings: {match['name']} ({n})")
                if i % 25 == 0:
                    print(f"  companies {i}/{len(targets)}: {stats} ({reg.fetched} fetched)")
        if not companies_only:
            for mp in mps[:limit] if limit else mps:
                for q in mp["queries"]:
                    reg.get(person_search_url(q), f"Companies Register people search: {q}")
                    stats["mp_searches"] += 1
            print(f"  people searches done: {stats['mp_searches']}")
    finally:
        with transaction() as conn:
            stats["ingested"] = len(ingest_inbox(conn, SOURCE_ID))
        stats["fetched"] = reg.fetched
    return stats
