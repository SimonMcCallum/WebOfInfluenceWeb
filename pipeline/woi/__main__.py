"""Web of Influence pipeline CLI.

  python -m woi migrate                 apply schema migrations to the local DB
  python -m woi status                  row counts and documents per source
  python -m woi browse <job> [...]      headed-browser collector (run on your PC)
  python -m woi push <ssh-dest>         copy inbox/ to the server's inbox
  python -m woi import <folder> <source_id>   add files you downloaded by hand to inbox/
  python -m woi wayback <src> <re> <prefix...>  archived copies of walled sites
  python -m woi ingest                  register inbox/ files in source_documents
  python -m woi roster                  load current MPs + ministers (Wikipedia)
  python -m woi parse diaries|register  parse diary / pecuniary-register PDFs (--load to write)
  python -m woi parse ec [--load]       EC party donation returns + over-$20k notices (+ 2020 candidate summary)
  python -m woi policy seed|collect|load|assess|align   RIS → impacts → alignment scores
  python -m woi nzx collect [--years 2023-2026] [--codes FPH,...]   NZX companies, announcements, prices
  python -m woi nzx load [--codes FPH,...]                          load them into the DB
  python -m woi companies collect|load [--limit N]   Companies Register: companies, officers, MP name search
"""
from __future__ import annotations

import argparse
import os
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="woi", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("migrate")
    m.add_argument("--dry-run", action="store_true")

    sub.add_parser("status")

    b = sub.add_parser("browse", help="headed browser collector")
    b.add_argument("job", nargs="?", help="job id from collect/jobs.yaml (omit to list)")
    b.add_argument("--headless", action="store_true", help="only for sites without bot walls")
    b.add_argument("--max-pages", type=int, default=None)
    b.add_argument("--since", help="skip documents dated before YYYY-MM-DD where detectable")

    im = sub.add_parser("import", help="add hand-downloaded files to inbox/")
    im.add_argument("folder")
    im.add_argument("source_id", help="e.g. ministerial_diaries, ec_party_annual_returns")
    im.add_argument("--url-prefix", help="where the files came from, if one place")

    p = sub.add_parser("push", help="scp inbox/ to the server")
    p.add_argument("dest", nargs="?", default=os.environ.get("WOI_PUSH_DEST", "ludogogy:woi-data/inbox/"))

    w = sub.add_parser("wayback", help="fetch archived copies from web.archive.org")
    w.add_argument("source_id")
    w.add_argument("pattern", help="regex on the original URL, e.g. '.*[Dd]iary.*'")
    w.add_argument("prefixes", nargs="+", help="URL prefixes, e.g. www.beehive.govt.nz/sites/default/files/2025-")

    sub.add_parser("ingest")
    r = sub.add_parser("roster")
    r.add_argument("--dry-run", action="store_true")

    pa = sub.add_parser("parse")
    pa.add_argument("what", choices=["diaries", "register", "ec"])
    pa.add_argument("--load", action="store_true", help="write parsed rows to the DB")

    po = sub.add_parser("policy", help="policy evidence: RIS documents, impacts, alignment")
    po.add_argument("action", choices=["seed", "collect", "load", "assess", "align"])
    po.add_argument("--since", default="2023-11-27", help="collect: oldest RIS date to fetch")
    po.add_argument("--limit", type=int, default=10, help="assess: documents per run")
    po.add_argument("--id", type=int, help="assess: one policy_items id")
    po.add_argument("--include-unreviewed", action="store_true", help="align: preview using unreviewed impacts")

    nz = sub.add_parser("nzx", help="NZX listed companies, directors, announcements, disclosures, prices")
    nz.add_argument("action", choices=["collect", "load"])
    nz.add_argument("--years", default="2023-%d" % __import__("datetime").date.today().year,
                    help="announcement years, e.g. 2023-2026")
    nz.add_argument("--pdf-years", default="2025-%d" % __import__("datetime").date.today().year,
                    help="years whose disclosure PDFs are downloaded/parsed")
    nz.add_argument("--codes", help="comma-separated tickers (default: every NZSX company)")
    nz.add_argument("--no-pdfs", action="store_true")
    nz.add_argument("--no-prices", action="store_true")
    nz.add_argument("--include-funds", action="store_true", help="also ETFs / unit trusts")

    co = sub.add_parser("companies", help="Companies Register: company lookup, directors/shareholders, MP name search")
    co.add_argument("action", choices=["collect", "load"])
    co.add_argument("--limit", type=int, default=None, help="only the first N organisations and N MPs")
    co.add_argument("--mps-only", action="store_true", help="collect: only the MP name searches")
    co.add_argument("--companies-only", action="store_true", help="collect: skip the MP name searches")

    inf = sub.add_parser("influence", help="politicians, donors and organisations that meet ministers")
    inf.add_argument("action", choices=["election", "build", "export"],
                     help="election: load 2026 candidates and MPs; build: rebuild the register; export: write CSV files")
    inf.add_argument("--dry-run", action="store_true", help="election: parse and print only")

    args = ap.parse_args(argv)

    if args.cmd == "migrate":
        from .db import migrate
        done = migrate(dry_run=args.dry_run)
        print(("would apply: " if args.dry_run else "applied: ") + (", ".join(done) or "nothing (up to date)"))
    elif args.cmd == "status":
        from .load.status import print_status
        print_status()
    elif args.cmd == "browse":
        from .collect.browser import run_job
        return run_job(args.job, headless=args.headless, max_pages=args.max_pages, since=args.since)
    elif args.cmd == "import":
        from .collect.manual import import_folder
        return import_folder(args.folder, args.source_id, args.url_prefix)
    elif args.cmd == "push":
        from .collect.push import push
        return push(args.dest)
    elif args.cmd == "wayback":
        from .collect.wayback import fetch
        print(f"fetched {fetch(args.source_id, args.prefixes, args.pattern)} new file(s); run `woi ingest` next")
    elif args.cmd == "ingest":
        from .db import transaction
        from .store import ingest_inbox
        with transaction() as conn:
            docs = ingest_inbox(conn)
        print(f"ingested {len(docs)} file(s)")
        for d in docs:
            print(f"  #{d['id']} {d['source_id']}: {d['original_name']}")
    elif args.cmd == "roster":
        from .load.roster import load_roster
        load_roster(dry_run=args.dry_run)
    elif args.cmd == "parse":
        if args.what == "diaries":
            from .parse.diary import run
        elif args.what == "ec":
            from .parse.ec import run
        else:
            from .parse.register import run
        run(load=args.load)
    elif args.cmd == "policy":
        if args.action == "seed":
            from .load.policy import seed_groups
            seed_groups()
        elif args.action == "collect":
            from .collect.ris import collect
            collect(since=args.since)
        elif args.action == "load":
            from .load.policy import load_ris
            load_ris()
        elif args.action == "assess":
            from .analysis.impacts import run as assess
            assess(limit=args.limit, policy_id=args.id)
        else:
            from .analysis.alignment import compute
            compute(include_unreviewed=args.include_unreviewed)
    elif args.cmd == "nzx":
        from .collect.nzx import parse_years
        codes = [c.strip() for c in args.codes.split(",")] if args.codes else None
        if args.action == "collect":
            from .collect.nzx import run as collect
            collect(parse_years(args.years), codes, parse_years(args.pdf_years), prices=not args.no_prices,
                    pdfs=not args.no_pdfs, include_funds=args.include_funds)
        else:
            from .load.nzx import run as load
            load(parse_years(args.years), codes, pdfs=not args.no_pdfs, prices=not args.no_prices,
                 include_funds=args.include_funds, pdf_years=parse_years(args.pdf_years))
    elif args.cmd == "influence":
        if args.action == "election":
            from .load.election import load_election
            load_election(dry_run=args.dry_run)
        elif args.action == "build":
            from .influence.build import build
            build()
        else:
            from .influence.build import export
            export()
    elif args.cmd == "companies":
        if args.action == "collect":
            from .collect.companies import collect
            print(collect(limit=args.limit, mps_only=args.mps_only, companies_only=args.companies_only))
        else:
            from .load.companies import run
            run(limit=args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
