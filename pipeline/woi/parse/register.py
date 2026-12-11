"""Parse the Register of Pecuniary and Other Specified Interests of MPs.

The annual summary booklet (J.7) is set in one column:

    Miles Anderson (National, Waitaki)                          ← bold: member
    1 Company directorships and controlling interests           ← bold: category
        Animal Scanning Services (NZ) Limited – farming         ← regular: item
        Southburn Amenities Society Incorporated – community property
        management                                              ← wrapped item

Bold vs regular comes from the font name. A regular line is a wrap of the
previous item when its first word would not have fitted on the previous line
(i.e. the typesetter had to break), which pdfplumber's x-positions let us test.

Each item becomes one interest_declarations row, verbatim in raw_text, with
the counterparty before the ' – ' split out and resolved to an organisation
for the categories that name one. Every row starts 'unreviewed'.
"""
from __future__ import annotations

import json
import re
from collections import Counter

import pdfplumber

from .. import config
from ..db import transaction
from ..names import fold
from ..resolve import Resolver
from ..store import iter_raw

SOURCE_ID = "pecuniary_register"
MEMBER_RE = re.compile(r"^(?P<name>[^()\d][^()]*?)\s*\((?P<party>[^,()]+),\s*(?P<seat>[^()]+)\)\s*$")
CATEGORY_RE = re.compile(r"^(?P<num>\d{1,2})\s+(?P<label>[A-Z].*)$")
YEAR_RE = re.compile(r"AS AT 31 JANUARY (\d{4})", re.I)
DASH_SPLIT = re.compile(r"\s+[–—-]\s+")

# Category labels (numbering has shifted between Standing Orders revisions, so
# match on the label). Anything else in bold — e.g. the Appendix B clauses
# reprinted at the back of the booklet — ends the members section.
CATEGORY_LABELS = [
    ("company directorships", "company_directorships"), ("other companies", "other_companies"),
    ("employment", "employment"), ("beneficial interests", "trusts"),
    ("organisations and trusts seeking", "orgs_seeking_govt_funding"), ("real property", "real_property"),
    ("retirement schemes", "retirement_schemes"), ("superannuation", "retirement_schemes"),
    ("managed investment", "investment_schemes"), ("investment schemes", "investment_schemes"),
    ("debts owed to you", "debts_owed_to_member"), ("debts owed by you", "debts_owed_by_member"),
    ("overseas travel", "overseas_travel"), ("gifts", "gifts"), ("discharged debts", "discharged_debts"),
    ("debts discharged", "discharged_debts"), ("payment for activities", "payments_for_activities"),
    ("payments for activities", "payments_for_activities"), ("any other", "other"), ("other", "other"),
]


def category_code(label: str) -> str | None:
    low = label.lower()
    return next((code for prefix, code in CATEGORY_LABELS if low.startswith(prefix)), None)
# Categories whose counterparty is an organisation worth linking into the web.
ORG_CATEGORIES = {"company_directorships", "other_companies", "employment", "trusts", "orgs_seeking_govt_funding",
                  "investment_schemes", "debts_owed_to_member", "debts_owed_by_member", "overseas_travel",
                  "gifts", "discharged_debts", "payments_for_activities", "retirement_schemes", "real_property"}
NOT_AN_ORG = re.compile(r"^(self-employed|kiwisaver|family home|n/?a|nil|various|\w+)$", re.I)


def _is_bold(line) -> bool:
    return "Bold" in line["chars"][0]["fontname"]


def extract(path) -> tuple[int | None, list[dict]]:
    items: list[dict] = []
    year = None
    member = category = None
    with pdfplumber.open(path) as pdf:
        for pno, page in enumerate(pdf.pages, 1):
            lines = [l for l in page.extract_text_lines() if l["text"].strip()]
            if year is None:
                m = YEAR_RE.search(" ".join(l["text"] for l in lines[:4]))
                year = int(m.group(1)) if m else None
            bold_x = [l["x0"] for l in lines if _is_bold(l) and MEMBER_RE.match(l["text"])]
            item_lines = [l for l in lines if not _is_bold(l)]
            if not bold_x and not member:
                continue
            col_x = min(bold_x) if bold_x else None
            item_x = Counter(round(l["x0"]) for l in item_lines).most_common(1)
            item_x = item_x[0][0] if item_x else None
            right_edge = max((l["x1"] for l in item_lines if item_x and abs(l["x0"] - item_x) < 3), default=0)
            prev_item_line = None
            for l in lines:
                text = l["text"].strip()
                if _is_bold(l):
                    prev_item_line = None
                    if (m := MEMBER_RE.match(text)) and (col_x is None or abs(l["x0"] - col_x) < 3):
                        member = {"name": m["name"].strip(), "party": m["party"].strip(), "seat": m["seat"].strip()}
                        category = None
                    elif (m := CATEGORY_RE.match(text)) and member:
                        if category_code(m["label"]):
                            category = (int(m["num"]), m["label"].strip())
                        else:
                            member = category = None  # reached the appendix
                    elif member and not MEMBER_RE.match(text):
                        member = category = None  # e.g. "Appendix B" heading
                    continue
                if not (member and category and item_x is not None) or abs(l["x0"] - item_x) > 3:
                    continue  # running heads, page numbers, footnotes
                if text == "*" or text.startswith("* "):
                    continue
                first_word_w = 0.0
                chars = l["chars"]
                for c in chars:
                    if c["text"] == " ":
                        break
                    first_word_w = c["x1"] - chars[0]["x0"]
                wrapped = (prev_item_line is not None
                           and prev_item_line["x1"] + 3.5 + first_word_w > right_edge - 1
                           and l["top"] - prev_item_line["bottom"] < 6)
                if wrapped and items:
                    items[-1]["raw_text"] += " " + text
                else:
                    items.append({"member": member, "category_num": category[0], "category_label": category[1],
                                  "raw_text": text, "page": pno})
                prev_item_line = l
    for it in items:
        it["category_code"] = category_code(it["category_label"])
        it["raw_text"] = it["raw_text"].replace(" *", "*")
        it["below_market_rate"] = it["raw_text"].endswith("*")
        it["counterparty"], it["activity"] = split_counterparty(it["category_code"], it["raw_text"].rstrip("*"))
    return year, items


TRUST_ROLE = re.compile(r"\s*\((?:trustee|beneficiary|trustee and beneficiary|beneficiary and trustee)\)$")


def split_counterparty(code: str, text: str) -> tuple[str | None, str | None]:
    """Who is on the other side of this interest, and what is it?"""
    parts = DASH_SPLIT.split(text)
    if code == "overseas_travel":
        # "Taiwan – delegation. Contributor to travel and accommodation: Taipei Economic and Cultural Office."
        m = re.search(r"Contributors? to [^:]*:\s*(.+?)\.?$", text)
        return (m.group(1).strip() if m else None), text.split(". Contributor")[0]
    if code in ("gifts", "investment_schemes") or (code == "retirement_schemes" and len(parts) > 1):
        # "All Blacks tickets (x2) – Suncorp New Zealand Insurance"; "Growth Fund – Simplicity"
        return (parts[-1].strip() if len(parts) > 1 else None), " – ".join(parts[:-1]) or text
    if code == "payments_for_activities":
        if len(parts) > 1:
            return parts[-1].strip(), " – ".join(parts[:-1])
        m = re.search(r"\bfrom (.+?)(?: for |$)", text)
        return (m.group(1).strip() if m else None), text
    if code == "real_property":
        m = re.search(r"owned by ([^)]+)\)", text)
        return (m.group(1).strip() if m else None), text
    first = TRUST_ROLE.sub("", parts[0]).strip()
    return first, (" – ".join(parts[1:]) or None)


def run(load: bool = False) -> None:
    config.WORK_DIR.mkdir(parents=True, exist_ok=True)
    out_path = config.WORK_DIR / "register.jsonl"
    parsed = []
    seen_years = set()
    for path, meta in iter_raw(SOURCE_ID):
        year, items = extract(path)
        dup = year in seen_years
        seen_years.add(year)
        members = {i["member"]["name"] for i in items}
        print(f"  {year}: {len(members)} members, {len(items)} items  {meta.get('original_name')}"
              + ("  (duplicate year — skipped)" if dup else ""))
        if not dup:
            parsed.append({"sha256": meta["sha256"], "year": year, "items": items})
    with out_path.open("w") as out:
        for rec in parsed:
            for it in rec["items"]:
                out.write(json.dumps({"year": rec["year"], **it}, ensure_ascii=False) + "\n")
    print(f"wrote {out_path}")
    if load:
        _load(parsed)


def _load(parsed: list[dict]) -> None:
    with transaction() as conn:
        res = Resolver(conn)
        totals = Counter()
        for rec in parsed:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM source_documents WHERE sha256=%s", (rec["sha256"],))
                doc_id = cur.fetchone()["id"]
                cur.execute("DELETE FROM interest_declarations WHERE source_document_id=%s", (doc_id,))
            people: dict[str, int] = {}
            for it in rec["items"]:
                name = it["member"]["name"]
                if name not in people:
                    people[name] = res.person(name, context=f"pecuniary register {rec['year']}: "
                                                            f"{it['member']['party']}, {it['member']['seat']}", priority=3)
                org_id = None
                if (it["category_code"] in ORG_CATEGORIES and it["counterparty"] and len(it["counterparty"]) > 2
                        and not NOT_AN_ORG.match(it["counterparty"]) and fold(it["counterparty"]) != fold(name)):
                    org_id = res.organization(it["counterparty"], context=f"register {rec['year']} {name}")
                    totals["org_links"] += 1
                with conn.cursor() as cur:
                    cur.execute(
                        """INSERT INTO interest_declarations
                           (person_id, register_year, category_code, category_label, raw_text, counterparty_name,
                            organization_id, activity, source_document_id, source_page, extraction_method, confidence)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pdf-layout',%s)""",
                        (people[name], rec["year"], it["category_code"], it["category_label"][:255], it["raw_text"],
                         (it["counterparty"] or "")[:512] or None, org_id, (it["activity"] or "")[:512] or None,
                         doc_id, it["page"], 0.9),
                    )
                totals["items"] += 1
            with conn.cursor() as cur:
                cur.execute("UPDATE source_documents SET parse_status='parsed', period_end=%s WHERE id=%s",
                            (f"{rec['year']}-01-31", doc_id))
            totals["members"] += len(people)
        print(f"loaded {dict(totals)}")
