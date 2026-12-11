"""Collect NZX main-board (NZSX) companies, directors, announcements and prices.

Sources, all public and reachable from the server with a browser User-Agent:

  www.nzx.com/markets/NZSX                    market page; its __NEXT_DATA__ JSON
                                              lists every quoted instrument (ISIN,
                                              issuer code/id, category, listing date)
  www.nzx.com/companies/<CODE>/announcements  company page; __NEXT_DATA__ carries
                                              directors (+ position titles), summary
                                              (first listed, auditor) and contact
  api.nzx.com/public/company/<ID>/announcements/<YEAR>/all.json
                                              one year of announcement metadata —
                                              the same call the site's year picker
                                              makes (the page itself ignores ?year=)
  api.nzx.com/public/announcement/<id>/data.json   body + attachment list
  api.nzx.com/public/announcement/<id>/attachment/<aid>/<id>-<aid>.pdf
  api.nzx.com/public/instrument/<ISIN>/metrics/performance/past/2Y.json  daily OHLC
  api.nzx.com/public/instrument/<ISIN>/metrics/activity/past/2Y.json     daily volume
  api.nzx.com/public/index/NZ50/metrics/performance/past/1Y.json         S&P/NZX 50

Only those exact periods are served (1Y/3Y/5Y on instruments and 2Y on the
index return 403), so NZX history reaches back two years for shares and one
for the index. Every run stores a new snapshot, so history accumulates; the
2023→ gap is attempted from Yahoo's chart API, which may answer 429.

Every response is kept byte-for-byte in the raw store (source_id "nzx"). A
URL index in work/nzx_index.json records which content hash each URL last
returned, which makes reruns incremental: past years, announcement details
and PDFs are fetched once; mutable pages (market list, company pages, the
current year, prices) are refetched when older than MUTABLE_MAX_AGE.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date, datetime, timezone

import requests

from .. import config
from ..store import now_iso, save_bytes

SOURCE_ID = "nzx"
WWW = "https://www.nzx.com"
API = "https://api.nzx.com/public"
YAHOO = "https://query2.finance.yahoo.com/v8/finance/chart/"
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) Chrome/130"
DELAY = 1.5                     # seconds between requests to nzx.com
MUTABLE_MAX_AGE = 20 * 3600     # refetch changing pages after this many seconds
INDEX_PATH = config.WORK_DIR / "nzx_index.json"
PRICE_INDEX = ("NZ50", "S&P/NZX 50 Index")

# Instruments that are a company's equity (not ETFs, unit trusts, warrants, rights, prefs)
EQUITY_CATEGORIES = {"SHRS"}
FUND_SUBCATEGORIES = {"ETF", "OPENEND"}

# Announcements whose PDFs are holding disclosures. Most are type SHINTR, but
# issuers also file ongoing disclosure notices as GENERAL or ADMIN.
DISCLOSURE_TITLE = re.compile(
    r"ongoing disclosure|initial disclosure|director'?s?.{0,3}(interest|dealing|disclosure)|"
    r"\bD&O\b|officer disclosure|senior manager|appendix 3[XYZ]|PDMR|"
    r"substantial (product |security |share)?holder|\bSPH\b|\bSSH\b|ceasing to be|becoming a substantial",
    re.I,
)


# ── fetch plumbing ────────────────────────────────────────────────────────
_session: requests.Session | None = None
_last_request = 0.0


def _http() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update({"User-Agent": BROWSER_UA, "Accept-Language": "en-NZ,en;q=0.9"})
    return _session


def _get(url: str, *, delay: float = DELAY, timeout: int = 60) -> requests.Response | None:
    """Polite GET: spacing between calls, backoff on 429/5xx; None on 403/404."""
    global _last_request
    for wait in (15, 60, 180, None):
        gap = time.monotonic() - _last_request
        if gap < delay:
            time.sleep(delay - gap)
        _last_request = time.monotonic()
        try:
            r = _http().get(url, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout) as e:
            print(f"  .. {type(e).__name__} on {url}")
            r = None
        if r is not None:
            if r.status_code in (403, 404, 410):
                return None
            if r.status_code not in (429, 500, 502, 503, 504):
                r.raise_for_status()
                return r
            print(f"  .. HTTP {r.status_code} on {url}")
        if wait is None:
            return None
        time.sleep(wait)
    return None


def load_index() -> dict:
    return json.loads(INDEX_PATH.read_text()) if INDEX_PATH.exists() else {}


def save_index(index: dict) -> None:
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = INDEX_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(index, indent=0, sort_keys=True))
    tmp.replace(INDEX_PATH)


def raw_path(entry: dict):
    """Where a fetched URL's bytes live: raw/nzx/<sha><ext>, or still in the inbox."""
    p = config.RAW_DIR / SOURCE_ID / f"{entry['sha256']}{entry['ext']}"
    if p.exists():
        return p
    inbox = config.INBOX_DIR / SOURCE_ID / entry["file"]
    return inbox if inbox.exists() else None


def read_entry(entry: dict) -> bytes | None:
    p = raw_path(entry)
    return p.read_bytes() if p else None


def _age(entry: dict) -> float:
    t = datetime.fromisoformat(entry["fetched_at"])
    return (datetime.now(timezone.utc) - t).total_seconds()


def fetch(index: dict, url: str, filename: str, meta: dict, *, mutable: bool = False,
          delay: float = DELAY) -> bytes | None:
    """Fetch url unless the index already has a fresh copy; store it; return the bytes."""
    entry = index.get(url)
    if entry and (not mutable or _age(entry) < MUTABLE_MAX_AGE):
        data = read_entry(entry)
        if data is not None:
            return data
    r = _get(url, delay=delay)
    if r is None:
        return None
    data = r.content
    ext = "." + filename.rsplit(".", 1)[-1] if "." in filename else ""
    path = save_bytes(config.INBOX_DIR / SOURCE_ID, filename, data, {
        "source_id": SOURCE_ID, "url": url, "content_type": r.headers.get("Content-Type", "").split(";")[0],
        **meta,
    })
    index[url] = {"sha256": hashlib.sha256(data).hexdigest(), "ext": ext, "file": path.name,
                  "fetched_at": now_iso(), "kind": meta.get("kind")}
    return data


def next_data(html: bytes | str) -> dict:
    """The JSON a Next.js page was rendered from."""
    if isinstance(html, bytes):
        html = html.decode("utf-8", "replace")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else {}


def queries(page: dict) -> dict:
    """dehydrated react-query cache → {queryHash: data}."""
    qs = page.get("props", {}).get("pageProps", {}).get("dehydratedState", {}).get("queries", [])
    return {q["queryHash"]: q["state"].get("data") for q in qs}


# ── what is listed ────────────────────────────────────────────────────────
def market_url() -> str:
    return f"{WWW}/markets/NZSX"


def listings_from_market(html: bytes, include_funds: bool = False) -> list[dict]:
    """One row per equity instrument on the NZSX board, joined to its issuer id."""
    q = queries(next_data(html))
    active = {a["code"]: a for a in q.get('["activeInstruments"]') or []}
    out = []
    for m in q.get('["marketInstruments","NZSX"]') or []:
        a = active.get(m["code"])
        if not a or a.get("category") not in EQUITY_CATEGORIES:
            continue
        if a.get("subCategory") in FUND_SUBCATEGORIES and not include_funds:
            continue
        out.append({
            "code": m["code"], "isin": m.get("ISIN") or a.get("isin"), "company_id": a.get("companyId"),
            "issuer_code": m.get("issuerCode"), "issuer_name": clean_name(m.get("issuerName") or ""),
            "description": m.get("description"), "category": a.get("category"),
            "sub_category": a.get("subCategory"), "first_listed": (a.get("firstListedDate") or "")[:10] or None,
            "capitalisation": m.get("capitalisation"),
        })
    return out


def clean_name(name: str) -> str:
    """'Chorus Limited (NS)' → 'Chorus Limited' (NS = non-standard designation)."""
    return re.sub(r"\s*\((NS|NZX|NS\.)\)\s*$", "", name).strip()


def is_disclosure(ann: dict) -> bool:
    return ann.get("type") == "SHINTR" or bool(DISCLOSURE_TITLE.search(ann.get("title") or ""))


def ann_date(ann: dict) -> datetime:
    v = ann.get("publicationDate") or ann.get("releaseDate")
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, timezone.utc)
    return datetime.fromisoformat(v)


# ── per company ───────────────────────────────────────────────────────────
def company_page_url(code: str) -> str:
    return f"{WWW}/companies/{code}/announcements"


def year_url(company_id: str, year: int) -> str:
    return f"{API}/company/{company_id}/announcements/{year}/all.json"


def collect_company(index: dict, lst: dict, years: list[int]) -> list[dict]:
    """Company page (directors, summary) + one announcement list per year."""
    code, cid = lst["issuer_code"], lst["company_id"]
    fetch(index, company_page_url(code), f"company-{code}.html",
          {"kind": "company_page", "title": f"NZX company page {code}", "code": code}, mutable=True)
    anns = []
    this_year = date.today().year
    for y in years:
        data = fetch(index, year_url(cid, y), f"announcements-{cid}-{y}.json",
                     {"kind": "announcement_list", "title": f"NZX announcements {code} {y}", "code": code,
                      "period_start": f"{y}-01-01", "period_end": f"{y}-12-31"},
                     mutable=(y >= this_year - (1 if date.today().month == 1 else 0)))
        if data:
            try:
                anns.extend(json.loads(data))
            except ValueError:
                print(f"  !! {code} {y}: not JSON")
    return anns


def detail_url(ann_id) -> str:
    return f"{API}/announcement/{ann_id}/data.json"


def collect_disclosure(index: dict, ann: dict) -> int:
    """Announcement body + its PDF attachments. Returns PDFs newly fetched or present."""
    aid = ann["id"]
    published = ann_date(ann).date().isoformat()
    data = fetch(index, detail_url(aid), f"announcement-{aid}.json",
                 {"kind": "announcement_detail", "title": ann.get("title"), "published_date": published,
                  "announcement_id": aid, "code": ann.get("companyCode")})
    if not data:
        return 0
    n = 0
    try:
        detail = json.loads(data) or {}
    except ValueError:
        detail = {}
    for att in detail.get("attachments") or []:
        f = att.get("file") or {}
        if not f.get("uri") or not (f.get("mimeType") or "").endswith("pdf"):
            continue
        pdf = fetch(index, "https://api.nzx.com" + f["uri"], f"{aid}-{att['id']}.pdf",
                    {"kind": "announcement_pdf", "title": att.get("label") or ann.get("title"),
                     "published_date": published, "announcement_id": aid, "attachment_id": att["id"],
                     "code": ann.get("companyCode"), "nzx_sha256": f.get("signature")})
        if pdf:
            if f.get("signature") and hashlib.sha256(pdf).hexdigest() != f["signature"]:
                print(f"  !! {aid}-{att['id']}.pdf sha256 differs from NZX's signature")
            n += 1
    return n


# ── prices ────────────────────────────────────────────────────────────────
def price_urls(isin: str) -> dict:
    return {"performance": f"{API}/instrument/{isin}/metrics/performance/past/2Y.json",
            "activity": f"{API}/instrument/{isin}/metrics/activity/past/2Y.json"}


def index_url(index_id: str = PRICE_INDEX[0]) -> str:
    return f"{API}/index/{index_id}/metrics/performance/past/1Y.json"


def yahoo_url(symbol: str, start: date, end: date) -> str:
    p1 = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
    p2 = int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp())
    return f"{YAHOO}{requests.utils.quote(symbol)}?period1={p1}&period2={p2}&interval=1d&events=div,split"


def collect_prices(index: dict, listings: list[dict], since: date) -> dict:
    """NZX 2-year daily history per ISIN + NZX50, then try Yahoo for the older gap."""
    stats = {"nzx": 0, "yahoo": 0, "yahoo_blocked": False}
    for lst in listings:
        for kind, url in price_urls(lst["isin"]).items():
            if fetch(index, url, f"prices-{kind}-{lst['code']}.json",
                     {"kind": f"price_{kind}", "title": f"NZX {kind} 2Y {lst['code']}", "code": lst["code"],
                      "isin": lst["isin"]}, mutable=True):
                stats["nzx"] += 1
    if fetch(index, index_url(), f"index-{PRICE_INDEX[0]}.json",
             {"kind": "index_performance", "title": f"NZX {PRICE_INDEX[1]} 1Y", "code": PRICE_INDEX[0]},
             mutable=True):
        stats["nzx"] += 1
    # Yahoo: the period before NZX's window. One probe first; it rate-limits whole IPs.
    gap_end = date(date.today().year - 2, date.today().month, date.today().day)
    if since >= gap_end:
        return stats
    symbols = [("^NZ50", PRICE_INDEX[0])] + [(f"{l['code']}.NZ", l["code"]) for l in listings]
    for symbol, code in symbols:
        url = yahoo_url(symbol, since, gap_end)
        if url in index:
            continue
        r = None
        try:
            r = _http().get(url, timeout=60)
        except requests.RequestException as e:
            print(f"  .. yahoo {symbol}: {e}")
        if r is None or r.status_code == 429:
            print(f"  .. yahoo answered {getattr(r, 'status_code', 'nothing')} for {symbol}; "
                  f"skipping Yahoo for this run (prices before {gap_end} not filled)")
            stats["yahoo_blocked"] = True
            break
        if r.status_code == 200:
            path = save_bytes(config.INBOX_DIR / SOURCE_ID, f"yahoo-{code}-{since}-{gap_end}.json", r.content,
                              {"source_id": SOURCE_ID, "url": url, "kind": "yahoo_chart", "code": code,
                               "title": f"Yahoo chart {symbol} {since}..{gap_end}", "content_type": "application/json"})
            index[url] = {"sha256": hashlib.sha256(r.content).hexdigest(), "ext": ".json", "file": path.name,
                          "fetched_at": now_iso(), "kind": "yahoo_chart"}
            stats["yahoo"] += 1
        time.sleep(3)
    return stats


# ── driver ────────────────────────────────────────────────────────────────
def parse_years(spec: str) -> list[int]:
    if "-" in spec:
        a, b = spec.split("-", 1)
        return list(range(int(a), int(b) + 1))
    return [int(y) for y in spec.split(",")]


def run(years: list[int], codes: list[str] | None = None, pdf_years: list[int] | None = None,
        prices: bool = True, pdfs: bool = True, include_funds: bool = False) -> None:
    from ..db import transaction
    from ..store import ingest_inbox

    index = load_index()
    market = fetch(index, market_url(), "market-NZSX.html", {"kind": "market_page", "title": "NZX NZSX market"},
                   mutable=True)
    if not market:
        raise RuntimeError("could not fetch the NZSX market page")
    listings = listings_from_market(market, include_funds=include_funds)
    if codes:
        want = {c.upper() for c in codes}
        listings = [l for l in listings if l["code"] in want or l["issuer_code"] in want]
    companies = {}
    for l in listings:
        companies.setdefault(l["company_id"], l)
    print(f"{len(listings)} equity instruments, {len(companies)} companies")
    pdf_years = set(pdf_years or [])
    totals = {"announcements": 0, "disclosures": 0, "pdfs": 0}
    try:
        for i, lst in enumerate(companies.values(), 1):
            anns = collect_company(index, lst, years)
            disc = [a for a in anns if ann_date(a).year in pdf_years and is_disclosure(a)] if pdfs else []
            n_pdf = sum(collect_disclosure(index, a) for a in disc)
            totals["announcements"] += len(anns)
            totals["disclosures"] += len(disc)
            totals["pdfs"] += n_pdf
            print(f"  [{i}/{len(companies)}] {lst['issuer_code']}: {len(anns)} announcements, "
                  f"{len(disc)} disclosures, {n_pdf} pdf(s)", flush=True)
            if i % 10 == 0:
                save_index(index)
        if prices:
            totals["prices"] = collect_prices(index, listings, date(min(years), 1, 1))
    finally:
        save_index(index)
        with transaction() as conn:
            docs = ingest_inbox(conn, source_id=SOURCE_ID)
        print(f"ingested {len(docs)} new file(s) into raw/{SOURCE_ID}")
    print(f"collected {totals}")
