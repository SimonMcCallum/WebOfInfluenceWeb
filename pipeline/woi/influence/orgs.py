"""Find and categorise organisations named in ministerial diaries and donor lists.

Diaries usually name the organisation in the meeting title ("Federated
Farmers") and the people in the attendee column, so both are read. Two passes:

1. curated: every name in organisations.yaml found anywhere in the text.
2. pattern: if nothing curated was found, each segment of the title that ends
   or contains an organisation word ("... Association", "... Limited").

Anything else is left out and reported by `woi influence build`, so a wrong
guess never becomes an organisation in the database.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import yaml

from ..names import fold

GAZETTEER = Path(__file__).with_name("organisations.yaml")
NOT_EXTERNAL = {"local_government", "state_owned", "party_unit"}


class Org(NamedTuple):
    name: str
    category: str
    basis: str  # curated | pattern


def strip_marks(s: str) -> str:
    """Remove macrons and curly quotes but keep case, so 'Vector' stays distinct from 'vector'."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.replace("’", "'").replace("‐", "-").replace("‑", "-")


def name_key(name: str) -> str:
    """Identity key. Drops only legal suffixes: 'Stats NZ' and 'Stats Limited' must stay apart."""
    s = fold(strip_marks(name).replace("'", ""))
    s = re.sub(r"^the ", "", s)
    s = re.sub(r"\b(limited|ltd|incorporated|inc)\b", " ", s)
    return re.sub(r"[\s-]+", " ", s).strip()


@lru_cache(maxsize=1)
def _gazetteer() -> tuple[list[tuple[re.Pattern, Org]], re.Pattern]:
    data = yaml.safe_load(GAZETTEER.read_text(encoding="utf-8"))
    rules, skip = [], []
    for category, entries in data.items():
        for entry in entries:
            names = [n.strip() for n in str(entry).split(" | ")]
            for alias in names:
                a = strip_marks(alias)
                exact_case = " " not in a or len(a) <= 6
                rx = re.compile(r"(?<!\w)" + re.escape(a) + r"(?!\w)", 0 if exact_case else re.I)
                if category == "not_external":
                    skip.append(rx.pattern)
                else:
                    rules.append((len(a), rx, Org(names[0], category, "curated")))
    rules.sort(key=lambda r: -r[0])  # longest alias first
    return [(rx, org) for _, rx, org in rules], re.compile("|".join(skip), re.I)


def gazetteer_names() -> list[tuple[str, str]]:
    """(alias, canonical name) for every curated outside or public body."""
    data = yaml.safe_load(GAZETTEER.read_text(encoding="utf-8"))
    entries = [str(e).split(" | ") for c, es in data.items() if c != "not_external" for e in es]
    return [(alias.strip(), names[0].strip()) for names in entries for alias in names]


def find_curated(text: str) -> list[Org]:
    rules, skip = _gazetteer()
    s = skip.sub(" ", strip_marks(text))
    found: list[Org] = []
    for rx, org in rules:
        if rx.search(s):
            if org not in found:
                found.append(org)
            s = rx.sub(" \x00 ", s)  # consumed, so "Business NZ" is not also "NZ ..."
    return found


# ── pattern pass ────────────────────────────────────────────────────────────
PREFIX = re.compile(
    r"^\W*(?:(?:attend|speak|speech|address|keynote\s+\w+|host|open|meet|meeting|meets|zoom|teams|video|phone\s*call|phone|call|calls|"
    r"lunch|dinner|breakfast|visit|site visit|remarks|panel|webinar|catch[- ]?up|morning tea|function|reception|roundtable|"
    r"bilateral|receive|and|with|to|at|the|from|by|on behalf of|representatives|members|of)\b[\s:/&-]*)+", re.I)
ROLE = (r"(?:acting |deputy |vice |co-?|interim |former |national |board |independent |group )*"
        r"(?:chief executive(?: officer)?|chief\s+\w+\s+officer|ceo|ce|cfo|coo|chair(?:man|person|s)?|president|vice-president|"
        r"managing director|executive director|director|general manager|head of [\w ]+|manager|board|executive|management|"
        r"representatives?|members?|staff|team|leadership(?: team)?|trustees?|delegation|founders?|co-?founders?)")
ROLE_TAIL = re.compile(rf"(?:[\s,&+-]|and)*\b{ROLE}(?:\s+and\s+{ROLE})*\W*$", re.I)
ROLE_HEAD = re.compile(rf"^\W*{ROLE}(?:\s+(?:and|&)\s+{ROLE})*(?:\s*[,-]\s*|\s+(?:of|at|from|for)\s+(?:the\s+)?|\s+)(?=\S)", re.I)

# Public sector, Parliament, media, diplomacy, ceremonies and generic groups.
INTERNAL = re.compile(
    r"\b(?:minist(?:er|ers|ry|erial|ries)|officials?|cabinet|caucus|parliament\w*|select committee|committee|commission(?:er|ers)?|department|"
    r"govt|government|crown|treasury|mbie|dia|mpi|mfe|mfat|mot|moh|moe|msd|dpmc|pmo|pag|hud|nzta|waka kotahi|linz|acc|fenz|nema|eeca|epa|fma|rbnz|"
    r"reserve bank|worksafe|pharmac|police|corrections|customs|defence|navy|army|air force|court|courts|judge|justice|ombudsman|authority|agency|regulator|"
    r"energy efficiency|officals?|professor|heads? of mission|deputy chief of mission|vote|visits?|group captain|steering group|"
    r"economic co-operation and development|school|mihi whakatau|prize giving|screening|stakeholder|"
    r"oranga|kainga ora|health nz|te whatu ora|te puni|te arawhiti|aka whai ora|stats nz|statistics|inland revenue|\bird\b|secretary|secretaries|"
    r"ambassador|embassy|high commission\w*|consul\w*|bilateral|european union|united nations|prime|president of|state of the nation|"
    r"interviews?|media|radio|rnz|tvnz|newstalk|newshub|herald|stuff|podcast|journalists?|press|"
    r"mps?|hons?|mayor\w*|party|labour|national party|act|greens?|nz first|te pati|"
    r"hearing|estimates|annual review|announcement|ceremony|anniversary|awards?|festival|parade|service|games?|cricket|rugby|cup|match|concert|"
    r"reference group|working group|advisory group|stakeholder group|governance group|assurance group|leaders group|focus group|"
    r"stakeholders?|attendees|guests|various|local|roundtable|round table|workshop|symposium|summit|conference|expo|"
    r"schools?|college|kura|kindergarten|students?|royal commission|inquiry|withheld|redacted|survivors?)\b", re.I)

HINTS: list[tuple[str, re.Pattern]] = [
    ("union", re.compile(r"\b(?:workers'? union|trade unions?|employees'? association|teachers'? association)\b", re.I)),
    ("iwi_or_maori_organisation", re.compile(r"\b(?:iwi|hapu|te runanga|runanga|ngati|ngai|maori trust|tainui|raukawa|tuhoe)\b", re.I)),
    ("education_or_research", re.compile(r"\b(?:university|polytechnic|institute of technology|wananga)\b", re.I)),
    ("local_government", re.compile(r"\b(?:(?:district|city|regional) council)\b", re.I)),
    ("industry_body", re.compile(r"\b(?:association|assoc|assn|federation|chamber of commerce|business chamber|growers|guild|industry council|"
                                 r"institute of|business network|business forum)\b", re.I)),
    ("ngo_or_charity", re.compile(r"\b(?:trust|foundation|charitable|society|mission|hospice|refuge)\b", re.I)),
    ("business", re.compile(r"\b(?:ltd|limited|group|holdings|capital|partners|energy|bank|banking|airlines?|airport|port|insurance|"
                            r"pharmaceuticals?|construction|developments?|propert(?:y|ies)|farms|motors|foods?|brewer(?:y|ies)|ventures|"
                            r"solutions|technolog(?:y|ies)|systems|consulting|investments?|finance|logistics|transport|healthcare|"
                            r"medical|mining|minerals|petroleum|telecom|wines?|winery|seafoods?|forestry|timber|steel|industries|law)\b", re.I)),
]


# "Wellington Chamber of Commerce Business Breakfast" -> "Wellington Chamber of Commerce"
EVENT_TAIL = re.compile(r"(?:\s+(?:annual|national|gala|christmas|business|networking|breakfast|lunch|luncheon|dinner|event|meeting|members'?|"
                        r"general|agm|seminar|webinar|delegation|discussion|pre-?brief|pre-budget|end of year|executive|tour|reception|hui))+$", re.I)
# Words that make a topic ("Innovation and Technology", "Maori Development") rather than a name.
TOPIC_WORDS = set("""innovation technology technologies science investment investments development developments maori social economic
    infrastructure business housing finance sustainable health employment energy transport property securities capital markets commercial
    performance food and the of for resilient systems long term plan civil construction creative industries forestry regional services
    safety trust climate community private public sector major small primary early childhood planning education training association
    associate space medical centre exhibition resources resource management research environment market law international airport port
    mission control refuge organisations companies company holdings group workforce council councils talent pillar developing experience
    security iwi leaders forum data chamber commerce university bank banks insurance foundation society hospice""".split())


def is_topic(name: str) -> bool:
    return all(w in TOPIC_WORDS for w in re.findall(r"[a-z]+", fold(strip_marks(name))))


def clean_segment(seg: str) -> str:
    seg = PREFIX.sub("", re.sub(r"\([^)]*\)", " ", seg)).strip(" .,:;&+-–'\"")
    for _ in range(2):
        seg = ROLE_HEAD.sub("", seg)
        seg = ROLE_TAIL.sub("", seg).strip(" .,:;&+-–'\"")
        seg = EVENT_TAIL.sub("", seg).strip(" .,:;&+-–'\"")
    return re.sub(r"\s+", " ", seg)


def categorise(name: str) -> str | None:
    flat = strip_marks(name)
    for category, rx in HINTS:
        if rx.search(flat):
            return category
    return None


def find_pattern(text: str) -> list[Org]:
    out: list[Org] = []
    for seg in re.split(r"[,;|/()]|\s[-–‐+]\s|:\s|\s(?:re|regarding|hosted by|host)\s|\s&\s(?=[A-Z][\w']+ [A-Z][\w']+$)", text or ""):
        seg = clean_segment(seg)
        words = seg.split()
        if not 2 <= len(words) <= 9 or not seg[:1].isupper():
            continue
        if INTERNAL.search(strip_marks(seg)) or is_topic(seg):
            continue
        # Names are capitalised; "discussion on energy prices" is a topic.
        if sum(w[:1].isupper() or w.lower() in {"of", "and", "the", "for", "o", "&", "in"} for w in words) < len(words):
            continue
        category = categorise(seg)
        if category:
            out.append(Org(seg[:255], category, "pattern"))
    return out


def find_orgs(title: str, with_text: str = "") -> list[Org]:
    """Organisations named in one diary entry, most reliable method first."""
    found = find_curated(f"{title} ; {with_text}")
    if found:
        return found
    seen, out = set(), []
    for org in find_pattern(title) + find_pattern(with_text):
        if name_key(org.name) not in seen:
            seen.add(name_key(org.name))
            out.append(org)
    return out


EVENT_TYPES = {"ATTEND", "EVENT", "SPEECH", "VISIT", "ATTEND & SPEECH"}
SKIP_TYPES = {"MEDIA", "INTERVIEW", "OFFICIALS", "CABINET COMMITTEE"}
EVENT_TITLE = re.compile(r"\b(?:speak|speech|attend|address|keynote|visit|open|opening|launch|function|reception|anniversary|agm|conference|summit|"
                         r"lunch(?:eon)?|breakfast|dinner|cocktail|awards?|webinar|panel|tour|celebration|gala|forum|symposium)\b", re.I)
MEDIA_TITLE = re.compile(r"^\W*(?:iv|interview|media|pre-?record)\b", re.I)


def contact_kind(mtype: str | None, title: str) -> str | None:
    """'meeting', 'event', or None for media and internal entries."""
    t = (mtype or "").upper().strip()
    if t in SKIP_TYPES or MEDIA_TITLE.search(title or ""):
        return None
    return "event" if t in EVENT_TYPES or EVENT_TITLE.search(title or "") else "meeting"


# ── donors ──────────────────────────────────────────────────────────────────
STREET = r"(?:street|st|road|rd|avenue|ave|drive|dr|place|pl|lane|terrace|tce|crescent|cres|parade|highway|quay|way|close|court|esplanade)"
ORG_WORD = re.compile(r"\b(?:ltd|limited|trusts?|trustees?|inc|incorporated|company|co|holdings|group|society|union|party|association|club|"
                      r"committee|lec|estate|partners|partnership|properties|investments?|enterprises?|farms?|services|council|foundation|"
                      r"international|industries|developments?|construction|finance|capital|branch|electorate|motors|fisheries|transport|"
                      r"consult\w*|solutions|hotel|restaurant|church|chamber|corporation|corp|llp|fund|campaign)\b", re.I)
PARTY_UNIT = re.compile(r"\b(?:national party|labour party|nzlp|nz national|green party|act (?:new zealand|nz|party)|new zealand first|nz first|maori party|"
                        r"united ?future|mana (?:movement|party)|internet party|conservative party|lec|labour electorate|electorate committee|"
                        r"party|labour|nzlp\w*|nz ?labour\w*|mana [\w ]+|electorate (?:committee|holdings|office|account|donation|trust)|"
                        r"electorate house trust|[\w' ]+ electorate|democrats for social credit|national centre trust|norman kirk house trust|"
                        r"campaign (?:fund|account|committee))\b", re.I)


def clean_donor(name: str) -> str:
    """Drop an address the form parser left attached: 'Jane Example 12 Sample Parade' -> 'Jane Example'."""
    s = re.sub(r"\s+", " ", (name or "").replace("#", " & ")).strip()
    s = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", s)
    m = re.match(r"^(.*?[A-Za-z]{2}.*?)[ ,]+(?:PO Box|P\.?O\.?|Level|Unit|Flat|\d+[A-Za-z]?(?:[/-]\d+[A-Za-z]?)?)\b.*$", s, re.I)
    if m and len(m.group(1).split()) >= 2:
        s = m.group(1)
    return s.strip(" ,.-")


def has_address(name: str) -> bool:
    return bool(re.search(rf"\d|\b{STREET}\b\.?(?:\s|$)|\bpo box\b", name or "", re.I))


def classify_donor(name: str) -> tuple[str, str, str]:
    """(kind, category, basis) for a name from a donation return."""
    flat = strip_marks(name)
    if PARTY_UNIT.search(flat):
        return "organisation", "party_unit", "donor_return"
    curated = find_curated(name)
    if curated and (len(curated) == 1 and (curated[0].category == "union" or name_key(curated[0].name) == name_key(name))):
        return "organisation", curated[0].category, "curated"
    if ORG_WORD.search(flat):
        if re.search(r"\bestate\b", flat, re.I) and not re.search(r"\b(?:ltd|limited|real estate)\b", flat, re.I):
            return "individual", "estate", "donor_return"
        cat = categorise(name)
        if re.search(r"\b(?:ltd|limited)\b", flat, re.I) or cat is None:
            cat = "business" if not re.search(r"\b(?:trusts?|trustees?)\b", flat, re.I) else "trust"
        elif cat == "ngo_or_charity" and re.search(r"\btrusts?\b", flat, re.I):
            cat = "trust"  # mostly private trusts; not assumed charitable
        return "organisation", cat, "donor_return"
    return "individual", "individual", "donor_return"
