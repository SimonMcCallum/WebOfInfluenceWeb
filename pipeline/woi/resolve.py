"""Entity resolution: map names found in documents to people/organizations.

Rule: an exact (case/accent-insensitive) match is used directly; anything
fuzzier is used only when unambiguous, and always leaves a review_task so a
human confirms it. Unresolvable names create new rows plus a review task
listing near-misses, so duplicates can be merged later rather than silently.
"""
from __future__ import annotations

import json

from rapidfuzz import fuzz, process

from .names import fold, norm_org, split_person


class Resolver:
    def __init__(self, conn):
        self.conn = conn
        self._people = None
        self._orgs = None

    # ── people ────────────────────────────────────────────────────────────
    def _load_people(self):
        with self.conn.cursor() as cur:
            cur.execute("SELECT id, first_name, last_name, also_known_as FROM people")
            rows = cur.fetchall()
        self._people = []
        for r in rows:
            names = {fold(f"{r['first_name']} {r['last_name']}")}
            for aka in (r["also_known_as"] or "").split(","):
                if aka.strip():
                    names.add(fold(aka))
            self._people.append((r["id"], names, fold(r["last_name"]), fold(r["first_name"])))

    def person(self, full_name: str, *, create: bool = True, context: str = "", priority: int = 5) -> int | None:
        if self._people is None:
            self._load_people()
        first, last = split_person(full_name)
        key = fold(f"{first} {last}")
        exact = [pid for pid, names, _, _ in self._people if key in names]
        # Same surname, first name is a prefix either way ("David" vs "David Breen")
        f0 = fold(first).split(" ")[0] if first else ""
        near = [pid for pid, names, ln, fn in self._people
                if ln == fold(last) and f0 and fn.split(" ")[0] == f0 and pid not in exact]
        if exact:
            pid = min(exact)
            dupes = sorted(set(exact[1:] + near) - {pid})
            if dupes:
                self.review("entity_match", "people", pid, f"Possible duplicate people for '{full_name}'",
                            {"name": full_name, "context": context, "candidate_ids": [pid] + dupes},
                            {"action": "merge", "keep": pid, "merge": dupes}, priority)
            return pid
        if len(near) == 1:
            pid = near[0]
            self.review("entity_match", "people", pid, f"Fuzzy person match: '{full_name}' → #{pid}",
                        {"name": full_name, "context": context}, {"action": "confirm", "person_id": pid}, priority)
            return pid
        if not create:
            return None
        with self.conn.cursor() as cur:
            cur.execute("INSERT INTO people (first_name, last_name) VALUES (%s, %s)", (first, last))
            pid = cur.lastrowid
        self._people.append((pid, {key}, fold(last), fold(first)))
        if near:
            self.review("entity_match", "people", pid, f"New person '{full_name}' — maybe one of {near}?",
                        {"name": full_name, "context": context, "candidate_ids": near},
                        {"action": "merge_or_keep", "new_id": pid}, priority)
        return pid

    # ── organisations ─────────────────────────────────────────────────────
    def _load_orgs(self):
        with self.conn.cursor() as cur:
            cur.execute("SELECT id, name FROM organizations")
            orgs = {norm_org(r["name"]): r["id"] for r in cur.fetchall()}
            cur.execute("SELECT organization_id, normalized_alias FROM organization_aliases")
            for r in cur.fetchall():
                orgs.setdefault(r["normalized_alias"], r["organization_id"])
        self._orgs = orgs

    def organization(self, name: str, *, create: bool = True, context: str = "",
                     threshold: int = 92, priority: int = 5) -> int | None:
        if self._orgs is None:
            self._load_orgs()
        key = norm_org(name)
        if not key:
            return None
        if key in self._orgs:
            return self._orgs[key]
        best = process.extractOne(key, self._orgs.keys(), scorer=fuzz.token_sort_ratio) if self._orgs else None
        if best and best[1] >= threshold:
            oid = self._orgs[best[0]]
            self.review("entity_match", "organizations", oid, f"Fuzzy org match: '{name}' → '{best[0]}'",
                        {"name": name, "context": context, "score": best[1]},
                        {"action": "confirm_alias", "organization_id": oid, "alias": name}, priority)
            return oid
        if not create:
            return None
        with self.conn.cursor() as cur:
            # Upsert rather than SELECT-then-INSERT: a concurrent loader may have
            # committed this name after our snapshot began.
            cur.execute("""INSERT INTO organizations (name, normalized_name) VALUES (%s, %s)
                           ON DUPLICATE KEY UPDATE id = LAST_INSERT_ID(id)""", (name[:255], key))
            oid = cur.lastrowid
        self._orgs[key] = oid
        return oid

    # ── review queue ──────────────────────────────────────────────────────
    def review(self, task_type, table, subject_id, title, payload, suggestion, priority=5):
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM review_tasks WHERE task_type=%s AND subject_table=%s AND subject_id=%s AND title=%s",
                (task_type, table, subject_id, title[:512]),
            )
            if cur.fetchone():
                return
            cur.execute(
                """INSERT INTO review_tasks (task_type, subject_table, subject_id, title, payload, suggestion, priority)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (task_type, table, subject_id, title[:512], json.dumps(payload, ensure_ascii=False),
                 json.dumps(suggestion, ensure_ascii=False), priority),
            )
