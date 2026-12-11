"""Name normalisation shared by every matcher."""
from __future__ import annotations

import re
import unicodedata

HONORIFICS = {"hon", "rt", "right", "dr", "mr", "mrs", "ms", "miss", "sir", "dame", "prof", "professor", "kc", "qc", "mp"}
ORG_SUFFIXES = r"\b(limited|ltd|incorporated|inc|nz|new zealand|holdings|group|co|company|trust|the)\b"
LAST_NAME_PARTICLES = {"van", "von", "de", "du", "der", "da", "di", "le", "la", "te", "o"}

# Canonical party names in the parties table for the parties with seats.
PARTY_CANON = {
    "national": "National Party", "new zealand national party": "National Party", "national party": "National Party",
    "act": "ACT New Zealand", "act new zealand": "ACT New Zealand",
    "labour": "Labour Party", "labour party": "Labour Party", "new zealand labour party": "Labour Party",
    "green": "Green Party", "greens": "Green Party", "green party": "Green Party",
    "green party of aotearoa new zealand": "Green Party",
    "new zealand first": "New Zealand First Party", "nz first": "New Zealand First Party",
    "new zealand first party": "New Zealand First Party",
    "te pati maori": "Te Pāti Māori", "maori party": "Te Pāti Māori", "te pāti māori": "Te Pāti Māori",
    "independent": "Independent",
}


def fold(s: str) -> str:
    """Lowercase, strip macrons/accents and punctuation, collapse spaces."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z0-9\s-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def canon_party(name: str) -> str | None:
    key = re.sub(r"\s*\(\d+\)\s*$", "", name or "")
    return PARTY_CANON.get(fold(key))


def split_person(full: str) -> tuple[str, str]:
    """'Hon Dr Shane Reti' -> ('Shane', 'Reti'); keeps particles with the surname."""
    toks = [t for t in re.sub(r"[,()]", " ", full).split() if fold(t) not in HONORIFICS]
    if not toks:
        return "", ""
    if len(toks) == 1:
        return "", toks[0]
    i = len(toks) - 1
    while i > 1 and fold(toks[i - 1]) in LAST_NAME_PARTICLES:
        i -= 1
    return " ".join(toks[:i]), " ".join(toks[i:])


def norm_org(name: str) -> str:
    s = fold(name)
    s = re.sub(ORG_SUFFIXES, " ", s)
    return re.sub(r"\s+", " ", s).strip()
