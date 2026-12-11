"""Parse proactively released ministerial diary PDFs into meetings.

Nearly every minister uses the Cabinet Office template: a ruled table with
Date | Schedule Time | Meeting | Location | With | Portfolio. pdfplumber reads
the ruled cells; header rows are dropped, empty spacer columns (some offices
merge cells) are squeezed out, and rows with no date are continuations of the
row above.

Who the diary belongs to comes from, in order: the title line ("Diary Summary
- Hon Mark Mitchell"), the file name ("Hon_Chris_Bishop_-_..."), the link text
or release page recorded by the collector, and finally the portfolio column
matched against ministerial_roles (flagged for human review).

`--load` writes meetings, events (for the existing UI) and meeting_participants.
Participants are split out of the With/Meeting text; generic entries
("Officials", "Cabinet Ministers") are dropped, the rest are resolved to
people/organisations with review tasks for anything fuzzy.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime

import pdfplumber

from .. import config
from ..db import transaction
from ..names import fold
from ..resolve import Resolver
from ..store import iter_raw

SOURCE_ID = "ministerial_diaries"
HEADER_WORDS = {"date", "schedule time", "time", "meeting", "location", "with", "with or attending", "portfolio",
                "attendees", "purpose", "type"}
DATE_RE = re.compile(r"^\s*(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})")
TIME_RE = re.compile(r"(\d{1,2})[:.](\d{2})\s*([AaPp]\.?[Mm]\.?)?")
TYPE_RE = re.compile(r"^\s*((?i:MEET(?:ING)?|MEDIA|ATTEND|OFFICIALS|EVENT|CALL|SPEECH|VISIT|TRAVEL|INTERVIEW|"
                     r"VIDEO ?CONFERENCE|PHONE CALL|BRIEFING|INTERNAL|ENGAGEMENT))(?:\s*[:\-–]\s*|\s+(?=[A-Z0-9]))")
NAME_IN_TITLE = re.compile(r"(?:Hon\.?|Rt Hon|Honourable)\s+([A-ZĀĒĪŌŪ][\w'’\-]+(?:\s+(?:van|de|der|te|[A-ZĀĒĪŌŪ][\w'’\-]+)){1,3})")
GENERIC = re.compile(
    r"^(officials?|.*\bofficials|cabinet( ministers| committee( members)?)?|ministers?|attendees|invited attendees|"
    r"event attendees|guests|mps|members|staff|private secretar(y|ies)|press secretary|ministerial|various|"
    r"multi minister meeting|committee members|public|members of the public|n/?a|tbc|all|internal|"
    r"office staff|ministerial staff|caucus|.*\bstaff|advis[eo]rs?|committee|chair(person)?|host|president|"
    r"psecs?|ps|dps|press sec|secretar(y|iat)|ce|ceo|chief executive|director|manager|group manager|"
    r"executive council|exercutive council|deputy|panel|board members|stakeholders|sector|sector leaders|"
    r"minister( of| for)? .*|associate minister.*|prime minister|deputy prime minister|hon \w+|mayor|"
    r"constituents?|residents|community|community members|students|farmers|business(es)?|leaders|"
    r"media|journalists?|reporter|speaker|governor-general|ambassador|high commissioner)$", re.I)
ORG_HINT = re.compile(
    r"\b(ltd|limited|inc|incorporated|association|assn|council|federation|group|bank|ministry|department|"
    r"union|trust|society|board|commission|authority|company|corporation|corp|institute|foundation|agency|"
    r"partners|nz|new zealand|aotearoa|university|college|school|hospital|chamber|club|network|alliance|"
    r"party|iwi|rūnanga|runanga|hapū|forum|services|industries|international|holdings|energy|power|"
    r"airport|port|federated|fonterra|police|treasury|embassy|high commission|consulate|office|team)\b", re.I)


# ── PDF → rows ───────────────────────────────────────────────────────────────
def _clean(cell) -> str:
    return re.sub(r"\s+", " ", (cell or "").replace("\n", " ")).strip()


def _squeeze(row: list) -> list[str]:
    return [_clean(c) for c in row if c is not None and _clean(c) != ""] if any(row) else []


def _parse_date(s: str) -> date | None:
    m = DATE_RE.match(s or "")
    if not m:
        return None
    d, mth, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    y = y + 2000 if y < 100 else y
    try:
        return date(y, mth, d)
    except ValueError:
        return None


def _parse_times(s: str) -> tuple[str | None, str | None]:
    found = TIME_RE.findall(s or "")
    out = []
    for h, mi, ap in found[:2]:
        h, mi = int(h), int(mi)
        ap = (ap or "").lower().replace(".", "")
        if ap == "pm" and h < 12:
            h += 12
        if ap == "am" and h == 12:
            h = 0
        if 0 <= h < 24 and 0 <= mi < 60:
            out.append(f"{h:02d}:{mi:02d}:00")
    # "1:00 - 2:00 PM": apply the trailing PM to the start time too
    if len(out) == 2 and not found[0][2] and found[1][2] and out[0] < "12:00" and out[1] >= "12:00":
        sh = int(out[0][:2])
        if sh + 12 <= int(out[1][:2]):
            out[0] = f"{sh + 12:02d}{out[0][2:]}"
    return (out[0] if out else None, out[1] if len(out) > 1 else None)


def extract_rows(path) -> tuple[list[dict], str]:
    rows: list[dict] = []
    with pdfplumber.open(path) as pdf:
        first_text = pdf.pages[0].extract_text() or ""
        for pno, page in enumerate(pdf.pages, 1):
            for table in page.extract_tables():
                for raw in table:
                    cells = _squeeze(raw)
                    if not cells:
                        continue
                    if all(fold(c) in HEADER_WORDS for c in cells):
                        continue
                    d = _parse_date(cells[0])
                    if d is None and rows and rows[-1]["page"] == pno:
                        # continuation of the previous row's cells
                        prev = rows[-1]["cells"]
                        for i, c in enumerate(cells[: len(prev)]):
                            prev[-len(cells) + i] = f"{prev[-len(cells) + i]} {c}".strip()
                        continue
                    if d is None:
                        continue
                    rows.append({"date": d, "cells": cells, "page": pno})
    out = []
    for r in rows:
        c = r["cells"] + [""] * (6 - len(r["cells"]))
        if len(r["cells"]) >= 6:
            date_s, time_s, meeting, location, with_, portfolio = c[0], c[1], c[2], c[3], " ".join(c[4:-1]), c[-1]
        else:  # 5 columns: no location (rare) — keep order date,time,meeting,with,portfolio
            date_s, time_s, meeting, with_, portfolio, location = c[0], c[1], c[2], c[3], c[4], ""
        start, end = _parse_times(time_s)
        mtype = TYPE_RE.match(meeting)
        out.append({
            "date": r["date"].isoformat(), "schedule_time": time_s, "start_time": start, "end_time": end,
            "type": mtype.group(1).upper() if mtype else None,
            "title": TYPE_RE.sub("", meeting).strip() or meeting, "raw_meeting": meeting,
            "location": location, "with": with_, "portfolio": portfolio, "page": r["page"],
        })
    return out, first_text


# ── whose diary is it? ──────────────────────────────────────────────────────
def minister_name(meta: dict, first_text: str) -> tuple[str | None, str]:
    head = "\n".join(first_text.splitlines()[:3])
    for text, how in ((head, "title"), (meta.get("original_name", "").replace("_", " "), "filename"),
                      (meta.get("link_text") or "", "link_text"), (meta.get("title") or "", "meta_title")):
        m = NAME_IN_TITLE.search(text)
        if m:
            name = re.sub(r"\s+(KC|MP|Ministerial|Proactive|Diary|Minister).*$", "", m.group(1)).strip()
            return name, how
    return None, "unknown"


def guess_by_filename(conn, *texts: str) -> int | None:
    """'Reti_-_Ministerial_Diary…', 'Under_Secretary_Jenny_Marcroft…', 'Prime_Minister_…' → person id.

    Uses only MPs in the current Parliament, and only a surname that is unique
    among them (two Peters, two Willises → no guess)."""
    hay = fold(" ".join(t.replace("_", " ").replace("-", " ") for t in texts if t))
    with conn.cursor() as cur:
        if "prime minister" in hay:
            cur.execute("SELECT person_id FROM ministerial_roles WHERE role_title='Prime Minister' LIMIT 1")
            row = cur.fetchone()
            if row:
                return row["person_id"]
        cur.execute("""SELECT p.id, p.last_name FROM parliament_memberships pm JOIN people p ON p.id = pm.person_id
                       WHERE pm.parliament_no = 54 AND pm.end_date IS NULL""")
        mps = cur.fetchall()
    by_surname = Counter(fold(m["last_name"]) for m in mps)
    words = set(hay.split())
    hits = [m["id"] for m in mps if by_surname[fold(m["last_name"])] == 1
            and all(w in words for w in fold(m["last_name"]).split())]
    return hits[0] if len(hits) == 1 else None


def guess_by_portfolio(conn, portfolios: Counter) -> tuple[int | None, float]:
    with conn.cursor() as cur:
        cur.execute("SELECT person_id, portfolio FROM ministerial_roles")
        roles = cur.fetchall()
    by_person: dict[int, set] = {}
    for r in roles:
        by_person.setdefault(r["person_id"], set()).add(fold(r["portfolio"]))
    seen = {fold(p) for p in portfolios if p and fold(p) not in {"all", "ministerial", "general"}}
    if not seen:
        return None, 0.0
    scores = {pid: len(seen & ps) / len(seen) for pid, ps in by_person.items()}
    best = sorted(scores.items(), key=lambda kv: -kv[1])[:2]
    if best and best[0][1] > 0 and (len(best) == 1 or best[0][1] > best[1][1]):
        return best[0][0], best[0][1]
    return None, 0.0


# ── participants ────────────────────────────────────────────────────────────
def split_participants(with_text: str) -> list[str]:
    parts = re.split(r";|,|\band\b(?![^()]*\))|\n", with_text or "")
    out = []
    for p in parts:
        p = p.strip(" .-–()")
        # "Ministry for Women officials" -> the ministry; "Officials" alone is dropped
        p = re.sub(r"\s+(officials?|representatives?|staff|team|members|delegation)$", "", p, flags=re.I).strip()
        if len(p) < 3 or GENERIC.match(p) or fold(p) in _portfolio_words():
            continue
        out.append(p)
    return out


_PORTFOLIOS: set[str] = set()


def _portfolio_words() -> set[str]:
    """Portfolio names ('Seniors', 'Health') appear in With columns as labels, not attendees."""
    return _PORTFOLIOS


def classify(name: str) -> str:
    if ORG_HINT.search(name) or name.isupper() and len(name) <= 8:
        return "organization"
    toks = name.replace("Hon ", "").split()
    if len(toks) == 1:
        # Acronyms and brand-like tokens ("MBIE", "DairyNZ", "Fonterra") are organisations;
        # plain words ("Seniors", "Wellington") are portfolios or places, left unclassified.
        t = toks[0]
        if re.fullmatch(r"[A-Z][A-Z&]{1,7}", t) or re.search(r"[a-z][A-Z]|NZ$", t):
            return "organization"
        return "unknown"
    if 2 <= len(toks) <= 4 and all(t[:1].isupper() for t in toks):
        return "person"
    return "unknown"


# ── runner ──────────────────────────────────────────────────────────────────
def run(load: bool = False) -> None:
    config.WORK_DIR.mkdir(parents=True, exist_ok=True)
    out_path = config.WORK_DIR / "diaries.jsonl"
    docs = list(iter_raw(SOURCE_ID))
    print(f"{len(docs)} diary document(s) in raw store")
    parsed = []
    with out_path.open("w") as out:
        for path, meta in docs:
            if path.suffix.lower() != ".pdf":
                continue
            try:
                rows, first_text = extract_rows(path)
            except Exception as e:
                print(f"  !! {meta.get('original_name')}: {e}")
                continue
            name, how = minister_name(meta, first_text)
            rec = {"sha256": meta["sha256"], "file": meta.get("original_name"), "url": meta.get("url"),
                   "minister": name, "minister_from": how, "rows": rows}
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            parsed.append(rec)
            print(f"  {len(rows):4} rows  {name or '??':24} ({how:9}) {meta.get('original_name', '')[:60]}")
    print(f"wrote {out_path}")
    if load:
        _load(parsed)


def _load(parsed: list[dict]) -> None:
    with transaction() as conn:
        res = Resolver(conn)
        totals = Counter()
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT portfolio FROM ministerial_roles")
            _PORTFOLIOS.update(fold(r["portfolio"]) for r in cur.fetchall())
        for rec in parsed:
            with conn.cursor() as cur:
                cur.execute("SELECT id, parse_status FROM source_documents WHERE sha256=%s", (rec["sha256"],))
                doc = cur.fetchone()
            if not doc:
                continue
            doc_id = doc["id"]
            minister_id = None
            if rec["minister"]:
                minister_id = res.person(rec["minister"], create=False, context=f"diary {rec['file']}")
                confidence = 1.0
            if minister_id is None:
                minister_id = guess_by_filename(conn, rec["file"] or "", rec.get("url") or "")
                confidence = 0.9
            if minister_id is None:
                minister_id, confidence = guess_by_portfolio(conn, Counter(r["portfolio"] for r in rec["rows"]))
            if minister_id is None:
                res.review("extraction", "source_documents", doc_id, f"Whose diary is '{rec['file']}'?",
                           {"file": rec["file"], "url": rec["url"],
                            "portfolios": Counter(r["portfolio"] for r in rec["rows"]).most_common(6)},
                           {"action": "set_minister"}, 2)
                totals["unassigned_docs"] += 1
                continue
            if confidence < 1.0:
                res.review("extraction", "source_documents", doc_id,
                           f"Diary '{rec['file']}' assigned to person #{minister_id} by portfolio match",
                           {"file": rec["file"], "url": rec["url"], "score": round(confidence, 2)},
                           {"action": "confirm_minister", "person_id": minister_id}, 2)
            with conn.cursor() as cur:
                # Re-parsing a document replaces what it produced before.
                cur.execute("DELETE FROM events WHERE meeting_id IN (SELECT id FROM meetings WHERE source_document_id=%s)", (doc_id,))
                cur.execute("DELETE FROM meetings WHERE source_document_id=%s", (doc_id,))
                for r in rec["rows"]:
                    # The same diary is often archived twice ("…_0.pdf"); keep the first copy.
                    cur.execute(
                        """SELECT 1 FROM meetings WHERE minister_person_id=%s AND date=%s AND start_time <=> %s
                           AND title=%s AND (source_document_id IS NULL OR source_document_id <> %s) LIMIT 1""",
                        (minister_id, r["date"], r["start_time"], r["title"][:255], doc_id),
                    )
                    if cur.fetchone():
                        totals["duplicates_skipped"] += 1
                        continue
                    cur.execute(
                        """INSERT INTO meetings (date, start_time, end_time, location, type, portfolio, title,
                               minister_person_id, with_text, Schedule_Time, source_document_id, source_page)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (r["date"], r["start_time"], r["end_time"], r["location"][:255] or None, r["type"],
                         r["portfolio"][:255] or None, r["title"][:255], minister_id, r["with"] or None,
                         r["schedule_time"], doc_id, r["page"]),
                    )
                    mid = cur.lastrowid
                    cur.execute(
                        """INSERT INTO events (meeting_id, title, date, start_time, end_time, location, source, attendees_text)
                           VALUES (%s,%s,%s,%s,%s,%s,'ministerial_diary',%s)""",
                        (mid, r["title"][:255], r["date"], r["start_time"], r["end_time"],
                         r["location"][:255] or None, r["with"] or None),
                    )
                    totals["meetings"] += 1
                    for p in split_participants(r["with"]):
                        kind = classify(p)
                        pid = oid = None
                        if kind == "person":
                            pid = res.person(p, create=False)
                        elif kind == "organization":
                            oid = res.organization(p, create=True, context=f"diary meeting #{mid}")
                        cur.execute(
                            """INSERT INTO meeting_participants (meeting_id, raw_name, person_id, organization_id,
                                   participant_role, match_method, match_confidence)
                               VALUES (%s,%s,%s,%s,'attendee',%s,%s)""",
                            (mid, p[:512], pid, oid, f"heuristic:{kind}", 0.6 if (pid or oid) else None),
                        )
                        totals["participants"] += 1
                        totals["resolved"] += bool(pid or oid)
                cur.execute("UPDATE source_documents SET parse_status='parsed', period_start=%s, period_end=%s WHERE id=%s",
                            (min((r["date"] for r in rec["rows"]), default=None),
                             max((r["date"] for r in rec["rows"]), default=None), doc_id))
        print(f"loaded {dict(totals)}")
