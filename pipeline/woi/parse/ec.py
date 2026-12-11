"""Parse Electoral Commission party donation returns into party_donations.

Two kinds of document, both fetched from Wayback copies of elections.nz
(collect/wayback.py) or by the headed collector jobs in collect/jobs.yaml:

1. **Annual returns** (source ec_party_annual_returns), one PDF per party per
   calendar year, on the Commission's fixed form:

       page 1   summary: party name, totals for Parts A, C, D, F, G, H, I
       Part A   donations over $5,000: numbered rows of
                "donor name, street address" | date(s) received | contains
                contributions YES/NO | amount (aggregated per donor)
       Part H   loans over $15,000: one block per lender
       footer   every form page is labelled "PART X ... Page N"

   Some returns have a text layer (filled electronically); many are scans.
   Scanned pages are read with RapidOCR (English PP-OCRv4 model, CPU) and the
   OCR result is cached under work/ocr/<sha256>/ so a re-run costs nothing.
   Each page becomes a list of positioned text segments; rows are recovered
   from the form's printed row numbers and the column headers, so the same
   code reads both kinds.

   Part A rows become one party_donations row each (kind='donation', part='A',
   return_type='annual'). Parts C, D, F and G are only totals on the form, so
   they are kept as aggregate rows (is_aggregate=1, donor_id NULL) with
   kind anonymous / overseas / protected_source / other_small. Part H rows
   become kind='loan'. Itemised Part A rows are reconciled with the form's
   "TOTAL FOR PART A"; a mismatch leaves an extraction review task and the
   document is marked 'partial'.

   Amended returns: when a party files more than one return for a year (the
   filename says Amended/amended/v2), the latest one is loaded as current and
   the earlier ones' rows are kept with superseded=1.

2. **Over-threshold notices** (source ec_donations_over_20k): one PDF per
   donation over $20,000 ($30,000 before 2023) filed within 10 (2023) or 20
   (2026) working days in election years, plus over-$30,000 loan notices.
   Each gives party, donor name/address, amount and date received. They load
   as return_type='notice' (or 'loan-notice').

Double counting. The same money appears in a notice and later in the annual
return (aggregated per donor). Both rows are kept, nothing is merged: when a
notice row and an annual row share party, year and donor and the amounts or
dates agree, a 'dedupe' review task records the pair for a human to confirm.
Totals must come from the view v_party_donations_preferred (migration 005),
which takes the annual return for a party-year when one is loaded and falls
back to notices only for party-years with no annual return (e.g. 2026 until
May 2027).

Donors are resolved against donors.normalized_name (upper-cased display
name, as the candidate-donation import stored them). Donors that are clearly
organisations (company, trust, union, estate ...) are linked to
organizations through Resolver.organization (fuzzy matches leave review
tasks); individuals stay person-named donors - no people rows are created.

Downloaded PDFs are untrusted input: they are only read, never executed.
"""
from __future__ import annotations

import html
import json
import re
import subprocess
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from .. import config
from ..db import transaction
from ..names import canon_party, fold, split_person
from ..resolve import Resolver
from ..store import iter_raw

ANNUAL_SOURCE = "ec_party_annual_returns"
NOTICE_SOURCE = "ec_donations_over_20k"
OCR_DIR = config.WORK_DIR / "ocr"
OCR_SCALE = 2.0

# File-name stems → canonical party name (as in the parties table). The big
# six go through names.canon_party; minor parties are matched by folded name
# and created if missing (with a review task).
FILE_PARTY = [
    (r"^ACT", "ACT New Zealand"), (r"^AJP", "Animal Justice Party"),
    (r"^ALCP", "Aotearoa Legalise Cannabis Party"), (r"^Democracy-?NZ", "DemocracyNZ"),
    (r"^Democratic-Alliance", "Democratic Alliance"), (r"^Freedoms-NZ", "Freedoms New Zealand"),
    (r"^Green", "Green Party"), (r"^Labour", "Labour Party"), (r"^Leighton-Baker", "Leighton Baker Party"),
    (r"^National|^NZNP", "National Party"), (r"^New-Conservative", "New Conservative"),
    (r"^Conservative", "Conservative Party"), (r"^New-Nation", "New Nation Party"),
    (r"^New-Zealand-Loyal", "New Zealand Loyal"), (r"^NewZeal", "NewZeal"),
    (r"^(NZ-First|NZF)", "New Zealand First Party"), (r"^(NZ-Outdoors|NZOFP|Outdoors)", "NZ Outdoors & Freedom Party"),
    (r"^Te-Pati-Maori|^Maori-Party", "Te Pāti Māori"), (r"^(TOP|Opportunity)", "The Opportunities Party (TOP)"),
    (r"^Vision-NZ", "Vision New Zealand"), (r"^Womens-Rights", "Women's Rights Party"),
    (r"^Heartland", "HeartlandNZ"), (r"^ONE-Party", "ONE Party"),
]

ORG_RE = re.compile(
    r"\b(ltd|limited|trust|trustees?|inc|incorporated|holdings|union|company|corporation|corp|group|"
    r"partnership|association|society|council|committee|estate of|estate|foundation|investments?|properties|"
    r"property|farms?|enterprises|services|industries|capital|partners|branch|electorate|club|federation|"
    r"institute|ventures|consulting|developments?|nominees|agency|plc|llc|lp|pty|co-?operative)\b", re.I)
AMOUNT_RE = re.compile(r"(\d{1,3}(?:[ ,]?\d{3})*|\d+)(?:[.,](\d{1,2})(?!\d))?")
DATE_RE = re.compile(r"(\d{1,2})\s*[/.-]\s*(\d{1,2})(?:\s*[/.-]\s*(\d{2,4}))?")
ADDRESS_START = re.compile(r"^(\d|po box|p\.?o\.? box|private bag|apt\b|apartment|unit\b|flat\b|level\b|lvl\b|suite\b|rd\s?\d|c/-|c/o)", re.I)


# ── page text: text layer or OCR, as positioned segments ─────────────────
def _bbox_pages(path: Path) -> list[list[dict]]:
    """Words with positions for every page via poppler's `pdftotext -bbox`.

    Unlike pdfplumber this includes filled-in AcroForm field values, which is
    where electronically completed returns keep every donor and amount.
    """
    out = subprocess.run(["pdftotext", "-bbox", str(path), "-"], capture_output=True, timeout=600).stdout
    pages: list[list[dict]] = []
    for pm in re.finditer(rb'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', out, re.S):
        W, H = float(pm.group(1)), float(pm.group(2))
        words = []
        for wm in re.finditer(rb'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>',
                              pm.group(3), re.S):
            words.append({"x0": float(wm.group(1)) / W, "top": float(wm.group(2)) / H, "x1": float(wm.group(3)) / W,
                          "bottom": float(wm.group(4)) / H, "text": html.unescape(wm.group(5).decode("utf-8", "replace"))})
        pages.append(words)
    return pages


def _merge_words(words: list[dict]) -> list[dict]:
    """Merge words into phrases (same line, small horizontal gap)."""
    segs: list[dict] = []
    for w in sorted(words, key=lambda w: (round(w["top"] * 400), w["x0"])):
        last = segs[-1] if segs else None
        if last and abs(last["top"] - w["top"]) < 0.004 and -0.002 <= w["x0"] - last["x1"] < 0.012:
            last["text"] += " " + w["text"]
            last["x1"], last["bottom"] = w["x1"], max(last["bottom"], w["bottom"])
        else:
            segs.append(dict(w))
    return segs


_ocr_engine = None


def _engine():
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        _ocr_engine = RapidOCR(params={"Rec.lang_type": LangRec.EN, "Rec.ocr_version": OCRVersion.PPOCRV4,
                                       "Rec.model_type": ModelType.MOBILE})
    return _ocr_engine


def _ocr(pdf_path: Path, sha: str, pno: int, strips: bool = False) -> list[dict]:
    """OCR one page (or just its top/bottom strips, to classify it), cached."""
    cache = OCR_DIR / sha / (f"{pno:04d}.strips.json" if strips else f"{pno:04d}.json")
    if cache.exists():
        return json.loads(cache.read_text())
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        img = doc[pno].render(scale=OCR_SCALE * (0.65 if strips else 1)).to_numpy()
    finally:
        doc.close()
    h, w = img.shape[:2]
    regions = [(0, int(h * 0.22)), (int(h * 0.86), h)] if strips else [(0, h)]
    segs = []
    for y0, y1 in regions:
        r = _engine()(img[y0:y1])
        for box, text, conf in zip(r.boxes if r.boxes is not None else [], r.txts or [], r.scores or []):
            xs, ys = [p[0] for p in box], [p[1] + y0 for p in box]
            segs.append({"x0": float(min(xs) / w), "x1": float(max(xs) / w), "top": float(min(ys) / h), "bottom": float(max(ys) / h),
                         "text": text.strip(), "conf": round(float(conf), 3)})
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(segs))
    return segs


class Doc:
    """A PDF whose pages are read lazily, from the text layer or by OCR."""

    def __init__(self, path: Path, sha: str):
        import pdfplumber
        self.path, self.sha = path, sha
        self.words = _bbox_pages(path)
        self.n = len(self.words)
        self.pdf = pdfplumber.open(path)
        self._cache: dict[int, list[dict]] = {}
        self.ocr_pages: set[int] = set()

    def close(self):
        self.pdf.close()

    def scanned(self, pno: int) -> bool:
        """No usable text layer: few words, or a full-page scan image (whose
        OCR layer, if any, was made by someone else and is often mis-scaled)."""
        if len(self.words[pno]) < 30:
            return True
        page = self.pdf.pages[pno]
        area = float(page.width * page.height)
        try:
            big = any((im["x1"] - im["x0"]) * (im["bottom"] - im["top"]) > 0.6 * area for im in page.images)
        except Exception:
            big = False
        return big

    def segs(self, pno: int) -> list[dict]:
        if pno not in self._cache:
            if not self.scanned(pno):
                s = _merge_words(self.words[pno])
            else:
                s = _ocr(self.path, self.sha, pno)
                self.ocr_pages.add(pno)
            self._cache[pno] = sorted(s, key=lambda g: (g["top"], g["x0"]))
        return self._cache[pno]

    def classify(self, pno: int) -> str | None:
        """Which form part a page is, OCR-ing only header/footer strips of scans."""
        if pno in self._cache or not self.scanned(pno):
            return page_part(self.segs(pno))
        strips = sorted(_ocr(self.path, self.sha, pno, strips=True), key=lambda g: (g["top"], g["x0"]))
        part = page_part(strips)
        if part is None and pno < 4 and any(re.search(r"Donations and Loans Return", s["text"], re.I) for s in strips):
            part = page_part(self.segs(pno))   # summary page: confirm on the full page
        return part

    def text(self, pno: int) -> str:
        return "\n".join(s["text"] for s in self.segs(pno))


# ── small parsers ─────────────────────────────────────────────────────────
def parse_amount(s: str) -> float | None:
    """'$1 ,879,585.14' / '$14,000.0ci' / '$5.000' → float. None if no number."""
    t = s.replace("$", " ").replace("S", " ")
    t = re.sub(r"(?<=\d)[Oo]|[Oo](?=[\d,.])", "0", t)
    t = re.sub(r"(?<=\d)\s+(?=[,.]?\d)", "", t)       # '1 ,879' → '1,879'
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", t)          # thousands commas
    m = re.search(r"(\d+)(?:[.,](\d{3}))?(?:[.,](\d{1,2}))?(?!\d)", t)
    if not m:
        return None
    whole = m.group(1) + (m.group(2) or "")
    cents = (m.group(3) or "0").ljust(2, "0")
    return float(f"{whole}.{cents}")


OCR_DIGITS = str.maketrans({"O": "0", "o": "0", "Q": "0", "c": "0", "C": "0", "D": "0", "U": "0", "u": "0",
                            "S": "5", "s": "5", "l": "1", "I": "1", "i": "1", "|": "1", "Z": "2", "z": "2",
                            "B": "8", ";": ",", ":": "."})


def parse_amount_loose(s: str) -> float | None:
    """A handwritten amount box read by OCR: '$ 50, 000', '$ 2S,cUO', '$ 33, 804: 35'."""
    t = re.sub(r"^[^\dOoQSsIl|]*", "", s.strip())             # leading '$', brackets
    t = re.sub(r"(?<=[\d,.:;])[A-Za-z|;:](?=[\d,.\sA-Za-z])|(?<=\d)[A-Za-z|](?=$)|^[A-Za-z|](?=[\d,])",
               lambda m: m.group(0).translate(OCR_DIGITS), t)
    t = t.translate(OCR_DIGITS) if re.fullmatch(r"[\dOoQcCDUuSsIil|Zz,.:; ]+", t) else t
    t = re.sub(r"\s*([,.])\s*", r"\1", t)                     # '50, 000' → '50,000'
    t = re.sub(r"(?<=\d)\s+(?=\d{2}$)", ".", t)                # '45,000 00' → cents
    m = re.match(r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?", t)
    if not m:
        return None
    return float(m.group(1).replace(",", "") + "." + (m.group(2) or "0"))


def parse_dates(s: str, year: int | None) -> list[date]:
    out = []
    for d, mth, y in DATE_RE.findall(s):
        y = int(y) if y else year
        if y is None:
            continue
        if y < 100:
            y += 2000
        try:
            out.append(date(y, int(mth), int(d)))
        except ValueError:
            continue
    if year and out:
        # "27/02, 11/05, 22/05, 26/09/2023": the year written once at the end
        out = [x if abs(x.year - year) <= 1 else x.replace(year=year) for x in out]
    return out


def split_name_address(raw: str) -> tuple[str, str]:
    raw = re.sub(r"\s+", " ", raw).strip(" ,;")
    m = re.match(r"^(.+?)\s+[-–]\s+(.*)$", raw)       # 'Wares, Robert John - 10A Jollie Street'
    if m and len(m.group(1)) < 90 and not re.search(r",\s*\d", m.group(1)):
        return m.group(1).strip(" ,"), m.group(2).strip(" ,")
    if "," in raw:
        name, rest = raw.split(",", 1)
        if not re.search(r"\d", name):
            return name.strip(), rest.strip(" ,")
    toks = raw.split(" ")
    for i in range(1, len(toks)):
        if ADDRESS_START.match(" ".join(toks[i:])):
            return " ".join(toks[:i]).strip(" ,"), " ".join(toks[i:]).strip(" ,")
    return raw, ""


def split_via(name: str) -> tuple[str, str | None]:
    m = re.split(r"\s+(?:via|c/-|c/o|per|on behalf of|by)\s+", name, maxsplit=1, flags=re.I)
    return (m[0].strip(), m[1].strip()) if len(m) == 2 else (name, None)


def is_org(name: str) -> bool:
    return bool(ORG_RE.search(name))


# ── annual return pages ───────────────────────────────────────────────────
NEW_ENTRY = re.compile(r"^[A-Z][A-Za-z'&.()\s]+(,\s*[A-Z][A-Za-z'&.\s]+)?\s+[-–]\s|^[A-Z][^\d,]+,\s*\d")
CARRY_RE = re.compile(r"^\s*(grand\s*)?totals?\b|continue|attach|see (the )?(list|schedule|spreadsheet)|full list|separate sheet|carried forward|sub-?total", re.I)
PART_FOOTER = re.compile(r"^\s*PART\s*([A-I])\b", re.I)
SUMMARY_LINES = {
    "A": re.compile(r"Part\s*A\b.*more than", re.I), "C": re.compile(r"Part\s*C\b.*Anonymous", re.I),
    "D": re.compile(r"Part\s*D\b.*Overseas", re.I), "F": re.compile(r"Part\s*F\b.*protected", re.I),
    "G": re.compile(r"Part\s*G\b.*(Other|up to)", re.I), "H": re.compile(r"Part\s*H\b.*loans", re.I),
    "I": re.compile(r"Part\s*I\b.*loans", re.I),
}


def page_part(segs: list[dict]) -> str | None:
    """The form labels every page 'PART X' bottom-left; page 1 is the summary.

    Scans often crop or garble the footer ('DADT A', 'DARTH'), so the page
    header ('PART H: PARTY LOANS ...', 'DONATIONS Complete Parts A to G') and
    the column headers of attached schedules are used as well.
    """
    if any(re.search(r"Donations and Loans Return for", s["text"], re.I) for s in segs if s["top"] < 0.25):
        if any(re.search(r"TOTAL PART.{0,3}DONATIONS|Party name", s["text"], re.I) for s in segs):
            return "summary"
    for s in segs:
        if s["top"] > 0.9 and s["x0"] < 0.2:
            m = PART_FOOTER.match(s["text"]) or re.match(r"^\s*[PD]\s*A\s*[RD]?\s*T\s*([A-I])\s*$", s["text"])
            if m:
                return m.group(1).upper()
    top = [s["text"] for s in segs if s["top"] < 0.3]
    for t in top:
        m = re.search(r"\bPART\s*([A-I])\s*:", t)
        if m:
            return m.group(1)
        if re.search(r"^DONATIONS\s+Complete Parts A", t):
            return "A"
        if re.search(r"^LOANS\s+Complete Parts H", t):
            return "H"
    # attached schedules repeat the form's column headers but have no footer
    if any(re.search(r"Donor.?s\s*name", t, re.I) for t in top) and any(re.search(r"Amount of donation", t, re.I) for t in top):
        return "A"
    if any(re.search(r"Lender.?s\s*name", t, re.I) for t in top) and any(re.search(r"Loan amount", t, re.I) for t in top):
        return "H"
    return None


def _row_amount(segs, top, bottom, x_min) -> tuple[float | None, str]:
    cands = [s for s in segs if s["x0"] >= x_min and top - 0.004 <= s["top"] <= bottom and re.search(r"\d", s["text"])]
    for s in sorted(cands, key=lambda s: -s["x0"]):
        v = parse_amount(s["text"])
        if v is not None:
            return v, s["text"]
    return None, ""


def parse_summary(segs: list[dict]) -> dict:
    """Totals on page 1: {'A': 2535038.42, 'C': 0.0, ...} plus party name."""
    out: dict = {}
    for part, rx in SUMMARY_LINES.items():
        label = next((s for s in segs if rx.search(s["text"]) and s["x0"] < 0.3), None)
        if not label:
            continue
        # the figure sits right of the label in the middle column, sometimes a line lower
        cands = [s for s in segs if label["x1"] - 0.02 < s["x0"] < 0.66 and s["x1"] < 0.7 and s is not label
                 and label["top"] - 0.012 <= s["top"] <= label["top"] + 0.028
                 and re.fullmatch(r"\$?\s*[\d,.\sOo]*\d[\d,.\sOo]*|nil", s["text"].strip(), re.I)]
        if cands:
            s = min(cands, key=lambda s: abs(s["top"] - label["top"]))
            out[part] = 0.0 if re.search(r"nil", s["text"], re.I) else parse_amount(s["text"])
    for i, s in enumerate(segs):
        if re.search(r"Party name", s["text"], re.I):
            nxt = [t for t in segs[i + 1:i + 6] if t["x0"] < 0.45 and t["top"] > s["top"] - 0.005
                   and re.search(r"[A-Za-z]{3}", t["text"]) and not re.search(r"secretary|party name|return", t["text"], re.I)]
            if nxt:
                out["party_name"] = nxt[0]["text"]
            break
    return out


def _header_x(segs, rx, default):
    s = next((s for s in segs if rx.search(s["text"])), None)
    return s["x0"] if s else default


def parse_part_a(segs: list[dict], year: int) -> tuple[list[dict], float | None]:
    """Rows of one Part A page, and the 'TOTAL FOR PART A' figure if printed here."""
    total = None
    tl = next((s for s in segs if re.search(r"TOTAL FOR PART A", s["text"], re.I)), None)
    if tl:
        v, _ = _row_amount(segs, tl["top"] - 0.006, tl["top"] + 0.012, tl["x1"])
        total = v
    hdr = [s for s in segs if re.search(r"Donor.?s\s*name", s["text"], re.I)]
    if not hdr:
        return [], total
    hdr_top = hdr[0]["top"]
    hdr_segs = [s for s in segs if abs(s["top"] - hdr_top) < 0.06]
    x_date = _header_x(hdr_segs, re.compile(r"Date donation|aggregated donations", re.I), 0.45) - 0.02
    x_yes = _header_x(hdr_segs, re.compile(r"Does the donation|contain contrib", re.I), 0.62) - 0.02
    x_amt = _header_x(hdr_segs, re.compile(r"Amount of donation|total aggregated", re.I), 0.80) - 0.03
    body_top = max(s["bottom"] for s in hdr_segs if re.search(r"YES or NO|\$0\.00|dd/mm|including GST", s["text"], re.I)) \
        if any(re.search(r"YES or NO|\$0\.00", s["text"], re.I) for s in hdr_segs) else hdr_top + 0.05
    footer = min([s["top"] for s in segs if s["top"] > 0.88 and PART_FOOTER.match(s["text"])] + [0.95])
    body = []
    for s in segs:
        if not body_top < s["top"] < footer - 0.002:
            continue
        m = re.match(r"^(\d{1,3})[.)]?\s*([A-Za-z'\"(].*)$", s["text"])
        if s["x0"] < 0.12 and m:   # row number merged into the first line of the name
            cut = s["x0"] + (s["x1"] - s["x0"]) * len(m.group(1)) / max(1, len(s["text"]))
            body.append({**s, "x1": cut, "text": m.group(1)})
            body.append({**s, "x0": cut + 0.01, "text": m.group(2)})
        else:
            body.append(s)
    anchors = sorted([s for s in body if s["x0"] < 0.12 and re.fullmatch(r"\d{1,3}", s["text"].strip())],
                     key=lambda s: s["top"])
    rows: list[dict] = []
    amt_segs = sorted([s for s in body if s["x0"] >= x_amt and parse_amount(s["text"]) is not None],
                      key=lambda s: s["top"])
    nums = [int(a["text"]) for a in anchors]
    rising = sum(1 for i in range(1, len(nums)) if nums[i] <= nums[i - 1]) <= 1
    if len(anchors) >= 2 and rising and len(anchors) >= 0.8 * len(amt_segs):
        bands = []
        for i, a in enumerate(anchors):
            start = a["top"] - 0.012
            end = anchors[i + 1]["top"] - 0.012 if i + 1 < len(anchors) else footer
            bands.append((int(a["text"]), start, end))
        # A missed row number merges two donors into one band: split any band
        # holding several amounts, and add a band for amounts above the first number.
        if bands and amt_segs and amt_segs[0]["top"] < bands[0][1]:
            bands.insert(0, (None, body_top, bands[0][1]))
        split = []
        for num, start, end in bands:
            inside = [a for a in amt_segs if start <= a["top"] < end]
            if len(inside) <= 1:
                split.append((num, start, end))
                continue
            cuts = [start] + [(inside[i]["top"] + inside[i + 1]["top"]) / 2 - 0.006 for i in range(len(inside) - 1)] + [end]
            for i in range(len(inside)):
                split.append((num if i == 0 else None, cuts[i], cuts[i + 1]))
        groups = [(num, [s for s in body if start <= s["top"] < end and s not in anchors]) for num, start, end in split]
    else:
        # Row numbers unreliable (dense attached lists, OCR misreads): every
        # line joins the amount nearest to it, preferring the row above, since
        # wrapped address lines sit below their row's first line.
        groups = [(None, [a]) for a in amt_segs]
        for s in body:
            if s in anchors or s in amt_segs or not amt_segs:
                continue
            def cost(a):
                dy = s["top"] - a["top"]
                return abs(dy) if dy >= -0.004 else abs(dy) + 0.01
            best = min(range(len(amt_segs)), key=lambda i: cost(amt_segs[i]))
            if cost(amt_segs[best]) < 0.05:
                groups[best][1].append(s)
    # a nameless row with an amount usually means its name line was captured by
    # the row above (two donors there): hand over that row's lines that sit
    # below its own amount
    in_name = lambda g: [s for s in g if s["x0"] < x_date and s["x1"] <= x_date + 0.06]
    in_amt = lambda g: [s for s in g if s["x0"] >= x_amt and parse_amount(s["text"]) is not None]
    for i in range(1, len(groups)):
        cur, prev = groups[i][1], groups[i - 1][1]
        if in_name(cur) or not in_amt(cur) or not in_amt(prev):
            continue
        ptop = min(s["top"] for s in in_amt(prev))
        below = sorted([s for s in in_name(prev) if s["top"] > ptop + 0.008], key=lambda s: (s["top"], s["x0"]))
        start = next((k for k, s in enumerate(below) if NEW_ENTRY.match(s["text"])), None)
        move = below[start:] if start is not None else []
        if move and len(move) < len(in_name(prev)):
            for s in move:
                prev.remove(s)
                cur.append(s)
    for num, inband in groups:
        name_txt = " ".join(s["text"] for s in sorted(inband, key=lambda s: (round(s["top"], 3), s["x0"]))
                            if s["x0"] < x_date and s["x1"] <= x_date + 0.06)
        date_txt = " ".join(s["text"] for s in inband if x_date <= s["x0"] < x_yes)
        yes_txt = " ".join(s["text"] for s in inband if x_yes <= s["x0"] < x_amt)
        amt_txt = " ".join(s["text"] for s in inband if s["x0"] >= x_amt)
        amount = parse_amount(amt_txt) if amt_txt else None
        name_txt = re.sub(r"\s+", " ", name_txt).strip()
        if (not name_txt and amount is None) or re.search(r"^EXAMPLE\b|Smiths Publishing|Main Street, Suburb", name_txt, re.I):
            continue          # the form's printed example row
        rows.append({"row": num, "raw": name_txt, "carry": bool(CARRY_RE.search(name_txt)), "dates_text": date_txt.strip() or None,
                     "dates": [d.isoformat() for d in parse_dates(date_txt, year)],
                     "contributions": (True if re.search(r"\byes\b", yes_txt, re.I)
                                       else False if re.search(r"\bno\b", yes_txt, re.I) else None),
                     "amount": amount, "amount_text": amt_txt})
    return rows, total


def parse_part_h(segs: list[dict], year: int) -> list[dict]:
    """Loan blocks: lender name/address under its header, amount and date beside it."""
    loans = []
    heads = [s for s in segs if re.search(r"Lender.?s name", s["text"], re.I)]
    for h in heads:
        guar = next((s["top"] for s in segs if s["top"] > h["top"] and re.search(r"Guarantor", s["text"], re.I)), h["top"] + 0.08)
        block = [s for s in segs if h["top"] + 0.025 < s["top"] < guar - 0.003]
        name = " ".join(s["text"] for s in block if s["x0"] < 0.4)
        amt = [parse_amount(s["text"]) for s in block if 0.38 <= s["x0"] < 0.6 and parse_amount(s["text"])]
        dts = " ".join(s["text"] for s in block if 0.55 <= s["x0"] < 0.75)
        name = re.sub(r"\s+", " ", name).strip()
        if name and amt and amt[0] > 0:
            loans.append({"raw": name, "amount": amt[0], "dates_text": dts or None,
                          "dates": [d.isoformat() for d in parse_dates(dts, year)]})
    return loans


def extract_annual(path: Path, meta: dict) -> dict:
    name = meta.get("original_name") or path.name
    m = re.search(r"(20\d\d)", meta.get("url", "") + name)
    year = int(m.group(1)) if m else None
    doc = Doc(path, meta["sha256"])
    rec = {"sha256": meta["sha256"], "file": name, "url": meta.get("url"), "year": year,
           "party_file": next((p for rx, p in FILE_PARTY if re.search(rx, name, re.I)), None),
           "summary": {}, "part_a_total": None, "rows": [], "loans": [], "pages": {}}
    try:
        for pno in range(doc.n):
            part = doc.classify(pno)
            rec["pages"][pno + 1] = part
            segs = doc.segs(pno) if part in ("summary", "A", "H") else []
            if part == "summary" and not rec["summary"]:
                rec["summary"] = parse_summary(segs)
            elif part == "A":
                rows, total = parse_part_a(segs, year)
                for r in rows:
                    r["page"] = pno + 1
                rec["rows"].extend(rows)
                if total is not None and rec["part_a_total"] is None:
                    rec["part_a_total"] = total
            elif part == "H":
                for ln in parse_part_h(segs, year):
                    ln["page"] = pno + 1
                    rec["loans"].append(ln)
            if part == "I" or (part is None and "I" in rec["pages"].values()):
                # past the form: the rest is the auditor's report, unless Part A
                # does not add up yet (then keep looking for attached schedules)
                stated = rec["part_a_total"] if rec["part_a_total"] is not None else rec["summary"].get("A")
                got = sum(r["amount"] or 0 for r in rec["rows"] if not r["carry"])
                if stated is not None and abs(got - stated) <= max(1.0, 0.005 * stated):
                    rec["pages"]["rest"] = f"not scanned after page {pno + 1} (Part A already reconciled)"
                    break
        rec["ocr_pages"] = sorted(p + 1 for p in doc.ocr_pages)
    finally:
        doc.close()
    # an attached schedule's own total line has no donor name: its amount equals
    # the carry-forward row on the form, or the sum of the other rows on its page
    carry_amts = [r["amount"] for r in rec["rows"] if r["carry"] and r["amount"]]
    for r in rec["rows"]:
        if r["carry"] or not r["amount"] or re.search(r"[A-Za-z]{3}", r["raw"]):
            continue
        others = sum(o["amount"] or 0 for o in rec["rows"] if o is not r and o["page"] == r["page"] and not o["carry"])
        if any(abs(r["amount"] - c) < 1 for c in carry_amts) or (others and abs(r["amount"] - others) < 1):
            r["carry"] = True
    items = [r for r in rec["rows"] if r["amount"] and not r["carry"]]
    carried = [r for r in rec["rows"] if r["amount"] and r["carry"]]
    rec["itemised_sum"] = round(sum(r["amount"] for r in items), 2)
    stated = rec["part_a_total"] if rec["part_a_total"] is not None else rec["summary"].get("A")
    rec["stated_part_a"] = stated
    ok = lambda v: stated is not None and abs(v - stated) <= max(1.0, 0.005 * stated)
    rec["reconciled"] = ok(rec["itemised_sum"])
    # "continues on attached spreadsheet" rows: fine if the attachment was read
    # (sum without them reconciles); otherwise they stand in for the unread list
    rec["carry_rows_used"] = bool(carried) and not rec["reconciled"] and ok(rec["itemised_sum"] + sum(r["amount"] for r in carried))
    rec["amended"] = bool(re.search(r"amend|-v\d", name, re.I))
    return rec


# ── over-threshold notices ───────────────────────────────────────────────
NOTICE_LABELS = [("party", r"^Party name"), ("stop", r"^Donor details"), ("donor", r"^(Donor details\s*)?Name$|^Donor details\s+Name|^Name of donor"),
                 ("address", r"^Address$|^Donor.?s address"), ("amount", r"^Total amount|^Amount of (the )?donation"),
                 ("date", r"^Date received|^Date (the )?donation"), ("end", r"^Detail of aggregated|^Contributions|^Contributor")]


def extract_notice(path: Path, meta: dict) -> dict:
    """One donation (or loan) per notice: label/value pairs on page 1."""
    name = meta.get("original_name") or path.name
    rec = {"sha256": meta["sha256"], "file": name, "url": meta.get("url"), "kind": "donation",
           "return_type": "notice", "fields": {}, "ok": False, "problems": []}
    if re.search(r"loan", name + (meta.get("url") or ""), re.I):
        rec["kind"], rec["return_type"] = "loan", "loan-notice"
    try:
        doc = Doc(path, meta["sha256"])
    except Exception as e:      # truncated download etc.
        rec["error"] = f"unreadable: {e}"
        return rec
    try:
        if doc.n == 0:
            rec["error"] = "no pages (truncated download?)"
            return rec
        segs = doc.segs(0)
        rec["ocr"] = bool(doc.ocr_pages)
    finally:
        doc.close()
    title = " ".join(s["text"] for s in segs if s["top"] < 0.12)
    rec["title"] = title[:200]
    if re.search(r"loan", title, re.I):
        rec["kind"], rec["return_type"] = "loan", "loan-notice"
    found: dict[str, dict] = {}
    for key, rx in NOTICE_LABELS:
        for s in segs:
            if s["x0"] < 0.5 and re.search(rx, s["text"].strip(), re.I) and (key != "donor" or "party" in found and s["top"] > found["party"]["top"]):
                found[key] = s
                break
    order = sorted(found.items(), key=lambda kv: kv[1]["top"])

    def value(key):
        lab = found.get(key)
        if not lab:
            return ""
        nxt = min([v["top"] for k, v in order if v["top"] > lab["top"] + 0.006] + [lab["top"] + 0.08])
        vals = [s for s in segs if s is not lab and s["x0"] > lab["x1"] + 0.01 and s["x0"] > 0.25
                and lab["top"] - 0.012 <= s["top"] < nxt - 0.004 and s["text"].strip() not in ("$",)
                and not re.search(r"^(Provide|Please|for an|of the|street address|residential|received|give the|"
                                  r"For aggregated|unincorporated|business or)", s["text"], re.I)]
        return " ".join(s["text"] for s in sorted(vals, key=lambda s: (round(s["top"], 3), s["x0"]))).strip()

    f = {k: value(k) for k in ("party", "donor", "address", "amount", "date")}
    rec["fields"] = f
    rec["amount"] = parse_amount(f["amount"]) if f["amount"] else None
    if f["amount"] and (rec["amount"] is None or not 20000 <= rec["amount"] <= 5_000_000):
        loose = parse_amount_loose(f["amount"])
        if loose and 20000 <= loose <= 5_000_000:
            rec["amount"] = loose
            rec["problems"].append(f"amount read loosely from {f['amount']!r}")
    # the filename is the Commission's own label: donor (initial + surname, or
    # company) and the date the notice was published
    fm = re.match(r"^(?P<donor>.+?)[_-]+(?P<d>\d{1,2})[_-]+(?P<mon>[A-Za-z]+)[_-]+(?P<y>20\d\d)", Path(name).stem)
    file_year = int(fm.group("y")) if fm else None
    rec["file_donor"] = re.sub(r"[_-]+", " ", fm.group("donor")).strip() if fm else None
    dts = parse_dates(f["date"], file_year)
    if not dts:   # "11 August 2023"
        dm = re.search(r"(\d{1,2})\s*([A-Za-z]{3,9})[\s,]+(20\d\d)", f["date"])
        if dm:
            try:
                from datetime import datetime
                dts = [datetime.strptime(f"{dm.group(1)} {dm.group(2)[:3]} {dm.group(3)}", "%d %b %Y").date()]
            except ValueError:
                pass
    rec["date"] = dts[-1].isoformat() if dts else None
    rec["year"] = dts[-1].year if dts else file_year
    if not dts:
        rec["problems"].append("date received not read")
    # sanity: these notices exist only for donations over $20,000 ($30,000
    # before 2023; loans over $30,000) — a smaller figure is a misread
    if rec["amount"] is None or not 20000 <= rec["amount"] <= 5_000_000:
        rec["problems"].append(f"amount not plausible: {f['amount']!r}")
    rec["party_match"] = match_party_text(f["party"])
    if not rec["party_match"]:
        rec["problems"].append(f"party not recognised: {f['party']!r}")
    donor = f["donor"]
    if rec["file_donor"]:
        from rapidfuzz import fuzz
        fd = rec["file_donor"]
        surname = fold(fd.split(" ")[-1]) if not is_org(fd) else fold(fd)
        if not donor or fuzz.partial_ratio(surname, fold(donor)) < 80:
            rec["problems"].append(f"donor read as {donor!r}; using the filename's {fd!r}")
            donor = fd
    rec["donor"] = donor
    rec["ok"] = bool(rec["party_match"] and donor and rec["amount"]
                     and not any(p.startswith("amount") for p in rec["problems"]))
    return rec


def match_party_text(text: str) -> str | None:
    """Party name as written (or OCR'd) on a form → canonical name, or None."""
    if not text:
        return None
    c = canon_party(text)
    if c:
        return c
    from rapidfuzz import fuzz
    t = fold(text)
    cands = {"national party": "National Party", "act new zealand": "ACT New Zealand", "labour party": "Labour Party",
             "green party": "Green Party", "new zealand first": "New Zealand First Party", "nz first": "New Zealand First Party",
             "te pati maori": "Te Pāti Māori", "the opportunity party": "The Opportunities Party (TOP)",
             "opportunity": "The Opportunities Party (TOP)", "freedoms new zealand": "Freedoms New Zealand",
             "new conservative": "New Conservative", "vision new zealand": "Vision New Zealand",
             "nz loyal": "New Zealand Loyal", "new zealand loyal": "New Zealand Loyal", "democracynz": "DemocracyNZ",
             "outdoors": "NZ Outdoors & Freedom Party", "animal justice": "Animal Justice Party",
             "legalise cannabis": "Aotearoa Legalise Cannabis Party", "conservative party": "Conservative Party"}
    if fuzz.partial_ratio("national", t) >= 75:      # no other party has 'national' in its name
        return "National Party"
    if re.search(r"\bnew ?zeal\b(?!and)", t) and "national" not in t:   # NewZeal, not "New Zealand ..."
        return "NewZeal"
    best = max(cands, key=lambda k: (fuzz.partial_ratio(k, t), len(k)))
    return cands[best] if fuzz.partial_ratio(best, t) >= 80 else None


# ── resolution helpers ───────────────────────────────────────────────────
HONORIFIC_TOKENS = {"hon", "rt", "dr", "sir", "dame", "mr", "mrs", "ms", "miss", "prof", "the", "kc", "qc", "mp"}


class Entities:
    """Parties and donors, matched by folded name; creations are reviewable."""

    def __init__(self, conn):
        self.conn, self.res = conn, Resolver(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT id, name FROM parties")
            self.parties = {fold(r["name"]): r["id"] for r in cur.fetchall()}
            cur.execute("SELECT id, first_name, last_name, org_name, normalized_name, organization_id FROM donors")
            self.donors = {}
            for r in cur.fetchall():
                for k in {fold(r["normalized_name"] or ""), fold(f"{r['first_name'] or ''} {r['last_name'] or ''}"),
                          fold(r["org_name"] or "")}:
                    if k:
                        self.donors.setdefault(k, r["id"])
        self.created = Counter()

    def party(self, name: str, context: str) -> int:
        canon = canon_party(name) or name
        key = fold(canon)
        if key in self.parties:
            return self.parties[key]
        alt = re.sub(r"\b(party|the|of|nz|new zealand|aotearoa)\b", " ", key)
        alt = re.sub(r"\s+", " ", alt).strip()
        for k, pid in self.parties.items():
            if alt and re.sub(r"\s+", " ", re.sub(r"\b(party|the|of|nz|new zealand|aotearoa)\b", " ", k)).strip() == alt:
                return pid
        with self.conn.cursor() as cur:
            cur.execute("INSERT INTO parties (name) VALUES (%s)", (canon[:255],))
            pid = cur.lastrowid
        self.parties[key] = pid
        self.created["parties"] += 1
        self.res.review("entity_match", "parties", pid, f"New party '{canon}' created from EC return",
                        {"name": name, "context": context}, {"action": "confirm_or_merge", "party_id": pid}, 4)
        return pid

    def donor(self, raw_name: str, *, surname_first: bool, context: str) -> tuple[int | None, bool]:
        """(donor_id, is_org). Organisations also get an organizations link."""
        name = re.sub(r"\s+", " ", raw_name).strip(" ,.;:-")
        if len(re.sub(r"[^A-Za-z]", "", name)) < 3:
            return None, False
        org = is_org(name)
        if org:
            first = last = None
            display = name
            key = fold(name)
        else:
            clean = re.sub(r"\([^)]*\)", " ", name).replace(",", " ")
            toks = [t for t in clean.split() if t]
            if "," in re.sub(r"\([^)]*\)", " ", name) and not surname_first:   # 'Wares, Robert John'
                last_part, first_part = re.sub(r"\([^)]*\)", " ", name).split(",", 1)
                first = " ".join(t for t in first_part.split() if fold(t) not in HONORIFIC_TOKENS)
                last = last_part.strip()
            elif surname_first and len(toks) > 1:
                last_tok, rest = toks[0], [t for t in toks[1:] if fold(t) not in HONORIFIC_TOKENS]
                first, last = " ".join(rest), last_tok
            else:
                first, last = split_person(clean)
            if name.isupper():
                first, last = first.title(), last.title()
            display = f"{first} {last}".strip()
            key = fold(display)
        did = self.donors.get(key)
        if did is None:
            with self.conn.cursor() as cur:
                norm = display.upper()[:255]
                cur.execute("SELECT id FROM donors WHERE normalized_name=%s", (norm,))
                row = cur.fetchone()
                if row:
                    did = row["id"]
                else:
                    cur.execute("INSERT INTO donors (first_name, last_name, org_name, normalized_name) VALUES (%s,%s,%s,%s)",
                                (first, last, display[:255] if org else None, norm))
                    did = cur.lastrowid
                    self.created["donors"] += 1
            self.donors[key] = did
        if org:
            with self.conn.cursor() as cur:
                cur.execute("SELECT organization_id FROM donors WHERE id=%s", (did,))
                if cur.fetchone()["organization_id"] is None:
                    oid = self.res.organization(name, context=context)
                    cur.execute("UPDATE donors SET organization_id=%s, org_name=COALESCE(org_name,%s) WHERE id=%s",
                                (oid, name[:255], did))
                    self.created["org_links"] += 1
        return did, org


def surname_first_doc(rows: list[dict]) -> bool:
    """Labour lists 'HIPKINS RT HON CHRIS': honorifics after the first word give it away."""
    hits = sum(1 for r in rows if re.match(r"^[A-Z'\-]+,?\s+(RT\s+)?(HON|DR|SIR|DAME)\b", split_name_address(r["raw"])[0]))
    caps = sum(1 for r in rows if split_name_address(r["raw"])[0].isupper())
    return hits >= 2 and caps >= 0.6 * max(1, len(rows))


# ── run / load ───────────────────────────────────────────────────────────
def run(load: bool = False) -> None:
    config.WORK_DIR.mkdir(parents=True, exist_ok=True)
    annual, notices = [], []
    for path, meta in iter_raw(ANNUAL_SOURCE):
        if path.suffix.lower() != ".pdf":
            continue
        try:
            rec = extract_annual(path, meta)
        except Exception as e:     # truncated/corrupt download: record and move on
            rec = {"sha256": meta["sha256"], "file": meta.get("original_name"), "error": f"{type(e).__name__}: {e}"}
            print(f"  !! {rec['file']}: {rec['error']}")
            annual.append(rec)
            continue
        rec["wayback_timestamp"] = meta.get("wayback_timestamp")
        annual.append(rec)
        print(f"  annual {rec['year']} {rec['file']}: {len(rec['rows'])} rows, sum {rec['itemised_sum']:,.2f} "
              f"vs stated {rec['stated_part_a']}, {'OK' if rec['reconciled'] else 'MISMATCH'}"
              f"{', ocr pages ' + str(len(rec['ocr_pages'])) if rec.get('ocr_pages') else ''}", flush=True)
    for path, meta in iter_raw(NOTICE_SOURCE):
        if path.suffix.lower() != ".pdf":
            continue
        rec = extract_notice(path, meta)
        rec["wayback_timestamp"] = meta.get("wayback_timestamp")
        notices.append(rec)
        print(f"  notice {rec['file']}: {rec.get('party_match')!r} {rec.get('donor')!r} {rec.get('amount')} {rec.get('date')} "
              f"{'' if rec['ok'] else 'UNUSABLE '}{rec.get('error', '')} {'; '.join(rec['problems'])}", flush=True)
    candidates = []
    for path, meta in iter_raw(CANDIDATE_SOURCE):
        m = re.search(r"(20\d\d)-Candidate-Returns\.xlsx$", meta.get("original_name", ""), re.I)
        if m and m.group(1) == "2020":     # 2011/14/17/23 are already in candidate_overview
            rows = extract_candidates(path, 2020)
            candidates.append({"sha256": meta["sha256"], "file": meta["original_name"], "rows": rows})
            print(f"  candidates 2020: {len(rows)} rows, {sum(1 for r in rows if r['total_donations'])} with donations")
    cand_pdfs = []
    for path, meta in iter_raw(CANDIDATE_SOURCE):
        if path.suffix.lower() == ".pdf" and CAND_FILE.match(meta.get("original_name", "")):
            try:
                rec = extract_candidate_pdf(path, meta)
            except Exception as e:
                rec = {"sha256": meta["sha256"], "file": meta.get("original_name"), "error": f"{type(e).__name__}: {e}"}
            cand_pdfs.append(rec)
            print(f"  candidate {rec['file']}: {len(rec.get('rows', []))} rows, {rec.get('itemised_sum')} vs "
                  f"{rec.get('part_a_total')} {'OK' if rec.get('reconciled') else 'MISMATCH'} {rec.get('error', '')}", flush=True)
    out = config.WORK_DIR / "ec_party_donations.json"
    out.write_text(json.dumps({"annual": annual, "notices": notices, "candidates": candidates, "candidate_pdfs": cand_pdfs},
                              ensure_ascii=False, indent=1, default=str))
    print(f"wrote {out}")
    if load:
        _load(annual, notices, candidates, cand_pdfs)
        write_summary()


def _doc_id(cur, sha):
    cur.execute("SELECT id FROM source_documents WHERE sha256=%s", (sha,))
    row = cur.fetchone()
    return row["id"] if row else None


INSERT_PD = """INSERT INTO party_donations
  (party_id, donor_id, year, date_received, amount, kind, donor_raw_name, donor_address, return_type,
   source_document_id, part, is_aggregate, dates_text, via_name, has_contributions, source_page,
   extraction_method, superseded, notes)
  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""
AGG_KINDS = {"C": "anonymous", "D": "overseas", "F": "protected_source", "G": "other_small"}


def _load(annual: list[dict], notices: list[dict], candidates: list[dict] = (), cand_pdfs: list[dict] = ()) -> None:
    with transaction() as conn:
        ent = Entities(conn)
        res = ent.res
        totals = Counter()
        # which return is current for each party-year: amended/v2 beats original, later capture beats earlier
        groups: dict[tuple, list[dict]] = defaultdict(list)
        with conn.cursor() as cur:
            for rec in annual:
                rec["doc_id"] = _doc_id(cur, rec["sha256"])
                if rec.get("error"):
                    if rec["doc_id"]:
                        cur.execute("UPDATE source_documents SET parse_status='failed', notes=%s WHERE id=%s",
                                    (rec["error"][:1000], rec["doc_id"]))
                    continue
                pname = rec["party_file"] or rec["summary"].get("party_name") or rec["file"]
                rec["party_id"] = ent.party(pname, f"annual return {rec['file']}")
                groups[(rec["party_id"], rec["year"])].append(rec)
        for key, recs in groups.items():
            recs.sort(key=lambda r: (r["amended"], r.get("wayback_timestamp") or ""))
            for r in recs[:-1]:
                r["superseded"] = 1
            recs[-1]["superseded"] = 0
        for rec in annual:
            if rec.get("error") or not rec.get("doc_id"):
                continue
            doc_id, pid, yr, sup = rec["doc_id"], rec["party_id"], rec["year"], rec["superseded"]
            method = "ocr:rapidocr-en-ppocrv4" if rec.get("ocr_pages") else "pdf-text"
            sf = surname_first_doc(rec["rows"])
            with conn.cursor() as cur:
                cur.execute("DELETE FROM party_donations WHERE source_document_id=%s", (doc_id,))
            for r in rec["rows"]:
                if not r["amount"] or (r["carry"] and not rec["carry_rows_used"]):
                    continue
                name, addr = split_name_address(r["raw"])
                if sf and " " not in name and addr and not re.search(r"\d", addr.split(",")[0]):
                    more, _, addr = addr.partition(",")   # 'FRIZZELL, RICHARD, 20 Burleigh St'
                    name, addr = f"{name} {more.strip()}", addr.strip()
                donor_name, via = split_via(name)
                notes = None
                did = None
                if r["carry"]:
                    notes = f"stands in for an attached schedule that was not read: '{r['raw'][:120]}'"
                else:
                    did, _ = ent.donor(donor_name, surname_first=sf, context=f"{rec['file']} p{r['page']}")
                    if did is None:
                        notes = "donor name not read from the page; see source page"
                dates = r["dates"]
                with conn.cursor() as cur:
                    cur.execute(INSERT_PD, (pid, did, yr, dates[0] if dates else None, r["amount"], "donation",
                                            (donor_name or None) and donor_name[:512], (addr or None) and addr[:512],
                                            "annual", doc_id, "A", 1 if r["carry"] else 0,
                                            (r["dates_text"] or "")[:255] or None, (via or "")[:255] or None,
                                            None if r["contributions"] is None else int(r["contributions"]),
                                            r["page"], method, sup, notes))
                    if did is None and not r["carry"]:
                        res.review("extraction", "party_donations", cur.lastrowid,
                                   f"Unnamed Part A row ${r['amount']:,.2f} in {rec['file']} p{r['page']}",
                                   {"row": r}, {"action": "fill_donor"}, 4)
                totals[f"annual_rows_{yr}"] += 1
            for ln in rec["loans"]:
                name, addr = split_name_address(ln["raw"])
                lender, via = split_via(name)
                did, _ = ent.donor(lender, surname_first=False, context=f"{rec['file']} loan p{ln['page']}")
                with conn.cursor() as cur:
                    cur.execute(INSERT_PD, (pid, did, yr, ln["dates"][0] if ln["dates"] else None, ln["amount"], "loan",
                                            lender[:512], addr[:512] or None, "annual", doc_id, "H", 0,
                                            (ln["dates_text"] or "")[:255] or None, via, None, ln["page"], method, sup, None))
                totals["loans"] += 1
            for part, kind in AGG_KINDS.items():
                v = rec["summary"].get(part)
                if v:
                    with conn.cursor() as cur:
                        cur.execute(INSERT_PD, (pid, None, yr, None, v, kind, f"(Part {part} total)", None, "annual",
                                                doc_id, part, 1, None, None, None, 1, method, sup,
                                                "aggregate from the return's summary page; donors not itemised"))
            status = "parsed" if rec["reconciled"] or rec["carry_rows_used"] else "partial"
            note = (f"Part A itemised {rec['itemised_sum']:,.2f} vs stated {rec['stated_part_a']}; "
                    f"{len(rec['rows'])} rows; ocr pages {rec.get('ocr_pages')}; superseded={sup}")
            with conn.cursor() as cur:
                cur.execute("UPDATE source_documents SET parse_status=%s, notes=%s, period_start=%s, period_end=%s WHERE id=%s",
                            (status, note[:1000], f"{yr}-01-01", f"{yr}-12-31", doc_id))
            if status == "partial":
                res.review("extraction", "source_documents", doc_id,
                           f"Party return {rec['file']}: Part A rows do not reconcile with the stated total",
                           {"itemised_sum": rec["itemised_sum"], "stated": rec["stated_part_a"], "rows": len(rec["rows"]),
                            "pages": rec["pages"]}, {"action": "check_rows"}, 3)
            totals[f"docs_{status}"] += 1
        # notices
        for rec in notices:
            with conn.cursor() as cur:
                doc_id = _doc_id(cur, rec["sha256"])
                if not doc_id:
                    continue
                cur.execute("DELETE FROM party_donations WHERE source_document_id=%s", (doc_id,))
            if not rec["ok"]:
                rec.setdefault("fields", {})
                with conn.cursor() as cur:
                    cur.execute("UPDATE source_documents SET parse_status='failed', notes=%s WHERE id=%s",
                                (json.dumps({"error": rec.get("error"), "fields": rec["fields"]})[:1000], doc_id))
                res.review("extraction", "source_documents", doc_id, f"Notice {rec['file']} could not be read",
                           {"fields": rec["fields"], "error": rec.get("error"), "problems": rec.get("problems")},
                           {"action": "enter_manually"}, 4)
                totals["notices_failed"] += 1
                continue
            f = rec["fields"]
            pid = ent.party(rec["party_match"], f"notice {rec['file']}")
            donor_name, via = split_via(split_name_address(rec["donor"])[0])
            did, _ = ent.donor(donor_name, surname_first=False, context=f"notice {rec['file']}")
            with conn.cursor() as cur:
                cur.execute(INSERT_PD, (pid, did, rec["year"], rec["date"], rec["amount"], rec["kind"], donor_name[:512],
                                        f["address"][:512] or None, rec["return_type"], doc_id, None, 0,
                                        f["date"][:255] or None, via, None, 1,
                                        "ocr:rapidocr-en-ppocrv4" if rec.get("ocr") else "pdf-text", 0,
                                        "; ".join(rec["problems"]) or None))
                pd_id = cur.lastrowid
                cur.execute("UPDATE source_documents SET parse_status=%s WHERE id=%s",
                            ("partial" if rec["problems"] else "parsed", doc_id))
            if rec["problems"]:
                res.review("extraction", "party_donations", pd_id, f"Check notice {rec['file']}: " + "; ".join(rec["problems"])[:300],
                           {"fields": f, "parsed": {"amount": rec["amount"], "date": rec["date"], "donor": rec["donor"]}},
                           {"action": "confirm_or_edit"}, 5)
            totals[f"notices_{rec['year']}"] += 1
        _flag_duplicates(conn, res, totals)
        for cand in candidates:
            with conn.cursor() as cur:
                doc_id = _doc_id(cur, cand["sha256"])
            load_candidates(conn, ent, cand["rows"], doc_id, totals)
            if doc_id:
                with conn.cursor() as cur:
                    cur.execute("UPDATE source_documents SET parse_status='parsed' WHERE id=%s", (doc_id,))
        load_candidate_donations(conn, ent, list(cand_pdfs), totals)
        totals.update({f"created_{k}": v for k, v in ent.created.items()})
        print(f"loaded {dict(sorted(totals.items()))}")


def _flag_duplicates(conn, res, totals) -> None:
    """A notice and an annual-return row for the same donor, party and year whose
    amount or date agrees is probably the same money. Keep both; ask a human."""
    with conn.cursor() as cur:
        cur.execute("""SELECT n.id nid, a.id aid, n.party_id, n.year, n.donor_id, n.amount n_amount, a.amount a_amount,
                              n.date_received n_date, a.dates_text a_dates, n.donor_raw_name
                         FROM party_donations n JOIN party_donations a
                           ON a.party_id = n.party_id AND a.year = n.year AND a.donor_id = n.donor_id
                          AND a.return_type = 'annual' AND a.superseded = 0 AND a.kind = n.kind
                        WHERE n.return_type IN ('notice','loan-notice') AND n.donor_id IS NOT NULL""")
        pairs = cur.fetchall()
    for p in pairs:
        same_amount = abs(float(p["n_amount"]) - float(p["a_amount"])) < 0.5
        d = p["n_date"]
        same_date = bool(d) and any(dd == d for dd in parse_dates(p["a_dates"] or "", p["year"]))
        if not (same_amount or same_date):
            totals["notice_annual_same_donor_other_amount"] += 1
            continue
        res.review("dedupe", "party_donations", p["nid"],
                   f"Notice #{p['nid']} and annual return row #{p['aid']} look like the same donation ({p['donor_raw_name']}, {p['year']})",
                   {k: (str(v) if v is not None else None) for k, v in p.items()} | {"same_amount": same_amount, "same_date": same_date},
                   {"action": "confirm_same_donation", "keep_for_totals": p["aid"], "notice": p["nid"]}, 6)
        totals["dedupe_tasks"] += 1


# ── 2020 candidate returns (source ec_candidate_returns) ─────────────────
# The Commission's summary spreadsheet has one row per electorate candidate:
# PARTY | ELECTORATE | SURNAME | FIRST NAME(S) | TOTAL DONATIONS | TOTAL EXPENSES,
# with 'NIL' for none and 'not received' where no return was filed. 2020 is
# the gap year in candidate_overview (2011/14/17/23 were imported earlier);
# NIL is stored as 0.00 like those years, 'not received' rows are skipped.
CANDIDATE_SOURCE = "ec_candidate_returns"


def _money(v):
    if isinstance(v, (int, float)):
        return float(v)
    if v is None or re.fullmatch(r"\s*nil\s*", str(v), re.I):
        return 0.0
    return parse_amount(str(v)) if re.search(r"\d", str(v)) else None


def extract_candidates(path: Path, year: int) -> list[dict]:
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb.worksheets[0].iter_rows(values_only=True))
    hdr = [fold(str(h or "")) for h in rows[0]]
    col = lambda *names: next(i for i, h in enumerate(hdr) if any(n in h for n in names))
    ip, ie, il, iff = col("party"), col("electorate"), col("surname", "lastname"), col("first")
    idn, iex = col("donation"), col("expense")
    out = []
    for r in rows[1:]:
        if not r[il]:
            continue
        don, exp = r[idn], r[iex]
        out.append({"year": year, "party": (r[ip] or "Independent").strip(), "electorate": str(r[ie]).strip(),
                    "last": str(r[il]).strip(), "first": str(r[iff] or "").strip(),
                    "received": not re.search(r"not received", f"{don} {exp}", re.I),
                    "total_donations": _money(don), "total_expenses": _money(exp)})
    return out


CAND_FILE = re.compile(r"^(?P<year>20\d\d)_(?P<party>[^_]+)_(?P<electorate>[^_]+)_(?P<last>[^_]+)_(?P<first>[^_.]+)\.pdf$", re.I)


def extract_candidate_pdf(path: Path, meta: dict) -> dict:
    """Part A (donations over $1,500) of one candidate's return; same form family as the party return."""
    name = meta.get("original_name") or path.name
    m = CAND_FILE.match(name)
    rec = {"sha256": meta["sha256"], "file": name, "rows": [], "part_a_total": None, "pages": {}}
    if not m:
        rec["error"] = "filename does not follow {year}_{party}_{electorate}_{SURNAME}_{First}.pdf"
        return rec
    rec.update({k: m.group(k).replace("-", " ") for k in ("party", "electorate", "last", "first")})
    rec["year"] = int(m.group("year"))
    doc = Doc(path, meta["sha256"])
    try:
        for pno in range(doc.n):
            part = doc.classify(pno)
            rec["pages"][pno + 1] = part
            if part == "A":
                rows, total = parse_part_a(doc.segs(pno), rec["year"])
                for r in rows:
                    r["page"] = pno + 1
                rec["rows"].extend(rows)
                if total is not None and rec["part_a_total"] is None:
                    rec["part_a_total"] = total
            elif part in ("B", "C", "D", "E", "F", "G") and any(v == "A" for v in rec["pages"].values()):
                break          # Part A is behind us; the rest is contributions/expenses
        rec["ocr_pages"] = sorted(p + 1 for p in doc.ocr_pages)
    finally:
        doc.close()
    got = sum(r["amount"] or 0 for r in rec["rows"] if not r["carry"])
    st = rec["part_a_total"]
    rec["itemised_sum"] = round(got, 2)
    # Part A only holds donations over $1,500: a smaller figure is a misread
    # (e.g. '$2' for a handwritten '$2,000') even if it happens to match the total
    plausible = all(r["amount"] > 1500 for r in rec["rows"] if r["amount"] and not r["carry"])
    rec["reconciled"] = plausible and st is not None and abs(got - st) <= max(1.0, 0.005 * st)
    return rec


def load_candidate_donations(conn, ent: "Entities", recs: list[dict], totals: Counter) -> None:
    """2020 candidate Part A rows → donations, linked to candidate_overview like earlier years."""
    res = ent.res
    for rec in recs:
        if rec.get("error"):
            totals["candidate_pdf_errors"] += 1
            continue
        with conn.cursor() as cur:
            doc_id = _doc_id(cur, rec["sha256"])
            if not doc_id:
                continue
            cur.execute("DELETE FROM donations WHERE source_document_id=%s", (doc_id,))
        first = rec["first"].title() if rec["first"].isupper() else rec["first"]
        person = res.person(f"{first} {rec['last'].title()}", create=False,
                            context=f"{rec['year']} candidate return {rec['file']}")
        with conn.cursor() as cur:
            co = None
            if person:
                cur.execute("SELECT id FROM candidate_overview WHERE year=%s AND people_id=%s", (str(rec["year"]), person))
                co = cur.fetchone()
        if not rec["reconciled"]:
            # handwritten returns OCR badly; rows that do not add up to the stated
            # Part A total are not loaded (no junk donors) - a human enters them
            with conn.cursor() as cur:
                cur.execute("UPDATE source_documents SET parse_status='partial', notes=%s WHERE id=%s",
                            (f"not loaded: Part A itemised {rec['itemised_sum']:,.2f} vs stated {rec['part_a_total']}", doc_id))
            res.review("extraction", "source_documents", doc_id,
                       f"Candidate return {rec['file']}: Part A not read reliably; enter donations by hand",
                       {"itemised_sum": rec["itemised_sum"], "stated": rec["part_a_total"],
                        "rows": [{k: r.get(k) for k in ("raw", "amount", "dates_text", "page")} for r in rec["rows"]]},
                       {"action": "enter_manually"}, 5)
            totals["candidate_pdf_not_reconciled"] += 1
            continue
        if not person or not co:
            res.review("entity_match", "source_documents", doc_id,
                       f"Candidate return {rec['file']}: no {rec['year']} candidate_overview row for this name",
                       {"file": rec["file"]}, {"action": "link_candidate"}, 4)
            totals["candidate_pdf_unlinked"] += 1
            continue
        for r in rec["rows"]:
            if not r["amount"] or r["carry"]:
                continue
            name, addr = split_name_address(r["raw"])
            donor_name, via = split_via(name)
            did, _ = ent.donor(donor_name, surname_first=False, context=f"{rec['file']} p{r['page']}")
            if did is None:
                res.review("extraction", "source_documents", doc_id,
                           f"Unnamed Part A row ${r['amount']:,.2f} in {rec['file']} p{r['page']}", {"row": r},
                           {"action": "fill_donor"}, 5)
                continue
            notes = "; ".join(x for x in [f"dates as written: {r['dates_text']}" if r["dates_text"] else "",
                                          f"via {via}" if via else "",
                                          "" if rec["reconciled"] else "return did not reconcile with its Part A total"] if x)
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO donations (year, date, amount, money_or_goods_services, location, notes, donor_id,
                                              candidate_person_id, candidate_overview_id, source_document_id)
                       VALUES (%s,%s,%s,'Not Required or Stated',%s,%s,%s,%s,%s,%s)""",
                    (str(rec["year"]), r["dates"][0] if r["dates"] else None, r["amount"], addr[:255] or None,
                     notes or None, did, person, co["id"], doc_id))
            totals[f"candidate_donations_{rec['year']}"] += 1
        with conn.cursor() as cur:
            cur.execute("UPDATE source_documents SET parse_status=%s, notes=%s WHERE id=%s",
                        ("parsed" if rec["reconciled"] else "partial",
                         f"Part A itemised {rec['itemised_sum']:,.2f} vs stated {rec['part_a_total']}", doc_id))
        if not rec["reconciled"]:
            res.review("extraction", "source_documents", doc_id,
                       f"Candidate return {rec['file']}: Part A rows do not reconcile",
                       {"itemised_sum": rec["itemised_sum"], "stated": rec["part_a_total"]}, {"action": "check_rows"}, 5)


def load_candidates(conn, ent: "Entities", rows: list[dict], doc_id: int | None, totals: Counter) -> None:
    res = ent.res
    with conn.cursor() as cur:
        cur.execute("SELECT id, name FROM electorates")
        electorates = {fold(r["name"]).replace(" ", "").replace("-", ""): r["id"] for r in cur.fetchall()}
    for c in rows:
        if not c["received"]:
            totals["candidates_no_return"] += 1
            continue
        ekey = fold(c["electorate"]).replace(" ", "").replace("-", "")
        eid = electorates.get(ekey)
        if eid is None:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO electorates (name) VALUES (%s)", (c["electorate"][:255],))
                eid = electorates[ekey] = cur.lastrowid
            totals["created_electorates"] += 1
        pid = ent.party(c["party"], f"{c['year']} candidate returns")
        first = c["first"].title() if c["first"].isupper() else c["first"]
        person = res.person(f"{first} {c['last'].title()}", context=f"{c['year']} candidate, {c['party']}, {c['electorate']}",
                            priority=6)
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO candidate_overview (year, people_id, party_id, electorate_id, total_donations, total_expenses, original_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)
                   ON DUPLICATE KEY UPDATE party_id=VALUES(party_id), electorate_id=VALUES(electorate_id),
                     total_donations=VALUES(total_donations), total_expenses=VALUES(total_expenses)""",
                (str(c["year"]), person, pid, eid, c["total_donations"] or 0, c["total_expenses"] or 0,
                 f"ec-summary-doc-{doc_id}" if doc_id else None))
        totals[f"candidate_overview_{c['year']}"] += 1


# ── summary report ───────────────────────────────────────────────────────
def _fmt(v) -> str:
    return f"${float(v or 0):,.0f}"


def write_summary(path: Path | None = None) -> Path:
    """exports/party_donations_summary.md: totals, top donors, coverage gaps."""
    from ..db import connect
    path = path or config.EXPORT_DIR / "party_donations_summary.md"
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT pa.name party, t.* FROM v_party_donation_totals t JOIN parties pa ON pa.id = t.party_id
                           ORDER BY t.year, t.total DESC""")
            totals = cur.fetchall()
            cur.execute("""SELECT sd.id, sd.title, sd.source_id, sd.parse_status, sd.notes, sd.url FROM source_documents sd
                           WHERE sd.source_id IN (%s,%s) ORDER BY sd.source_id, sd.title""", (ANNUAL_SOURCE, NOTICE_SOURCE))
            docs = cur.fetchall()
            cur.execute("""SELECT p.donor_id, d.first_name, d.last_name, d.org_name, d.organization_id, o.name org,
                                  SUM(p.amount) total, COUNT(*) n, GROUP_CONCAT(DISTINCT p.year ORDER BY p.year) years,
                                  GROUP_CONCAT(DISTINCT CONCAT(pa.name, ' ', p.year, ': $', FORMAT(p.amount, 0))
                                               ORDER BY p.amount DESC SEPARATOR '; ') detail
                             FROM v_party_donations_preferred p JOIN donors d ON d.id = p.donor_id
                             JOIN parties pa ON pa.id = p.party_id LEFT JOIN organizations o ON o.id = d.organization_id
                            WHERE p.is_aggregate = 0
                            GROUP BY p.donor_id ORDER BY total DESC LIMIT 25""")
            top = cur.fetchall()
            cur.execute("""SELECT pa.name party, pd.year, pd.return_type, COUNT(*) n, SUM(pd.amount) s
                             FROM party_donations pd JOIN parties pa ON pa.id = pd.party_id
                            WHERE pd.return_type IN ('notice','loan-notice') GROUP BY pa.name, pd.year, pd.return_type
                            ORDER BY pd.year, s DESC""")
            notices = cur.fetchall()
            cur.execute("""SELECT task_type, subject_table, COUNT(*) n FROM review_tasks WHERE status='open'
                             AND (subject_table IN ('party_donations','parties') OR (subject_table='source_documents'
                                  AND subject_id IN (SELECT id FROM source_documents WHERE source_id IN (%s,%s))))
                            GROUP BY task_type, subject_table""", (ANNUAL_SOURCE, NOTICE_SOURCE))
            tasks = cur.fetchall()
            cur.execute("SELECT year, COUNT(*) n, SUM(total_donations) s FROM candidate_overview GROUP BY year ORDER BY year")
            cand = cur.fetchall()
    finally:
        conn.close()
    gaps_file = config.WORK_DIR / "ec_wayback_gaps.json"
    gaps = json.loads(gaps_file.read_text()) if gaps_file.exists() else {}

    L = ["# Party donations summary", "",
         f"Generated by `python -m woi parse ec --load` (pipeline/woi/parse/ec.py) on {date.today().isoformat()}. "
         "Sources: Electoral Commission party annual returns (`ec_party_annual_returns`) and election-year "
         "over-$20,000 donation notices (`ec_donations_over_20k`), fetched from Wayback Machine copies of elections.nz. "
         "Every row in `party_donations` carries `source_document_id`.", "",
         "**How totals are counted.** Totals come from the view `v_party_donations_preferred`: the annual return "
         "for any party-year that has one loaded, notices only for party-years without an annual return. A donation "
         "disclosed in a notice is normally included again (aggregated per donor) in that year's annual return; both "
         "rows are kept, and where the amount or date agree a `dedupe` review task records the pair. Superseded "
         "returns (an amended return was also loaded) and loans are excluded. `total` = Part A (named donors over "
         "$5,000) + Parts C, D, F and G as stated on the return's summary page.", "",
         "**Caveats.** Many returns are scanned; they were read by OCR (RapidOCR, English model) and Part A rows were "
         "reconciled against the return's stated Part A total. Documents marked *partial* below did not reconcile and "
         "have an open review task; their itemised rows are incomplete or contain OCR errors. Donor matching is by "
         "name only: two donors with the same name are one donor here until a human splits them.", "",
         "## Totals per party per year", "",
         "| Year | Party | Basis | Total declared | Part A itemised | Under threshold (G) | Anonymous | Overseas | Protected | Named donors |",
         "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for t in totals:
        L.append(f"| {t['year']} | {t['party']} | {t['basis']} | {_fmt(t['total'])} | {_fmt(t['itemised'])} | "
                 f"{_fmt(t['under_threshold'])} | {_fmt(t['anonymous'])} | {_fmt(t['overseas'])} | "
                 f"{_fmt(t['protected_source'])} | {t['n_named']} |")
    L += ["", "## Top 25 donors across parties (itemised donations, preferred rows)", "",
          "| # | Donor | Organisation link | Total | Rows | Years | Breakdown |", "|---:|---|---|---:|---:|---|---|"]
    for i, d in enumerate(top, 1):
        name = d["org_name"] or f"{d['first_name'] or ''} {d['last_name'] or ''}".strip()
        org = f"#{d['organization_id']} {d['org']}" if d["organization_id"] else "(individual)"
        L.append(f"| {i} | {name} | {org} | {_fmt(d['total'])} | {d['n']} | {d['years']} | {(d['detail'] or '')[:300]} |")
    L += ["", "## Over-threshold notices loaded", "", "| Year | Party | Type | Notices | Sum |", "|---|---|---|---:|---:|"]
    L += [f"| {n['year']} | {n['party']} | {n['return_type']} | {n['n']} | {_fmt(n['s'])} |" for n in notices]
    L += ["", "## Candidate returns (candidate_overview)", "", "| Year | Candidates | Total donations |", "|---|---:|---:|"]
    L += [f"| {c['year']} | {c['n']} | {_fmt(c['s'])} |" for c in cand]
    L += ["", "## Documents and parse status", "", "| Source | Document | Status | Notes |", "|---|---|---|---|"]
    for d in docs:
        if d["source_id"] == NOTICE_SOURCE and d["parse_status"] == "parsed":
            continue
        L.append(f"| {d['source_id']} | {d['title']} | {d['parse_status']} | {(d['notes'] or '').replace('|', '/')[:200]} |")
    n_ok = sum(1 for d in docs if d["source_id"] == NOTICE_SOURCE and d["parse_status"] == "parsed")
    L += ["", f"({n_ok} notices parsed cleanly are not listed.)", "",
          "Open review tasks from this load: " + (", ".join(f"{t['task_type']}/{t['subject_table']}: {t['n']}" for t in tasks) or "none"), "",
          "## Coverage gaps (need the headed-browser collector)", "",
          "Wayback holds only what its crawler happened to capture. These need `python -m woi browse ec_party_annual_returns` "
          "and `python -m woi browse ec_donations_over_threshold` (collect/jobs.yaml) on a desktop, then `woi push`, "
          "`woi ingest`, `woi parse ec --load`:", ""]
    if gaps:
        L.append(f"- **2026 over-$20,000 notices**: {gaps.get('notices_2026_pdf_captured', '?')} captured as PDFs; "
                 f"{len(gaps.get('notices_2026_html_only', []))} more exist on elections.nz but Wayback only holds the bot-challenge page: "
                 + ", ".join(gaps.get("notices_2026_html_only", [])) + ".")
        L.append(f"- **2023 notices published as images** (not parsed): " + ", ".join(gaps.get("notices_2023_images_only", [])) + ".")
        L.append("- **Truncated on Wayback** (1 MiB cut-off or corrupt): " + ", ".join(gaps.get("truncated_on_wayback", [])) + ".")
        L.append("- **Captured only as challenge page**: " + ", ".join(gaps.get("annual_returns_html_only", [])) + ".")
    L += ["- **2024 and 2025 notices**: no `Donation-returns/2024|2025` or over-$30,000 notice captures exist on Wayback. "
          "Check the index pages `donations-exceeding-30000/`, `donations-protected-from-disclosure/` and "
          "`party-loans-exceeding-30000/` with the browser job.",
          "- **Parties whose 2024/2025 returns were not captured**: compare the party list on "
          "`party-donations-and-loans-by-year/` against the documents table above (e.g. DemocracyNZ, Freedoms NZ, "
          "NZ Loyal, Leighton Baker Party, Democratic Alliance, New Nation filed 2023 returns but no 2024/2025 copies were found).",
          "- **2026 annual returns** are not due until 30 April 2027.", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L))
    print(f"wrote {path}")
    return path
