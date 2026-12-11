"""Load collected NZX data: listed companies, directors, announcements,
holding disclosures and daily prices.

Reads only what `woi nzx collect` stored in raw/nzx (via the URL index in
work/nzx_index.json), so a load never touches the network.

  organizations       one per listed company, matched through Resolver so a
                      company already named in the pecuniary register is reused;
                      entity_type='listed_company'
  securities          exchange 'NZX', one per equity ticker (+ 'NZ50', the
                      S&P/NZX 50 index, security_type 'index')
  company_roles       NZX's director/officer list. Positions containing
                      Director/Chair → role 'director', other officers (CEO,
                      CFO, company secretary) → 'officer'. People are matched
                      with create=False: a director never becomes a new person.
                      A match to someone with a parliament_memberships row gets
                      a priority-1 review task.
  market_announcements  metadata for every announcement in the collected years
  holding_disclosures   director/senior-manager (Initial/Ongoing Disclosure
                      Notice) and substantial product holder notices, parsed
                      from the PDF forms. match_confidence is extraction
                      quality: 0.9 all key fields read from an FMC Act form,
                      0.6 partial or an ASX Form 603/604/605, 0.3 only the
                      announcement title was usable. Every field read is kept
                      verbatim in `details`.
  security_prices     NZX daily history (2 years; every snapshot ever collected
                      is merged, so history grows with each run) plus any Yahoo
                      chart responses. For NZ50, close_price is the capital
                      (price) index and adj_close the gross (total return) index.

Rows this loader wrote are replaced on reload unless a reviewer has touched them.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from .. import config
from ..collect.nzx import (
    PRICE_INDEX, SOURCE_ID, ann_date, company_page_url, detail_url, index_url, is_disclosure,
    listings_from_market, load_index, market_url, next_data, queries, raw_path, read_entry, year_url,
)
from ..db import transaction
from ..names import fold
from ..resolve import Resolver
from ..store import ingest_inbox, iter_raw

NZ = ZoneInfo("Pacific/Auckland")
PARSER_VERSION = 4
PARSE_CACHE = config.WORK_DIR / "nzx_disclosures.jsonl"
ANN_URL = "https://www.nzx.com/announcements/{}"

SECURITY_TYPE = {None: "ordinary share", "CLOSEEND": "listed investment company", "STAPLED": "stapled security",
                 "CSN": "co-operative share", "ETF": "exchange traded fund", "OPENEND": "unit trust"}
ORG_WORDS = re.compile(
    r"\b(limited|ltd|inc|incorporated|llc|l\.?p\.?|plc|pty|trust|trustees?|fund|funds|corporation|corp|group|bank|"
    r"management|capital|partners|investments?|investors|nominees|holdings|company|co|ag|sa|nv|asa|kiwisaver|"
    r"superannuation|super|authority|council|iwi|runanga|rūnanga|board|association|society|asset|advisors?|"
    r"securities|financial|insurance|foundation)\b", re.I)


# ── small parsers ─────────────────────────────────────────────────────────
def nz_datetime(v) -> datetime:
    """Announcement timestamp in NZ local time, naive (DATETIME column)."""
    if isinstance(v, (int, float)):
        d = datetime.fromtimestamp(v, timezone.utc)
    else:
        d = datetime.fromisoformat(v)
    return d.astimezone(NZ).replace(tzinfo=None)


def nz_date(epoch: float) -> date:
    return datetime.fromtimestamp(epoch, timezone.utc).astimezone(NZ).date()


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(s: str | None) -> date | None:
    if not s:
        return None
    s = s.strip()
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s-]+([A-Za-z]{3,9})\.?,?[\s-]+(\d{4})\b", s)
    if m and m.group(2)[:3].lower() in MONTHS:
        return _mk(int(m.group(3)), MONTHS[m.group(2)[:3].lower()], int(m.group(1)))
    m = re.search(r"\b([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})\b", s)
    if m and m.group(1)[:3].lower() in MONTHS:
        return _mk(int(m.group(3)), MONTHS[m.group(1)[:3].lower()], int(m.group(2)))
    m = re.search(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})\b", s)
    if m:
        y = int(m.group(3))
        return _mk(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1)))
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if m:
        return _mk(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def _mk(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def first_int(s: str | None) -> int | None:
    if not s:
        return None
    m = re.search(r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d+)(?![\d,]*\.\d*%)", s)
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def first_pct(s: str | None) -> float | None:
    """'6.043%' or a bare '5.0212' from a field labelled as a percentage."""
    m = re.search(r"(?<![\d,])(\d{1,3}(?:\.\d+)?)\s*%?", s or "")
    return float(m.group(1)) if m and float(m.group(1)) <= 100 else None


# ── disclosure forms ──────────────────────────────────────────────────────
LABEL_LINE = re.compile(r"^[A-Z(][^:]{2,120}:\s*")


def field(text: str, label: str, *, wrap: bool = False) -> str | None:
    """Value after 'label:' on the same line; with wrap, continuation lines that
    are not themselves labels; if the line is empty, the next non-label line."""
    m = re.search(label + r"\s*:?[ \t]*(.*)", text, re.I)
    if not m:
        return None
    value = m.group(1).strip()
    rest = text[m.end():].split("\n")[1:]
    if not value and rest and rest[0].strip() and not LABEL_LINE.match(rest[0]):
        value, rest = rest[0].strip(), rest[1:]
    if wrap:
        for line in rest[:3]:
            if not line.strip() or LABEL_LINE.match(line) or re.match(
                    r"(Summary|Class|Name|Position|Details|Nature|For |Date|Address|Contact)", line.strip()):
                break
            value += " " + line.strip()
    return value or None


def classify_form(text: str) -> str | None:
    head = text[:600].lower()
    if "ongoing disclosure notice" in head:
        return "odn"
    if "initial disclosure notice" in head:
        return "idn"
    if "substantial holding" in head and "financial markets conduct act" in head:
        return "sph"
    m = re.search(r"\bform\s+60([345])\b", head)
    if m:
        return "asx60" + m.group(1)
    return None


def money_nzd(block: str) -> float | None:
    """A single total NZ-dollar amount, or None when it is a per-share price,
    foreign currency, or ambiguous (the verbatim text is kept in details)."""
    if not block or re.search(r"\bper\b|AUD|USD|A\$|US\$|GBP|EUR|nil|not applicable", block, re.I):
        return None
    amounts = re.findall(r"\$?\s?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+\.\d{2}|\d{4,})", block)
    if len(set(amounts)) != 1:
        return None
    try:
        return float(amounts[0].replace(",", "").replace("$", "").strip())
    except ValueError:
        return None


def parse_director_notice(text: str, form: str) -> dict:
    d = {"form": form}
    d["name"] = field(text, r"Full name(?:\(s\))?", wrap=True)
    d["issuer"] = field(text, r"Name of listed issuer")
    d["position"] = field(text, r"Position held in listed issuer")
    if form == "idn":
        d["class"] = field(text, r"Class of quoted financial products?")
        d["nature"] = field(text, r"Nature of relevant interest")
        d["after_raw"] = field(text, r"Number held in class")
        d["date_raw"] = field(text, r"Date on which issuer listed or appointment made")
        d["transaction_kind"] = "initial"
    else:
        d["class"] = field(text, r"Class of affected quoted financial products")
        d["nature"] = field(text, r"Nature of the affected relevant interest\(s\)", wrap=True)
        d["before_raw"] = field(text, r"Number held in class before acquisition or disposal")
        d["after_raw"] = field(text, r"Number held in class after acquisition or disposal")
        d["date_raw"] = field(text, r"Date of transaction")
        d["transaction_raw"] = field(text, r"Nature of transaction", wrap=True)
        d["n_transactions"] = field(text, r"Total number of transactions to which notice relates")
        m = re.search(r"The consideration, expressed in New Zealand dollars(.{0,600}?)Number of financial products",
                      text, re.S | re.I)
        if m:
            block = re.sub(r"paid or received for the|acquisition or disposal\.|If the consideration was not in cash"
                           r"|and cannot be readily by|converted into a cash value, describe the consideration:?",
                           " ", m.group(1), flags=re.I)
            d["consideration_raw"] = re.sub(r"\s+", " ", block).strip(" ,.:") or None
        d["units_in_transaction_raw"] = field(text, r"Number of financial products to which the transaction related")
        d["closed_period"] = field(text, r"Whether relevant interests were acquired or disposed of during a closed period")
    d["units_before"] = first_int(d.get("before_raw"))
    d["units_after"] = first_int(d.get("after_raw"))
    d["date"] = (parse_date(d.get("date_raw")) or None)
    d["consideration_nzd"] = money_nzd(d.get("consideration_raw") or "")
    if form != "idn":
        d["transaction_kind"] = trade_direction(d.get("transaction_raw"), d["units_before"], d["units_after"])
    key = ["name", "date", "units_after", "nature"]
    d["confidence"] = 0.9 if all(d.get(k) for k in key) else 0.6 if d.get("name") else 0.3
    return d


def trade_direction(raw: str | None, before: int | None, after: int | None) -> str | None:
    if before is not None and after is not None and before != after:
        return "acquisition" if after > before else "disposal"
    low = (raw or "").lower()
    if re.search(r"sale|sell|sold|dispos|transfer(red)? out|forfeit|lapse", low):
        return "disposal"
    if re.search(r"purchas|buy|bought|acqui|issue|allot|grant|vest|subscri|dividend reinvest|exercise", low):
        return "acquisition"
    return None


def parse_sph(text: str) -> dict:
    head = text[:400].lower()
    kind = ("becoming" if "beginning" in head else "ceasing" if "ceasing" in head
            else "movement" if "movement" in head else "change_in_nature" if "change in nature" in head else "sph")
    d = {"form": "sph", "transaction_kind": kind}
    d["name"] = field(text, r"Full name(?:\(s\))?", wrap=True)
    d["class"] = field(text, r"Class of quoted voting products")
    d["date_raw"] = (field(text, r"Date on which substantial holding (?:began|ceased)")
                     or field(text, r"Date of relevant event"))
    d["event"] = field(text, r"Relevant event being disclosed", wrap=True)

    def block(after: str) -> tuple[int | None, float | None, int | None]:
        m = re.search(after + r"(.{0,500})", text, re.S | re.I)
        if not m:
            return None, None, None
        b = m.group(1)
        return (first_int(field(b, r"\(a\)\s*total number held in class")),
                first_pct(field(b, r"\(c\)\s*total percentage held in class")),
                first_int(field(b, r"\(b\)\s*total in class")))

    d["units_after"], d["pct_after"], d["total_in_class"] = block(
        r"For (?:this disclosure|current holding after ceasing to have substantial holding)")
    d["units_before"], d["pct_before"], _ = block(r"For last disclosure")
    d["date"] = parse_date(d.get("date_raw"))
    key = ["name", "date", "pct_after"]
    d["confidence"] = 0.9 if all(d.get(k) is not None for k in key) else 0.6 if d.get("name") else 0.3
    return d


def parse_asx(text: str, form: str) -> dict:
    kind = {"asx603": "becoming", "asx604": "movement", "asx605": "ceasing"}[form]
    d = {"form": form, "transaction_kind": kind}
    m = re.search(r"Details of substantial holder.*?\n\s*Name\s+(.+)", text, re.I)
    d["name"] = m.group(1).strip() if m else None
    m = re.search(r"(?:became a substantial holder on|change in the interests of the substantial holder on|"
                  r"ceased to be a substantial holder on)\s*(.+)", text, re.I)
    d["date_raw"] = m.group(1).strip() if m else None
    d["date"] = parse_date(d["date_raw"])
    # Present voting power: last "<votes> <pct>%" pair on the first row of the votes table.
    m = re.search(r"(?:Voting power|Previous notice Present notice).{0,400}?\n([^\n]*\d%[^\n]*)", text, re.S | re.I)
    if m:
        row = m.group(1)
        pairs = re.findall(r"(\d{1,3}(?:,\d{3})+|\d+)\s+(\d{1,3}(?:\.\d+)?)%", row)
        if pairs:
            d["units_after"] = int(pairs[-1][0].replace(",", ""))
            d["pct_after"] = float(pairs[-1][1])
            if len(pairs) > 1:
                d["units_before"] = int(pairs[0][0].replace(",", ""))
                d["pct_before"] = float(pairs[0][1])
        d["votes_row"] = row.strip()
    d["confidence"] = 0.6 if d.get("name") else 0.3
    return d


def extract_pdf(path) -> dict:
    import pdfplumber

    try:
        with pdfplumber.open(path) as pdf:
            pages = len(pdf.pages)
            text = "\n".join((p.extract_text() or "") for p in pdf.pages[:4])
    except Exception as e:  # damaged or encrypted PDF
        return {"form": None, "error": str(e)[:200]}
    form = classify_form(text)
    if form in ("odn", "idn"):
        d = parse_director_notice(text, form)
    elif form == "sph":
        d = parse_sph(text)
    elif form and form.startswith("asx"):
        d = parse_asx(text, form)
    else:
        d = {"form": None, "head": text[:300]}
    d["pages"] = pages
    return d


def parse_cached(sha: str, path) -> dict:
    cache = _parse_cache()
    hit = cache.get(sha)
    if hit and hit.get("_v") == PARSER_VERSION:
        return hit
    d = extract_pdf(path)
    d = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in d.items()}
    d["_v"] = PARSER_VERSION
    cache[sha] = d
    with PARSE_CACHE.open("a") as f:
        f.write(json.dumps({"sha256": sha, **d}, ensure_ascii=False) + "\n")
    return d


_cache: dict | None = None


def _parse_cache() -> dict:
    global _cache
    if _cache is None:
        _cache = {}
        if PARSE_CACHE.exists():
            for line in PARSE_CACHE.read_text().splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                _cache[r.pop("sha256")] = r
    return _cache


def holder_from_title(title: str) -> str | None:
    t = re.sub(r"^(amended\s+)?(SPH|SSH|substantial (product |security )?holder)( notice)?\s*[-–—:]\s*", "", title, flags=re.I)
    t = re.sub(r"^(ongoing|initial) disclosure( notice)?\s*[-–—:]\s*", "", t, flags=re.I)
    t = re.sub(r"\s+and (its )?related bodies corporate.*$", "", t, flags=re.I)
    return t.strip() if t.strip() and t.strip() != title.strip() else None


def primary_holder(raw: str) -> str:
    """First entity in a 'Full name(s)' list: 'Mitsubishi UFJ Financial Group, Inc., First Sentier ...'."""
    s = re.split(r",\s+(?!(?:Inc|Ltd|Limited|LLC|L\.?P|plc|Co|Corp|N\.?A|AG|SA)\b\.?)|;|\s+and\s+(?:each|its|the|related|other)\b"
                 r"|\s+\(", raw, maxsplit=1)[0]
    return s.strip(" ,.") or raw


# ── loader ────────────────────────────────────────────────────────────────
class Loader:
    def __init__(self, conn, index: dict):
        self.conn = conn
        self.cur = conn.cursor()
        self.index = index
        self.res = Resolver(conn)
        self.totals = Counter()
        self.findings: list[dict] = []
        self._doc_ids: dict[str, int | None] = {}
        self.cur.execute("SELECT DISTINCT person_id FROM parliament_memberships")
        self.mps = {r["person_id"] for r in self.cur.fetchall()}
        self.cur.execute("SELECT DISTINCT person_id FROM ministerial_roles")
        self.ministers = {r["person_id"] for r in self.cur.fetchall()}

    def doc_id(self, url: str) -> int | None:
        e = self.index.get(url)
        if not e:
            return None
        sha = e["sha256"]
        if sha not in self._doc_ids:
            self.cur.execute("SELECT id FROM source_documents WHERE sha256=%s", (sha,))
            r = self.cur.fetchone()
            self._doc_ids[sha] = r["id"] if r else None
        return self._doc_ids[sha]

    def json_at(self, url: str):
        e = self.index.get(url)
        data = read_entry(e) if e else None
        if data is None:
            return None
        try:
            return json.loads(data)
        except ValueError:
            return None

    def person_name(self, pid: int) -> str:
        self.cur.execute("SELECT first_name, last_name FROM people WHERE id=%s", (pid,))
        r = self.cur.fetchone()
        return f"{r['first_name']} {r['last_name']}".strip() if r else f"#{pid}"

    def match_person(self, name: str, context: str) -> tuple[int | None, float | None]:
        pid = self.res.person(name, create=False, context=context, priority=3)
        if not pid:
            return None, None
        exact = fold(self.person_name(pid)) == fold(" ".join(name.split()))
        return pid, (1.0 if exact else 0.6)

    def flag_politician(self, pid: int, raw_name: str, what: str, payload: dict) -> None:
        if pid not in self.mps and pid not in self.ministers:
            return
        who = self.person_name(pid)
        kind = "MP/minister" if pid in self.ministers else "MP"
        self.res.review("entity_match", "people", pid, f"NZX: {what} '{raw_name}' matches {kind} {who}",
                        {"nzx_name": raw_name, "person": who, **payload},
                        {"action": "confirm_or_reject_identity", "person_id": pid}, priority=1)
        self.findings.append({"person": who, "person_id": pid, "nzx_name": raw_name, "what": what, **payload})

    # ── companies and securities ──
    def company(self, lst: dict, page: dict) -> int:
        pp = page.get("props", {}).get("pageProps", {})
        name = pp.get("companyName") or lst["issuer_name"]
        name = re.sub(r"\s*\(NS\)\s*$", "", name).strip()
        oid = self.res.organization(name, context=f"NZX listed company {lst['issuer_code']}")
        q = queries(page)
        contact = q.get(f'["company","contact","{lst["company_id"]}"]') or {}
        self.cur.execute(
            "UPDATE organizations SET entity_type='listed_company', website=COALESCE(website, %s) WHERE id=%s",
            ((contact.get("websiteURL") or "")[:512] or None, oid))
        self.totals["organizations"] += 1
        return oid

    def security(self, lst: dict, oid: int | None) -> int:
        self.cur.execute(
            """INSERT INTO securities (organization_id, exchange, ticker, issuer_code, isin, name, security_type, listed_date)
               VALUES (%s,'NZX',%s,%s,%s,%s,%s,%s)
               ON DUPLICATE KEY UPDATE organization_id=VALUES(organization_id), issuer_code=VALUES(issuer_code),
                 isin=VALUES(isin), name=VALUES(name), security_type=VALUES(security_type),
                 listed_date=VALUES(listed_date), id=LAST_INSERT_ID(id)""",
            (oid, lst["code"], lst["company_id"], lst["isin"], (lst["description"] or lst["issuer_name"])[:255],
             SECURITY_TYPE.get(lst["sub_category"], lst["sub_category"]), lst["first_listed"]))
        self.totals["securities"] += 1
        return self.cur.lastrowid

    def directors(self, lst: dict, page: dict, oid: int, company_name: str) -> None:
        q = queries(page)
        types = page.get("props", {}).get("pageProps", {}).get("directorTypes") or {}
        rows = q.get(f'["company","directors","{lst["company_id"]}"]') or []
        doc = self.doc_id(company_page_url(lst["issuer_code"]))
        self.cur.execute(
            """DELETE cr FROM company_roles cr JOIN source_documents sd ON sd.id=cr.source_document_id
               WHERE cr.organization_id=%s AND sd.source_id=%s AND cr.review_status='unreviewed'""", (oid, SOURCE_ID))
        self.cur.execute(
            """SELECT holder_raw_name, role_title FROM company_roles cr JOIN source_documents sd ON sd.id=cr.source_document_id
               WHERE cr.organization_id=%s AND sd.source_id=%s""", (oid, SOURCE_ID))
        kept = {(r["holder_raw_name"], r["role_title"]) for r in self.cur.fetchall()}
        fetched = self.index.get(company_page_url(lst["issuer_code"]), {}).get("fetched_at", "")[:19].replace("T", " ")
        for d in rows:
            name = " ".join(x for x in (d.get("title"), d.get("firstName"), d.get("lastName")) if x).strip()
            plain = f"{d.get('firstName') or ''} {d.get('lastName') or ''}".strip()
            title = (types.get(d.get("type")) or {}).get("title") or d.get("type")
            role = "director" if re.search(r"director|chair", title or "", re.I) else "officer"
            if (name, title) in kept:
                continue
            pid, conf = self.match_person(plain, f"NZX {title} of {company_name} ({lst['issuer_code']})")
            end = (d.get("endDate") or "")[:10]
            self.cur.execute(
                """INSERT INTO company_roles (organization_id, person_id, holder_raw_name, role, role_title,
                     appointed_date, ceased_date, match_confidence, source_document_id, retrieved_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (oid, pid, name[:512], role, (title or "")[:255] or None, (d.get("startDate") or "")[:10] or None,
                 end if end and not end.startswith("3000") else None, conf, doc, fetched or None))
            self.totals[f"company_roles_{role}"] += 1
            if pid:
                self.totals["company_roles_matched"] += 1
                self.flag_politician(pid, plain, f"{title} of {company_name}",
                                     {"company": company_name, "ticker": lst["issuer_code"], "role": title,
                                      "company_role_id": self.cur.lastrowid, "match_confidence": conf})

    # ── announcements ──
    def announcements(self, lst: dict, years: list[int], sec_by_code: dict, primary_sec: int) -> list[tuple]:
        out = []
        for y in years:
            url = year_url(lst["company_id"], y)
            anns = self.json_at(url) or []
            doc = self.doc_id(url)
            for a in anns:
                sec = sec_by_code.get(a.get("securityCode")) or primary_sec
                self.cur.execute(
                    """INSERT INTO market_announcements (security_id, external_id, announced_at, category,
                         is_price_sensitive, title, url, source_document_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                       ON DUPLICATE KEY UPDATE announced_at=VALUES(announced_at), category=VALUES(category),
                         is_price_sensitive=VALUES(is_price_sensitive), title=VALUES(title), url=VALUES(url),
                         source_document_id=VALUES(source_document_id), id=LAST_INSERT_ID(id)""",
                    (sec, str(a["id"]), nz_datetime(a.get("publicationDate") or a.get("releaseDate")), a.get("type"),
                     a.get("isPriceSensitive"), (a.get("title") or "")[:1024], ANN_URL.format(a["id"]), doc))
                self.totals["announcements"] += 1
                out.append((a, sec, self.cur.lastrowid))
        return out

    # ── holding disclosures ──
    def disclosures(self, lst: dict, company_name: str, anns: list[tuple], pdf_years: set[int]) -> None:
        for a, sec, ann_row in anns:
            if ann_date(a).year not in pdf_years or not is_disclosure(a):
                continue
            detail = self.json_at(detail_url(a["id"]))
            if detail is None:
                continue
            self.totals["disclosure_announcements"] += 1
            parsed = []
            for att in (detail or {}).get("attachments") or []:
                f = att.get("file") or {}
                url = "https://api.nzx.com" + (f.get("uri") or "")
                e = self.index.get(url)
                p = raw_path(e) if e else None
                if not p:
                    continue
                d = parse_cached(e["sha256"], p)
                self.totals["pdfs_parsed"] += 1
                self.totals[f"form_{d.get('form')}"] += 1
                parsed.append((d, self.doc_id(url)))
            nz_forms = [x for x in parsed if x[0].get("form") in ("odn", "idn", "sph")]
            chosen = nz_forms or [x for x in parsed if (x[0].get("form") or "").startswith("asx")][:1]
            if not chosen:
                d = {"form": None, "name": holder_from_title(a.get("title") or ""), "confidence": 0.3,
                     "transaction_kind": None}
                chosen = [(d, parsed[0][1] if parsed else self.doc_id(detail_url(a["id"])))]
            for d, doc in chosen:
                self.disclosure_row(lst, company_name, a, sec, ann_row, d, doc)

    def disclosure_row(self, lst, company_name, a, sec, ann_row, d, doc) -> None:
        if doc is None:
            return
        self.cur.execute("SELECT COUNT(*) n FROM holding_disclosures WHERE source_document_id=%s AND announcement_id=%s "
                         "AND review_status<>'unreviewed'", (doc, ann_row))
        if self.cur.fetchone()["n"]:
            return
        form = d.get("form")
        title = a.get("title") or ""
        is_director = form in ("odn", "idn") or (form is None and re.search(
            r"ongoing|initial disclosure|director|officer|D&O|senior manager|3Y|PDMR", title, re.I))
        dtype = "director_dealing" if is_director else "substantial_holder"
        raw = d.get("name") or holder_from_title(title) or title
        raw = re.sub(r"\s+", " ", raw).strip()
        pid = org = None
        conf = d.get("confidence") or 0.3
        context = f"NZX {dtype.replace('_', ' ')} {lst['issuer_code']} announcement {a['id']}"
        if dtype == "director_dealing":
            pid, _ = self.match_person(raw, context)
        else:
            first = primary_holder(raw)
            if ORG_WORDS.search(first):
                org = self.res.organization(first, context=context, priority=6)
            else:
                pid, _ = self.match_person(first, context)
                if not pid:
                    org = self.res.organization(first, create=False, context=context)
        details = {k: v for k, v in d.items() if k not in ("_v",) and v not in (None, "")}
        details["announcement_title"] = title
        self.cur.execute(
            """INSERT INTO holding_disclosures (security_id, announcement_id, disclosure_type, holder_raw_name, person_id,
                 holder_org_id, relevant_interest, transaction_date, transaction_kind, units_before, units_after,
                 pct_after, consideration_nzd, details, match_confidence, source_document_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (sec, ann_row, dtype, raw[:512], pid, org, (d.get("nature") or "")[:255] or None,
             d.get("date") or ann_date(a).astimezone(NZ).date(), (d.get("transaction_kind") or "")[:64] or None,
             d.get("units_before"), d.get("units_after"), d.get("pct_after"), d.get("consideration_nzd"),
             json.dumps(details, ensure_ascii=False, default=str), conf, doc))
        self.totals[f"holding_{dtype}"] += 1
        if pid:
            self.totals["holding_person_matched"] += 1
            self.flag_politician(pid, raw, f"{dtype.replace('_', ' ')} in {company_name}",
                                 {"company": company_name, "ticker": lst["issuer_code"], "announcement_id": a["id"],
                                  "holding_disclosure_id": self.cur.lastrowid})
        if org:
            self.totals["holding_org_matched"] += 1

    def clear_disclosures(self, sec_ids: list[int]) -> None:
        if not sec_ids:
            return
        marks = ",".join(["%s"] * len(sec_ids))
        self.cur.execute(f"DELETE FROM holding_disclosures WHERE security_id IN ({marks}) "
                         f"AND review_status='unreviewed'", sec_ids)

    # ── prices ──
    def prices(self, sec_by_code: dict) -> None:
        snaps = defaultdict(list)
        for path, meta in iter_raw(SOURCE_ID):
            if meta.get("kind") in ("price_performance", "price_activity", "index_performance", "yahoo_chart"):
                snaps[meta.get("code")].append((meta.get("fetched_at") or "", meta["kind"], path))
        for code, items in snaps.items():
            sec = sec_by_code.get(code)
            if not sec:
                continue
            rows: dict[date, dict] = {}
            for _, kind, path in sorted(items, key=lambda x: (x[1] != "yahoo_chart", x[0])):
                try:
                    data = json.loads(path.read_bytes())
                except ValueError:
                    continue
                if kind == "yahoo_chart":
                    self._yahoo_rows(data, rows)
                    continue
                for r in data if isinstance(data, list) else []:
                    day = nz_date(r["date"])
                    row = rows.setdefault(day, {})
                    if kind == "price_performance":
                        row.update(open=r.get("firstPrice"), high=r.get("highPrice"), low=r.get("lowPrice"),
                                   close=r.get("lastPrice") or r.get("marketPrice"), source="nzx")
                    elif kind == "price_activity":
                        row["volume"] = int(float(r.get("volume") or 0))
                    else:
                        row.update(close=r.get("capitalValue"), adj=r.get("grossValue"), source="nzx")
            batch = [(sec, d, r.get("open"), r.get("high"), r.get("low"), r.get("close"), r.get("adj"),
                      r.get("volume"), r.get("source", "nzx")) for d, r in rows.items() if r.get("close")]
            self.cur.executemany(
                """INSERT INTO security_prices (security_id, trade_date, open_price, high_price, low_price, close_price,
                     adj_close, volume, source) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON DUPLICATE KEY UPDATE open_price=VALUES(open_price), high_price=VALUES(high_price),
                     low_price=VALUES(low_price), close_price=VALUES(close_price), adj_close=VALUES(adj_close),
                     volume=VALUES(volume), source=VALUES(source)""", batch)
            self.totals["price_rows"] += len(batch)

    @staticmethod
    def _yahoo_rows(data: dict, rows: dict) -> None:
        res = ((data.get("chart") or {}).get("result") or [None])[0]
        if not res:
            return
        q = (res.get("indicators", {}).get("quote") or [{}])[0]
        adj = (res.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose") or []
        for i, ts in enumerate(res.get("timestamp") or []):
            c = (q.get("close") or [None])[i] if i < len(q.get("close") or []) else None
            if c is None:
                continue
            rows[nz_date(ts)] = {"open": q["open"][i], "high": q["high"][i], "low": q["low"][i], "close": c,
                                 "adj": adj[i] if i < len(adj) else None, "volume": q["volume"][i], "source": "yahoo"}


def run(years: list[int], codes: list[str] | None = None, pdfs: bool = True, prices: bool = True,
        include_funds: bool = False, pdf_years: list[int] | None = None) -> None:
    pdf_years = set(pdf_years or range(2025, date.today().year + 1))
    with transaction() as conn:
        n = len(ingest_inbox(conn, source_id=SOURCE_ID))
        if n:
            print(f"ingested {n} file(s) still in inbox/{SOURCE_ID}")
    index = load_index()
    e = index.get(market_url())
    if not e:
        raise SystemExit("no NZSX market page collected yet — run `woi nzx collect` first")
    listings = listings_from_market(read_entry(e), include_funds=include_funds)
    if codes:
        want = {c.upper() for c in codes}
        listings = [l for l in listings if l["code"] in want or l["issuer_code"] in want]
    by_company = defaultdict(list)
    for l in listings:
        by_company[l["company_id"]].append(l)
    findings = []
    totals = Counter()
    for cid, group in by_company.items():
        lst = next((l for l in group if l["code"] == l["issuer_code"]), group[0])
        page_entry = index.get(company_page_url(lst["issuer_code"]))
        if not page_entry:
            print(f"  -- {lst['issuer_code']}: not collected")
            continue
        page = next_data(read_entry(page_entry))
        with transaction() as conn:
            ld = Loader(conn, index)
            oid = ld.company(lst, page)
            company_name = (page.get("props", {}).get("pageProps", {}).get("companyName") or lst["issuer_name"])
            company_name = re.sub(r"\s*\(NS\)\s*$", "", company_name).strip()
            sec_by_code = {l["code"]: ld.security(l, oid) for l in group}
            primary = sec_by_code[lst["code"]]
            ld.directors(lst, page, oid, company_name)
            anns = ld.announcements(lst, years, sec_by_code, primary)
            if pdfs:
                ld.clear_disclosures(list(sec_by_code.values()))
                ld.disclosures(lst, company_name, anns, pdf_years)
            totals.update(ld.totals)
            findings.extend(ld.findings)
        print(f"  {lst['issuer_code']:5} {company_name[:40]:40} " + ", ".join(
            f"{k}={v}" for k, v in sorted(ld.totals.items()) if not k.startswith("form_")), flush=True)
    if prices:
        with transaction() as conn:
            ld = Loader(conn, index)
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO securities (exchange, ticker, name, security_type) VALUES ('NZX',%s,%s,'index')
                   ON DUPLICATE KEY UPDATE name=VALUES(name), id=LAST_INSERT_ID(id)""",
                (PRICE_INDEX[0], PRICE_INDEX[1] + " (capital; adj_close = gross)"))
            cur.execute("SELECT id, ticker FROM securities WHERE exchange='NZX'")
            sec_by_code = {r["ticker"]: r["id"] for r in cur.fetchall()}
            if codes:
                sec_by_code = {k: v for k, v in sec_by_code.items() if k in {l["code"] for l in listings} | {PRICE_INDEX[0]}}
            ld.prices(sec_by_code)
            totals.update(ld.totals)
    with transaction() as conn:
        cur = conn.cursor()
        cur.execute("UPDATE source_documents SET parse_status='parsed' WHERE source_id=%s AND parse_status='pending' "
                    "AND (url LIKE %s OR url LIKE %s)", (SOURCE_ID, "%/announcements/%/all.json", "%/companies/%"))
    print(f"\nloaded {dict(sorted(totals.items()))}")
    if findings:
        print("\nNZX names matching MPs/ministers (priority-1 review tasks):")
        for f in findings:
            print(f"  {f['person']:28} ← {f['nzx_name']:28} {f['what']} [{f.get('ticker')}]")
    else:
        print("\nno NZX director/holder matched an MP or minister")
