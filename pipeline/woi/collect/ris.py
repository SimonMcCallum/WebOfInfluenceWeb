"""Regulatory Impact Statements / Regulatory Analysis Summaries (regulation.govt.nz).

When a Cabinet decision changes regulation, officials must write a RIS:
the problem, the options, who is affected, and the costs and benefits. That is
the best public evidence of who wins and who loses from a decision, so each
RIS becomes a policy_items row (kind 'cabinet_decision', reference = the
REG-nnn ID) with its PDF in the raw store for impact extraction.

The listing (12 per page, newest first) is plain HTML; each item page has a
labelled metadata block (Author, Ministerial portfolio, Relevant legislation,
Document signed date, Date published, ID number) and a PDF link under
/assets/RIS-Documents/. Licence: CC BY 4.0.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .. import config
from ..store import save_bytes

SOURCE_ID = "regulatory_impact_statements"
BASE = "https://www.regulation.govt.nz"
LISTING = BASE + "/publications-and-resources/regulatory-analysis-summaries/search/?start={start}"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/130 WebOfInfluence-research"}
FIELDS = ["Author", "Ministerial portfolio", "Relevant legislation", "Document signed date", "Date published", "ID number"]


def _get(url: str) -> requests.Response:
    for wait in (5, 20, 60):
        r = requests.get(url, headers=UA, timeout=90)
        if r.status_code < 500 and r.status_code != 429:
            return r
        time.sleep(wait)
    r.raise_for_status()
    return r


def _date(s: str | None) -> str | None:
    for fmt in ("%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime((s or "").strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def parse_item(html: str, url: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    main = soup.select_one("main") or soup
    lines = [l for l in main.get_text("\n", strip=True).split("\n") if l]
    meta = {"url": url, "title": soup.select_one("h1").get_text(" ", strip=True) if soup.select_one("h1") else None}
    for f in FIELDS:
        if f + ":" in lines:
            i = lines.index(f + ":")
            meta[f] = lines[i + 1] if i + 1 < len(lines) else None
    pdfs = [urljoin(BASE, a["href"]) for a in main.select("a[href]") if a["href"].lower().endswith(".pdf")]
    meta["pdf_urls"] = pdfs
    return meta


def collect(since: str = "2023-11-27", max_pages: int = 200, delay: float = 2.0) -> int:
    """Walk the listing newest-first until items are older than `since` (by publish date)."""
    state_file = config.DATA_DIR / "collector-state" / "ris.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    seen = set(json.loads(state_file.read_text())) if state_file.exists() else set()
    n_new, stop = 0, False
    for page in range(max_pages):
        r = _get(LISTING.format(start=page * 12))
        soup = BeautifulSoup(r.text, "lxml")
        links = [urljoin(BASE, a["href"]) for a in soup.select("a[href]")
                 if "/regulatory-analysis-summaries/" in a["href"] and "/search/" not in a["href"]
                 and a["href"].rstrip("/") != "/publications-and-resources/regulatory-analysis-summaries"]
        links = list(dict.fromkeys(links))
        if not links:
            break
        for url in links:
            if url in seen:
                continue
            time.sleep(delay)
            ir = _get(url)
            if ir.status_code != 200:
                continue
            meta = parse_item(ir.text, url)
            published = _date(meta.get("Date published"))
            signed = _date(meta.get("Document signed date"))
            if (signed or published or "9999") < since and (published or "0000") < since:
                stop = True
                continue
            pdf_bytes, pdf_url = None, None
            for pu in meta["pdf_urls"][:1]:
                time.sleep(delay)
                pr = _get(pu)
                if pr.ok and pr.content[:4] == b"%PDF":
                    pdf_bytes, pdf_url = pr.content, pu
            record = {
                "source_id": SOURCE_ID, "url": pdf_url or url, "page_url": url, "title": meta.get("title"),
                "agency": meta.get("Author"), "portfolio": meta.get("Ministerial portfolio"),
                "legislation": meta.get("Relevant legislation"), "signed_date": signed,
                "published_date": published, "reference": meta.get("ID number"), "licence": "CC BY 4.0",
            }
            if pdf_bytes:
                save_bytes(config.INBOX_DIR / SOURCE_ID, pdf_url.rsplit("/", 1)[-1], pdf_bytes,
                           {**record, "content_type": "application/pdf"})
            else:  # keep the metadata even when the PDF is withheld or missing
                save_bytes(config.INBOX_DIR / SOURCE_ID, re.sub(r"\W+", "-", record["reference"] or url)[-80:] + ".json",
                           json.dumps(record).encode(), {**record, "content_type": "application/json"})
            seen.add(url)
            n_new += 1
            print(f"  {record['reference'] or '?':10} {signed or published} {record['title'][:90] if record['title'] else url}")
        state_file.write_text(json.dumps(sorted(seen)))
        if stop:
            break
        time.sleep(delay)
    print(f"{n_new} new RIS document(s); run `woi ingest` then `woi policy load`")
    return n_new
