# Follow the money — design and method

## Questions the system answers

1. **Ties.** For each current MP: which companies, trusts and organisations are
   they financially tied to (directorships, shareholdings, employment, debts,
   gifts, sponsored travel), and who funds them and their party?
2. **Access.** For each minister: which organisations did they meet, and do
   those overlap with their funders or their own interests?
3. **Decisions.** For each decision a minister is responsible for: who gains
   and who bears costs, according to officials' own impact analysis?
4. **Alignment.** Across a minister's decisions, do the documented winners
   line up with the sectors that fund them more than with the public at large?

## Data model (migrations 001–002)

| Layer | Tables |
|---|---|
| Provenance | `source_documents` (sha256, url, fetched_at, archive_path) — every fact links here |
| Who | `people`, `parliament_memberships`, `ministerial_roles`, `organizations` (+ `organization_aliases`, nzbn, company_number) |
| Money in | `donations` (candidate), `party_donations`, `donors` |
| Ties | `interest_declarations` (pecuniary register), `company_roles` (Companies Office / NZX directors & shareholders), `securities`, `holding_disclosures` |
| Access | `meetings` + `meeting_participants` (diaries) |
| Decisions | `policy_items`, `policy_votes`, `policy_impacts`, `stakeholder_groups`, `organization_sectors` |
| Results | `alignment_scores` (with per-policy breakdown in `details`), `policy_market_reactions` |
| Humans | `review_tasks` (entity matches, extractions, impacts) |
| The web | view `v_influence_edges` — every tie as one edge list for the network graph |

## Verification rules

- Parsers keep the verbatim source text (`raw_text`, `evidence_quote`) next to
  every structured field.
- Name matching: exact (case/macron-insensitive) matches are used; anything
  fuzzier is used only if unambiguous **and** queued for review; ambiguous
  names create a review task instead of a guess. People are never created from
  company or donor registers.
- LLM output is always `unreviewed`. Published scores use reviewed impacts
  only (`woi policy align`); `--include-unreviewed` exists for previewing.
- The UI shows an `unreviewed` badge and a source link on every item.

## Alignment method v0.1

See `pipeline/woi/analysis/alignment.py` for the exact computation.

- **Funding profile** of a person over sectors: their candidate donations from
  organisations in each sector, plus their party's donations divided by caucus
  size, plus declared company interests at a nominal $10k each.
- **Support**: +1 for the responsible minister of a decision (v0.2 adds party
  and personal votes on bills).
- **Impact**: direction (−2..+2) × confidence, from officials' RIS analysis.
- **donor_alignment** = average over decisions of Σ(funding share × impact on
  that sector); **public_alignment** = average of population-weighted impact
  on population groups (workers, beneficiaries, renters, …). Both in [−1, 1].

### What it can and cannot show

- It measures whether documented winners coincide with funders. It does not
  show motive, and a positive score can have innocent explanations (a farming
  minister will both be funded by and legislate for farmers).
- RIS coverage is partial: Budget decisions, many bills and non-regulatory
  decisions have no RIS. Absence of evidence is not counted.
- Population weights in `stakeholders.yaml` are **unverified placeholders**
  until replaced with Stats NZ/MSD figures — do not publish scores before then.
- Compare like with like: present scores alongside the number of reviewed
  impacts, and against the same score for other ministers in the same
  portfolio area.

## Status (2026-10-11)

Loaded locally: 123 MPs and 113 portfolios; pecuniary register 2023–2026
(4,542 items); 665 diary meetings from 19 newly parsed diaries (plus the 444
legacy Hoggard rows); RIS collection under way. In progress: NZX, Companies
Office, Electoral Commission party donations, remaining diaries (Wayback, then
your browser).

## Roadmap

1. Finish diaries for every minister (browser collector) and the LLM pass that
   splits "With" columns into people/organisations more reliably.
2. Votes: party positions per bill reading (no public API — scrape Hansard
   division lists or use the browser collector) → `policy_votes`, so
   alignment covers all MPs, not just ministers.
3. Organisation → sector mapping (NZBN ANZSIC codes once an API key is
   registered; LLM classification otherwise, reviewed).
4. Event studies: NZX abnormal returns around decisions naming listed companies
   (`policy_market_reactions`) — needs a price source (manual CSV capture).
5. Select committee submitters and OIA'd lobbying records as further access
   signals.
6. Election 2026 (7 Nov): 2026 candidate donation returns arrive early 2027.
