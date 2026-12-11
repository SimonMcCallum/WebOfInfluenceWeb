# Data sources for Web of Influence

Compiled 2026-10-11. The machine-readable catalogue is `pipeline/sources.yaml`. It has 48 entries, each with URLs, probe results, `fetch_mode`, parsing difficulty and key fields. This document covers what matters for building the pipeline. The YAML has the detail.

**Context.** The 54th Parliament was elected on 14 Oct 2023. The 2026 general election is scheduled for **7 November 2026**. Several sources will roll over soon:

- 2026 candidate returns (early 2027)
- the 2026 party annual returns, published May 2027 with a new $6,000 donor threshold
- a new ministry and ministerial list after the election

The 2026 pecuniary register (as at 31 Jan 2026) is the last one for this Parliament.

---

## 1. Reachability from the server

Every key URL was probed from the home server with a Chrome User-Agent. The main finding: **several bot-protected sites block their HTML pages but serve their file assets directly.** That decides how the pipeline should crawl.

| Host / path | HTML pages | Files (PDF/XLSX) | Protection |
|---|---|---|---|
| `www.parliament.nz`, `www3.parliament.nz/en/...` | blocked | n/a | Radware (perfdrive) |
| `www3.parliament.nz/media/...` | — | **direct** | none |
| `www.parliament.nz/resource/en-NZ/...` (select committee docs) | blocked | blocked | Radware |
| `bills.parliament.nz` | Blazor shell (needs a browser) | **direct** (`/download/Paper/<guid>`) | none, but JS-rendered |
| `www.beehive.govt.nz` | blocked | **blocked** | Incapsula |
| `elections.nz` | blocked | **blocked** | Incapsula |
| `www.dpmc.govt.nz` | 403 | **direct** (`/sites/default/files/...`) | Cloudflare |
| `treasury.govt.nz`, `budget.govt.nz` | 403 (Treasury home page 200) | **direct** (`/budget/pdfs/...`) | Cloudflare |
| `gazette.govt.nz`, `catalogue.data.govt.nz` (HTML and hosted files), `mbie.govt.nz`, `environment.govt.nz`, `transport.govt.nz` | blocked | blocked | Incapsula |
| `catalogue.data.govt.nz/api/3/action/...` (CKAN API) | **direct** | — | — |
| `app.companiesoffice.govt.nz`, `is-register.companiesoffice.govt.nz` | **direct** (server-rendered) | — | — |
| `odata.charities.govt.nz` | **direct** OData | — | — |
| `dia.govt.nz` (Ministers' expenses) | **direct** | **direct** | — |
| `linz.govt.nz` (OIO decisions) | **direct** | — | — |
| `nzx.com` | **direct** (`__NEXT_DATA__` JSON) | **direct** (`api.nzx.com/public/announcement/.../attachment/...pdf`) | `api.nzx.com` JSON returns 403 |
| `regulation.govt.nz`, `gets.govt.nz`, `msd.govt.nz`, `legislation.govt.nz`, `fyi.org.nz`, Wikipedia | **direct** | **direct** | — |
| Yahoo Finance chart API | 429 | — | rate-limited from this IP |
| stooq | JS proof-of-work challenge | — | blocked |

**Wayback Machine as a fallback.** Wayback is reachable directly and holds good copies of most `elections.nz/assets/*.pdf|xlsx` (2,835 assets captured since 2024) and about 315 Beehive diary PDFs from 2025 on. Discovery and download:

```
# list what is archived under a prefix (filter on mimetype! some snapshots are the bot-challenge page)
https://web.archive.org/cdx/search/cdx?url=elections.nz/assets/&matchType=prefix&filter=mimetype:application/pdf&collapse=urlkey&fl=original,timestamp
# fetch raw bytes (id_ suppresses the Wayback toolbar rewrite)
https://web.archive.org/web/<timestamp>id_/<original-url>
```

Tested: a 2026 Beehive diary PDF and the 2026 pecuniary register both came back as a real `%PDF`. One `elections.nz` capture was the Incapsula page, so always check the CDX `mimetype`. Wayback copies of Beehive *search pages* are challenge pages and cannot be used.

**Implication for the pipeline.** Run three fetchers:

1. A plain `requests` fetcher for the direct sources.
2. A Wayback fetcher for files from elections.nz and the Beehive.
3. A headed-browser job (Playwright, non-headless, on a desktop) for index pages that only render behind bot protection. This job's main use is to harvest file URLs, which the first two fetchers then download.

---

## 2. MP ↔ company financial ties

### Register of Pecuniary and Other Specified Interests (priority 1, `direct`)

- Paper J.7, tabled each May. Returns are a snapshot as at **31 January** and are due about 28 Feb.
- The PDFs are text (Word-generated), not scans, and download directly from `www3.parliament.nz/media/`:
  - 2026: `/media/12156/...-as-at-31-january-2026.pdf` (80 pages)
  - 2025: `/media/11765/...` and `/media/11939/...` (a later upload; treat it as the corrected version and diff the two)
  - 2024: `/media/11133/...`
  - 2023: `/media/10239/...-2023.pdf`
  - 2018: `bills.parliament.nz/download/Paper/52026a71-...`
- The index page is Radware-blocked. Find new media IDs with Wayback CDX on `www3.parliament.nz/media/` filtered to "pecuniary".
- **The 14 categories** (Standing Orders Appendix B):
  1. Company directorships and controlling interests
  2. Other companies and business entities (shares etc.)
  3. Employment
  4. Beneficial interests in, and trusteeships of, trusts
  5. Organisations and trusts seeking Government funding
  6. Real property
  7. Retirement schemes
  8. Managed investment schemes
  9. Debts owed to the member
  10. Debts owed by the member
  11. Overseas travel costs paid by others
  12. Gifts over $500 (no values given)
  13. Discharged debts
  14. Payments for activities

  Items 1–10 are a snapshot. Items 11–14 are flows since the previous return.
- **Parsing.** `pdftotext -layout`, then split on MP header lines (`Rt Hon Christopher Luxon (National, Botany)`) and on category numbers at line start. Entries look like `Entity – description`; gifts look like `Item – Donor`. Qualifiers appear in parentheses, e.g. `(trustee and beneficiary)`, `(jointly owned)`, `(as beneficiary of trust)`.
- The register gives entity names but no company numbers. Joining to the Companies Register (below) by name is the key step, so expect fuzzy matching and manual review.
- Registrar's inquiries, such as the Carl Bates inquiry (J.7B, Nov 2025), are published on bills.parliament.nz.

### Companies Register (priority 1)

- **Web pages (`direct`).** The pages are server-rendered and scrapable:
  - `https://app.companiesoffice.govt.nz/companies/app/ui/pages/companies/{n}/directors|shareholdings|detail`
  - person search: `.../individual/search?mode=standard&type=entities&q=`

  Directors' full legal names and residential addresses are public. For listed and "extensive shareholding" companies only the largest parcels are shown. Fonterra (1166320), for example, shows 10 allocations out of 1.6 billion shares.
- **Bulk data (`manual`).** Monthly JSON/CSV on Box.com. Access is free but must be requested at companiesoffice.govt.nz → Data services → *Request access to bulk data*. It has 19 CSVs joined on NZBN, including directors. Whether shareholdings are in the bulk files is **not verified**; check the bulk data help guide.
- **APIs (`api_key`, free).** Register at **portal.api.business.govt.nz** and subscribe to the products below. Approval may need a short justification. The key goes in the `Ocp-Apim-Subscription-Key` header.
  - **NZBN API v5**: `https://api.business.govt.nz/gateway/nzbn/v5/entities...` (host confirmed: 401 without a key). The portal says full shareholding details come through this API.
  - **Companies Entity Role Search v3**: search a person's name for DIR/SHR roles across all companies. This is the best tool for "which companies is MP X or donor Y involved in". The exact base path is not verified.
  - **Companies Disqualified Director Search.**

### Other registers

- **Charities OData (`direct`, no key).** `https://www.odata.charities.govt.nz/`. Entity sets include `vOfficerOrganisations` (officers with appointment dates and banned-director flags), `AnnualReturn` (including government funding), `AnnualReturnCloseRelationshipTransaction` (related-party transactions) and `GrpOrgAllReturns`. Default limit is 1,000 rows; `$returnall=true` lifts it. Licence not verified (the info page is Cloudflare-blocked).
- **Incorporated Societies (`direct`).** `is-register.companiesoffice.govt.nz`. Shows current and former officers. No API found. Useful for industry associations.
- **NZX (`direct`).**
  - Company pages embed `__NEXT_DATA__` JSON with a directors list (stable `personId`), shares issued and dividends.
  - Announcements carry Ongoing Disclosure Notices (insider dealing, type `SHINTR`) and SPH notices. Attachment PDFs are direct at `api.nzx.com/public/announcement/{id}/attachment/{att}/{id}-{att}.pdf`. Other `api.nzx.com` paths return 403.
  - The market-wide feed shows only the last 200 announcements. Per-company pages hold history. Attachments older than 7 years are gone.
  - Top-20 shareholder lists are inside annual reports (PDF).
- **Share prices.** No reliable server route: Yahoo returns 429 from this IP and stooq has a JS challenge. If needed, use a key-based API such as Alpha Vantage (free key; .NZ coverage unverified) or an occasional browser download. Low priority.
- **Fonterra.** The full farmer share register is not public. Farmer MPs' Fonterra shares appear in pecuniary register category 2, and their farm companies in category 1 and on the Companies Register.
- **ASIC company dataset (`direct`, CC BY 3.0 AU).** Weekly, tab-delimited. It has **no directors** (those need paid extracts), so it is only useful for identifying Australian entities.
- **OIO decisions (`direct`).** `linz.govt.nz/our-work/overseas-investment-regulation/decisions/{YYYY-MM}/{case}`, from 2005 on, published monthly. Gives applicant, investors and asset.
- **LINZ titles (`manual`).** Layer 50804 is titles without owners and is open. Layers 50805 and 50806 include owners and need the LINZ Licence for Personal Data. Matching MPs' declared "rental property – Tauranga" entries to titles is weak. Phase 2 at best, and only with a privacy assessment.

---

## 3. Money into politics (Electoral Commission)

All elections.nz pages and files are Incapsula-blocked (`browser`), with Wayback as a working fallback.

| Dataset | Where | Notes |
|---|---|---|
| Party annual returns of donations and loans | `elections.nz/assets/Annual-Returns/{year}/{Party}-Annual-Return-{year}.pdf`. Index pages: `.../political-parties-in-new-zealand/party-donations-and-loans-by-year/` | Due 30 April and published early May (2025 returns: 7 May 2026). Donor threshold is $5,000 for 2023–25 and $6,000 from 2026. Forms are PDFs, often scanned, and amended returns exist (e.g. NZ First 2024 amended in 2026). Older years have summary XLSX under `/assets/Party-donations-and-loans/{yr}-returns/`. |
| Donations over $20,000 (election year) | `.../political-parties-in-new-zealand/donations-exceeding-20000/`, PDFs at `/assets/2026-20k+-donations/{I}_{Surname}_{D}_{Month}_{YYYY}.pdf` | 2026 rule: disclosed within **20 working days** (it was 10 in 2023). About 54 PDFs captured so far. |
| Candidate returns | `.../historical-events/2023-general-election/candidate-expenses-donations-and-loans` (paginated, filterable by electorate). Summary XLSX at `/assets/pagecomponent-file-files/2023-candidate-returns-updated-24092024.xlsx`; also 2020 and by-elections (Tāmaki Makaurau 2025, Port Waikato 2023, Hamilton West 2022, Tauranga 2022) | Candidate donations over $1,500 are named. Start with the XLSX and use the PDFs for donor detail. |
| Party expenses, registered promoters, party secretaries | under `historical-events/2023-general-election/` and `/assets/pagecomponent-file-files/` | Third-party promoters are a lobbying proxy. |

Parsing the donor schedules from PDF forms is the hardest extraction job in the project. Budget for OCR and manual QA, and reconcile each return against its stated totals.

---

## 4. Minister meetings and decisions

### Ministerial diaries (priority 1, `browser`, Wayback fallback)

- The policy is Cabinet minute CAB-18-MIN-0587 (2018). Monthly summaries should appear within 15 business days of month end and include date, start and finish time, description, location, who the meeting was with, and portfolio. Personal, party and constituency meetings are excluded.
- Compliance is uneven. FYI.org.nz shows missing months, including many of Winston Peters' diaries. Some recent diaries give only "Overseas travel – N days".
- **Finding them.** The Beehive faceted search:
  `https://www.beehive.govt.nz/search?f[0]=content_type_facet:ministerial_diary&f[1]=government_facet:6700&f[2]=ministers:{id}`
  Facet 6700 appears to be the current government (seen with minister IDs 6794–6809 in 2025–26). **Verify this in a browser.** The PM's diary is released on the Beehive too.
- Files land at `https://www.beehive.govt.nz/sites/default/files/{YYYY-MM}/{free-text}.pdf`. Filenames are inconsistent: "Ministerial Diary", "Proactive Diary Release", "Diary Summary", or just "June Proactive Diary.pdf". Take the minister from the search listing, not the filename.
- **Server route.** List PDFs through Wayback CDX (`url=www.beehive.govt.nz/sites/default/files/&matchType=prefix`, then grep `diar`) and fetch with `id_`. Run a browser sweep monthly for completeness.
- **Parsing is high effort.** Each office has its own table layout and some files are image PDFs. Extract rows with pdfplumber, fall back to text heuristics and OCR, then normalise attendee strings into organisations and match them to NZBN entities. This is the main **minister ↔ company** edge in the graph.

### Conflicts of interest and the Cabinet Manual

- **Ministerial conflicts of interest release (`direct`).** `dpmc.govt.nz/sites/default/files/{YYYY-MM}/ministerial-conflicts-of-interest-{period}.pdf`. Was annual, now six-monthly. Periods found: May–Dec 2024, H1 2025, H2 2025, H1 2026. It lists transfers of responsibility and standing "do not receive papers" arrangements, and the Ombudsman has checked it. It does **not** include declarations or ad hoc arrangements. These are high-value edges: minister, entity, recusal.
- **Cabinet Manual (`browser`).** Conflicts are covered around paras 2.59–2.83. It gives the rules, not data. There is no separate public register of Ministers' interests or Ministers' gifts. Gifts go in pecuniary register category 12, and travel is in the DIA expenses releases.

### Rosters

- **DPMC Ministerial List PDFs (`direct`).** `dpmc.govt.nz/sites/default/files/{YYYY-MM}/ministerial-list-{d}-{mon}-{yyyy}.pdf`. The latest found is 13 Aug 2026; others are 7 Apr 2026 (reshuffle, announced 2 Apr), 2 Apr 2026, 27 Jan 2026, 31 May 2025 and 26 Jan 2024. Keep every dated version to build portfolio time-ranges.
- **Wikipedia (`direct`, CC BY-SA).** Article titles:
  - "54th New Zealand Parliament" (sections Members and Changes)
  - "Sixth National Government of New Zealand" (List of executive members → Ministers; Under-Secretaries and Private Secretaries)
  - "Cabinet of New Zealand"
  - "2026 New Zealand general election"
  - "Shadow Cabinet of Chris Hipkins"

  "Luxon ministry" does not exist. Use the MediaWiki API (`action=parse&prop=wikitext`).
- The parliament.nz MP directory, electionresults.govt.nz and gazette.govt.nz are all blocked. Use them only to spot-check in a browser.

### Lobbying (no register)

NZ has no statutory lobbying register.

- **History.** The Lobbying Disclosure Bill 2012 was defeated. MoJ consulted on a draft voluntary code of conduct (closed 8 April 2024), which TINZ and the Law Society criticised as toothless. The Integrity Institute says the reform work was later frozen; this is unverified. The Greens propose a Regulation of Lobbying Bill with a register, an integrity commission and stand-down periods; its ballot status is unverified.
- **Swipe cards.** In 2023 Hipkins asked the Speaker to revoke lobbyists' swipe cards. In Feb 2024 Speaker Brownlee approved about 4 lobbying-type holders and declined to publish the list. Parliament is largely outside the OIA. The last full published list was in 2012.
- **Proxies we can use:**
  - attendee organisations in diaries
  - select committee submitters
  - pecuniary categories 3 and 5
  - registered promoters
  - the Integrity Institute's unofficial *NZ Lobbying & Influence Register* (over 220 entries, AI-assisted and crowdsourced)
  - charitydata.co.nz revolving-door tracker (220 ex-MPs)
  - Companies Office records for government-relations firms

### Parliament business

- **bills.parliament.nz** is a Blazor Server app. Every URL returns the same 10.7 KB shell, so a browser is needed to enumerate. `/download/Paper/<guid>` is direct. No JSON API and an empty sitemap.
- **Select committee submissions** (bill page `?Tab=sub`; documents at `parliament.nz/resource/en-NZ/54SC...`) are Radware-blocked, so use the browser. For WoI, the submitter *names* per bill are the useful part.
- **Hansard and votes.** No machine-readable votes source exists. A data.govt.nz request for one is open, and voted.nz is stale (50th–52nd Parliaments only). Most votes are party votes. Low priority.
- **Legislation API (`api_key`).** `api.legislation.govt.nz/v0/works`. Request a key by emailing contact@pco.govt.nz.

### Policy evidence

- **RIS / RAS (`direct`).** `regulation.govt.nz/our-work/regulatory-impact-statements/search/`, about 1,900+ documents searchable by agency and date. The Ministry for Regulation took this over from Treasury on 1 May 2024.
- **Cabinet papers.** There is no central index; each agency publishes its own. DPMC files are direct, but its HTML is blocked. Agency sites vary: Justice, MSD, IRD and Education are direct; MBIE, MfE and Transport are Incapsula; Health is Cloudflare. DPMC also publishes monthly "titles of advice" to the PM.
- **Budget.** HTML returns 403, but PDFs such as `budget.govt.nz/budget/pdfs/summary-initiatives/b26-sum-initiatives.pdf` are direct. The Budget Data workbook URLs are not verified. No standing Treasury distributional analysis was found.
- **Impact data.** The Stats NZ ADE API (`api.data.stats.govt.nz/rest/...`, SDMX) needs a **free key** from portal.apis.stats.govt.nz; structure queries work without one. MSD benefit fact sheets are direct and quarterly. The Household Income and Living Survey has replaced the HES.

### Procurement

- **GETS awarded tenders (`direct`).** `gets.govt.nz/ExternalAwardedTenderList.htm`, an HTML list.
- **MBIE's GETS open-data CSVs.** CC BY 3.0 NZ. The coverage last reported runs to 1 Mar 2024. The data.govt.nz resource URLs now 404 and the MBIE page is Incapsula, so they need a browser.
- **data.govt.nz.** Use the CKAN API (`catalogue.data.govt.nz/api/3/action/package_show?id=...`), which is direct. HTML and files hosted on the catalogue are blocked.

### Expenses

- **MPs (`direct`).** Quarterly XLSX and PDF at `www3.parliament.nz/media/{id}/disclosure-of-members-expenses-from-...`. Indexed by the data.govt.nz dataset `member-of-parliament-expenses` (124 resources, "no known copyright restrictions").
- **Ministers (`direct`).** DIA `dia.govt.nz/Ministers-expense-releases-recent-disclosures`, quarterly XLSX, e.g. `diawebsite.nsf/Files/Ministers'-Expenses-2026/$file/Executive-Expenses-Disclosure-Apr-to-Jun-2026.xlsx`. There is also a credit-card page.

---

## 5. Existing civil-society datasets (cross-check, don't copy)

| Project | URL | What | Access / licence |
|---|---|---|---|
| OpenBrief NZ | https://openbrief.co.nz/ (API: `/docs/api`, MCP: `/docs/mcp`) | MP dossiers covering donations, interests, directorships and diaries; lobby/influence orgs | Free account + API key; licence not stated. **Closest overlap with WoI, so worth contacting.** |
| PublicData NZ / CharityData / NZXplorer | https://charitydata.co.nz/parliament/party-donations, `/public-insights/revolving-door`, `/public-insights/mp-govt-funding`, `/public-insights/ministerial-diaries` (data "coming soon") | Donations linked to NZX directors; MP interests; revolving door | Bulk export and API are paid (Pro). Warns that its AI analysis can contain errors. |
| The Integrity Institute (Bryce Edwards; was Democracy Project) | https://theintegrityinstitute.substack.com/ | Unofficial NZ Lobbying & Influence Register; donations DB back to 1996 (in development) | Licence not stated |
| Transparency International NZ | https://www.transparency.org.nz/ | Lobbying and procurement analysis | Commentary |
| Taxpayers' Union | https://www.taxpayers.org.nz/_mps_expenses_numbers | MPs' expenses analysis | Commentary |
| NZ Herald | "Search your MP's financial and legal interests" (premium); insights.nzherald.co.nz "Money in politics" | Interactive | Paywalled, copyright |
| Academic | VUW WP 20-05 *Patterns of political donations under MMP* (1996–2019); Policy Quarterly "Who's donating?"; study of 11,079 NZ transport-minister diary meetings (2017–22) | Method references | Copyright |
| FYI.org.nz | https://fyi.org.nz/ | OIA responses, including missing diaries | Public |

---

## 6. Registrations Simon needs to do

All of these are free:

1. **api.business.govt.nz** (MBIE developer portal). Subscribe to *NZBN API*, *Companies Entity Role Search API* and *Companies Disqualified Director Search*. One account covers all three.
2. **Companies Office bulk data.** Fill in the "Request access to bulk data" form to get monthly Box.com access.
3. **Stats NZ API portal** (portal.apis.stats.govt.nz). Subscribe to the Aotearoa Data Explorer API.
4. **PCO Legislation API.** Email contact@pco.govt.nz for a key. Optional.
5. **LINZ Data Service.** Create an account and API key. The owner layers need a separate personal-data licence application. Optional and later.
6. **OpenBrief.** A free account and API key, for cross-checking. Optional.

---

## 7. Unverified items (do not rely on these yet)

- The Beehive `government_facet:6700` value, and the mapping of minister facet IDs.
- The Entity Role Search API base path. Whether bulk data includes shareholdings.
- Licences for most government sources. NZGOAL CC BY 4.0 is likely, but this was not confirmed per source.
- The Budget 2026 Data workbook URLs and any Treasury distributional analysis.
- The current MBIE procurement CSV URLs (the old ones 404).
- The status of the Green Party Regulation of Lobbying Bill and the MoJ lobbying review.
- Whether a summary spreadsheet exists for the 2024 and 2025 party returns.
