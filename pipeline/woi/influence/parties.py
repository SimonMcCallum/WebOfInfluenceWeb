"""One id per party. The parties table holds several spellings of the same party
("ACT", "ACT New Zealand"); derived tables use the id of the canonical one."""
from __future__ import annotations

from ..names import fold

ALIASES = {
    "National Party": ["national", "new zealand national party"],
    "Labour Party": ["labour", "new zealand labour party"],
    "Green Party": ["greens", "green", "green party of aotearoa new zealand"],
    "ACT New Zealand": ["act", "act party"],
    "New Zealand First Party": ["nz first", "new zealand first"],
    "Te Pāti Māori": ["maori party", "te patimaori"],
    "The Opportunities Party (TOP)": ["the opportunities party", "opportunity", "the opportunity party", "opportunity party", "top"],
    "New Conservative": ["new conservatives"],
    "Conservative Party": ["conservative", "conservative party nz"],
    "Aotearoa Legalise Cannabis Party": ["aoteroa legalise cannabis party", "legalise cannabis"],
    "MANA Movement": ["mana"],
    "NZ Outdoors & Freedom Party": ["nz outdoors party", "outdoors", "outdoors freedom", "outdoors freedom party", "new zealand outdoors freedom party"],
    "New Zealand Loyal": ["nz loyal"],
    "Vision New Zealand": ["vision nz"],
    "Animal Justice Party": ["animal justice"],
    "Alliance Party": ["alliance", "the alliance"],
    "Te Tai Tokerau Party": ["te tai tokerau"],
    "Money Free Party": ["money free party nz"],
    "Progressive Aotearoa New Zealand": ["progressive aotearoa"],
}
_CANON = {fold(a): canon for canon, names in ALIASES.items() for a in [canon, *names]}


def canonical(name: str) -> str:
    return _CANON.get(fold(name), name)


class PartyIndex:
    def __init__(self, conn):
        self.conn = conn
        with conn.cursor() as cur:
            cur.execute("SELECT id, name FROM parties ORDER BY id")
            rows = cur.fetchall()
        self.by_name: dict[str, int] = {}
        for r in rows:
            self.by_name.setdefault(fold(r["name"]), r["id"])
        self.canon_id = {r["id"]: self.by_name.get(fold(canonical(r["name"])), r["id"]) for r in rows}

    def get(self, name: str, *, create: bool = False) -> int | None:
        key = fold(canonical(name))
        if key not in self.by_name and create:
            with self.conn.cursor() as cur:
                cur.execute("INSERT INTO parties (name) VALUES (%s)", (canonical(name),))
                self.by_name[key] = self.canon_id[cur.lastrowid] = cur.lastrowid
        return self.by_name.get(key)

    def of(self, party_id: int | None) -> int | None:
        return self.canon_id.get(party_id, party_id)
