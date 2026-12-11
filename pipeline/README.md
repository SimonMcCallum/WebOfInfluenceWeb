# Web of Influence — data pipeline

Collects, parses and links New Zealand political-finance records so the site
can "follow the money": who MPs are tied to (pecuniary register, company
records, NZX), who funds them (Electoral Commission returns), who ministers
meet (diaries), and what they decide (Regulatory Impact Statements).

```
 sources ──► collectors ──► inbox/ ──► woi ingest ──► raw/ (content-addressed, never edited)
                                                          │
                                         woi parse / load ▼
                                     MariaDB (woi-db) ◄── entity resolution ──► review_tasks
                                                          │                         ▲
                                     /php-api/influence ──► #/influence  ◄──────────┘ #/review (humans)
```

Every fact in the database carries `source_document_id` → the exact file (by
SHA-256) it was read from. Anything a machine guessed (fuzzy name matches,
LLM-extracted impacts) is `unreviewed` and queued at **#/review** until a
person accepts or rejects it.

## Where things live (home server)

| What | Where |
|---|---|
| Code | `~/git/WebOfInfluenceWeb/pipeline` (`woi` package) |
| Raw documents | `~/woi-data/raw/<source_id>/<sha256>.<ext>` + `.meta.json` |
| Incoming files | `~/woi-data/inbox/<source_id>/` |
| Parse output | `~/woi-data/work/*.jsonl` |
| Database | `woi-db` container, database `webofinfluence` (schema: `deploy/php-api/migrations/`) |
| Source catalogue | `pipeline/sources.yaml`, `Documentation/data_sources.md` |

```bash
cd ~/git/WebOfInfluenceWeb/pipeline
.venv/bin/python -m woi status            # what's loaded, what's waiting
.venv/bin/python -m woi migrate           # apply new schema migrations
```

## What runs where

| Source | How | Command |
|---|---|---|
| MPs & portfolios | Wikipedia (server) | `woi roster` |
| Pecuniary register 2023–26 | www3.parliament.nz serves PDFs directly | (fetched) → `woi parse register --load` |
| Ministerial diaries | Wayback (server, partial) + **your browser** for the rest | `woi wayback ministerial_diaries …` / `woi browse beehive_diaries` → `woi parse diaries --load` |
| Party donations & loans | Wayback (server, partial) + **your browser** | `woi browse ec_party_annual_returns`, `ec_donations_over_threshold` → `woi parse ec --load` |
| Companies Office | server | `woi companies collect && woi companies load` |
| NZX directors, announcements, holdings | server | `woi nzx collect && woi nzx load` |
| Regulatory Impact Statements | server | `woi policy collect && woi ingest && woi policy load` |
| Who wins / who loses | LLM over RIS PDFs → review queue | `woi policy assess --limit 20` |
| Alignment scores | computed from reviewed impacts | `woi policy align` |

## Collecting from your PC (sites that block servers)

parliament.nz, beehive.govt.nz and elections.nz put bot checks in front of
their pages. The collector drives a real Chrome window on your machine; when a
check or CAPTCHA appears it stops and asks you to solve it, then carries on
with your session. Nothing is sent anywhere except to the home server.

**One-time setup** (Windows, macOS or Linux; needs Python 3.10+ and git):

```bash
git clone git@github.com:SimonMcCallum/WebOfInfluenceWeb.git
cd WebOfInfluenceWeb
git checkout ubuntu-deploy        # until merged to main
cd pipeline
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install playwright requests pyyaml
python -m playwright install chromium
```

**Each session:**

```bash
python -m woi browse                          # list the jobs
python -m woi browse beehive_diaries          # a Chrome window opens and crawls
#   … if it prints ">>> The site is showing a check", solve it in the window, press Enter
python -m woi browse ec_party_annual_returns
python -m woi browse anything                 # free browsing: every PDF/XLSX you open is kept
python -m woi push                            # copies ./woi-data/inbox to the server (scp)
```

`push` defaults to `ludogogy:woi-data/inbox/` (the
SSH alias for the home server; override with `WOI_PUSH_DEST`). From elsewhere pass your own SSH destination, e.g.
`python -m woi push <user>@<host>:woi-data/inbox/`. If SSH
isn't possible, zip `woi-data/inbox/` and copy it to the server's inbox by any
means — the `.meta.json` sidecars carry the provenance.

Crawls resume where they stopped (state in `woi-data/collector-state/`). If a
job misses documents, send `woi-data/collector-state/<job>.unmatched.txt`
along — it lists the links the job saw but didn't follow, so its patterns in
`woi/collect/jobs.yaml` can be fixed.

**Then on the server:** `woi ingest` and the matching `woi parse … --load`.

## Human verification (#/review)

Sign in as an editor at the site and open `#/review`. Task types:

- **entity_match** — possible duplicate people (e.g. "David Breen SEYMOUR" vs
  "David Seymour"), fuzzy organisation matches, MP-name hits in company
  registers. Accepting a merge re-points every record to the kept person.
- **extraction** — documents the parser couldn't attribute (e.g. a diary PDF
  with no minister's name) or attributed by inference.
- **impact** — LLM-extracted winners/losers for a policy; check against the
  quoted evidence before accepting.

Create an editor account:
`docker exec woi-app php /var/www/html/php-api/cli/create-user.php you@example.com '<password>' editor 'Name'`

## Policy impact extraction backends

`woi policy assess` reads each RIS PDF and records who the officials say gains
or bears costs. Set `WOI_LLM`:

- `ollama:gemma4:e4b` (default) — local, free, private; needs the GPU working
  (currently `nvidia-smi` reports a driver/library mismatch → reboot pending).
- `anthropic` — Claude API (`claude-opus-5-5`, PDF read natively, structured
  JSON output). Needs `ANTHROPIC_API_KEY` for this project. ~600 RIS docs is a
  one-off cost worth estimating first with a `--limit 5` run.

## Influence register

One place to look up every politician, and every donor or outside organisation linked to one.

```bash
python -m woi migrate
python -m woi influence election   # 2026 candidates and members of the 55th Parliament (Wikipedia)
python -m woi influence build      # rebuild from loaded returns and diaries; safe to rerun
python -m woi influence export     # CSV files in ~/woi-data/exports/influence/
python -m pytest tests
```

| Table or view | Contents |
|---|---|
| `politicians`, `v_influence_politicians` | Everyone who stood from 2011, sat in the 54th or 55th Parliament or held a portfolio |
| `influence_entities`, `v_influence_entities` | Donors, and organisations named in ministerial diaries, with a category |
| `influence_activity` | One row per donation, loan or diary contact, with its source document |
| `v_influence_overlap` | Entities that gave to a party and had contact with one of its ministers |
| `donor_company_leads`, `v_donor_company_leads` | Companies where someone with an individual donor's name is or was a director, officer or shareholder. Unconfirmed |

Limits to keep in mind when reading it:

- New Zealand has no lobbying register. "Contact" means an organisation named in a published ministerial diary. It is not
  evidence of lobbying, and meetings with other MPs are not published.
- `category_basis` says how an organisation was identified: `curated` (listed in `influence/organisations.yaml`), `pattern`
  (an organisation word in the meeting title) or `donor_return`. Nothing is confirmed until a person sets `review_status`.
- Diary entries with no recognised organisation are listed in `exports/unmatched_meeting_titles.csv`. Add missing names to
  `organisations.yaml` and rebuild.
- `counts_in_total = 0` marks notices that appear again in an annual return, and rows that were loaded twice.
- `donor_company_leads` holds questions for a reviewer. A shared name is the only evidence, the rows are never added to a
  total, and none should be published before someone confirms it from another source. `people_with_name` counts the
  different holders who fit, `timing` compares the role with the donation years, and `same_name_as_politician` marks donors
  who are probably MPs or candidates paying their own party. Only companies already in our records are searched, so a
  donor without a lead may still direct companies.
- People are matched on name only. Two people with the same name share a record until the review queue separates them.
