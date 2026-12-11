"""Alignment scores: do a decision-maker's decisions favour their funders' sectors?

Method v0.1 (deliberately simple and fully traceable; every number in
alignment_scores.details can be followed back to rows in the database):

  1. Funding profile w_s(P) for person P over sectors s:
       candidate donations from organisations mapped to sector s
     + P's party's donations from organisations in s × (1 / party caucus size)
     + declared company interests (pecuniary register) in sector s, counted at
       a nominal $10,000 each so they register without dominating
     normalised to sum to 1. Organisation→sector comes from organization_sectors.
  2. Support σ(P, policy): +1 if P is the responsible minister for the policy.
     (v0.2: party/personal votes on bills once a votes source is loaded.)
  3. Impact I(policy, g): direction (-2..+2)/2 × confidence weight
     (low .33, medium .67, high 1) from policy_impacts. By default only
     impacts a person has confirmed count (--include-unreviewed to preview).
  4. donor_alignment(P) = Σ_policies σ · Σ_s w_s · I(p,s) / Σ_policies |σ|
     public_alignment(P) = Σ_policies σ · Σ_g n_g · I(p,g) / (Σ_g n_g · Σ|σ|)
     with n_g the population of group g. Both lie in [-1, 1].

Reading it: a minister whose decisions score +0.4 for donor sectors and -0.1
for the population-weighted public made decisions that, by officials' own
impact statements, favoured the sectors funding them over the public at large.
It is a correlation over documented decisions — not evidence of motive, and
meaningless with few reviewed impacts (n_reviewed_impacts is stored to make
that visible).
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime

from ..db import transaction

METHOD = "v0.1"
CONF_W = {"low": 0.33, "medium": 0.67, "high": 1.0}
INTEREST_NOMINAL_NZD = 10_000


def _funding_profile(cur, person_id: int) -> dict[int, float]:
    w: dict[int, float] = defaultdict(float)
    cur.execute(
        """SELECT os.stakeholder_group_id g, SUM(d.amount * os.weight) amt
           FROM donations d JOIN donors dn ON dn.id = d.donor_id
           JOIN organization_sectors os ON os.organization_id = dn.organization_id
           WHERE d.candidate_person_id = %s GROUP BY g""", (person_id,))
    for r in cur.fetchall():
        w[r["g"]] += float(r["amt"])
    cur.execute(
        """SELECT os.stakeholder_group_id g, SUM(pd.amount * os.weight) / NULLIF(
                 (SELECT COUNT(*) FROM parliament_memberships x WHERE x.party_id = pm.party_id AND x.parliament_no = pm.parliament_no), 0) amt
           FROM parliament_memberships pm
           JOIN party_donations pd ON pd.party_id = pm.party_id
           JOIN donors dn ON dn.id = pd.donor_id
           JOIN organization_sectors os ON os.organization_id = dn.organization_id
           WHERE pm.person_id = %s AND pm.end_date IS NULL GROUP BY g""", (person_id,))
    for r in cur.fetchall():
        w[r["g"]] += float(r["amt"] or 0)
    cur.execute(
        """SELECT os.stakeholder_group_id g, COUNT(DISTINCT i.organization_id) n
           FROM interest_declarations i JOIN organization_sectors os ON os.organization_id = i.organization_id
           WHERE i.person_id = %s AND i.category_code IN ('company_directorships','other_companies','employment')
             AND i.review_status <> 'rejected' GROUP BY g""", (person_id,))
    for r in cur.fetchall():
        w[r["g"]] += r["n"] * INTEREST_NOMINAL_NZD
    total = sum(w.values())
    return {g: v / total for g, v in w.items()} if total else {}


def compute(include_unreviewed: bool = False) -> None:
    status = "('confirmed','edited','unreviewed')" if include_unreviewed else "('confirmed','edited')"
    method = METHOD + ("-preview" if include_unreviewed else "")
    with transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, kind, population_estimate FROM stakeholder_groups")
        groups = {r["id"]: r for r in cur.fetchall()}
        pop = {gid: g["population_estimate"] or 0 for gid, g in groups.items() if g["kind"] == "population"}
        pop_total = sum(pop.values()) or 1
        cur.execute(f"""SELECT policy_id, stakeholder_group_id g, direction, confidence, review_status
                        FROM policy_impacts WHERE stakeholder_group_id IS NOT NULL AND review_status IN {status}""")
        impacts: dict[int, dict[int, float]] = defaultdict(dict)
        reviewed: dict[int, int] = defaultdict(int)
        for r in cur.fetchall():
            impacts[r["policy_id"]][r["g"]] = r["direction"] / 2 * CONF_W[r["confidence"]]
            reviewed[r["policy_id"]] += r["review_status"] != "unreviewed"
        cur.execute("""SELECT id, responsible_person_id pid, title, decided_date FROM policy_items
                       WHERE responsible_person_id IS NOT NULL""")
        by_person: dict[int, list] = defaultdict(list)
        for r in cur.fetchall():
            if r["id"] in impacts:
                by_person[r["pid"]].append(r)
        n_written = 0
        for pid, policies in by_person.items():
            w = _funding_profile(cur, pid)
            donor_sum = public_sum = 0.0
            details = []
            for p in policies:
                imp = impacts[p["id"]]
                d = sum(w.get(g, 0) * v for g, v in imp.items())
                pub = sum(pop.get(g, 0) * v for g, v in imp.items()) / pop_total
                donor_sum += d
                public_sum += pub
                details.append({"policy_id": p["id"], "title": p["title"][:160], "donor": round(d, 4),
                                "public": round(pub, 4), "reviewed_impacts": reviewed[p["id"]]})
            n = len(policies)
            cur.execute(
                """INSERT INTO alignment_scores (person_id, method_version, period_start, period_end, donor_alignment,
                       public_alignment, n_policies, n_reviewed_impacts, details, computed_at)
                   VALUES (%s,%s,'2023-11-27',NULL,%s,%s,%s,%s,%s,%s)
                   ON DUPLICATE KEY UPDATE donor_alignment=VALUES(donor_alignment), public_alignment=VALUES(public_alignment),
                       n_policies=VALUES(n_policies), n_reviewed_impacts=VALUES(n_reviewed_impacts),
                       details=VALUES(details), computed_at=VALUES(computed_at)""",
                (pid, method, round(donor_sum / n, 3) if w else None, round(public_sum / n, 3), n,
                 sum(reviewed[p["id"]] for p in policies),
                 json.dumps({"funding_profile": {groups[g]["id"]: round(v, 4) for g, v in w.items()},
                             "policies": details}), datetime.now()),
            )
            n_written += 1
    print(f"alignment {method}: scored {n_written} decision-maker(s)")
