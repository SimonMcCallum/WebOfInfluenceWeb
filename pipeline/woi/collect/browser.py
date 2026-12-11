"""Headed-browser collector for sites behind bot walls.

parliament.nz (Radware), beehive.govt.nz and elections.nz (Imperva) refuse
scripted downloads from the server. This runs a real Chromium window on a
researcher's PC with a persistent profile: when a challenge or CAPTCHA shows
up it pauses and asks you to solve it, then carries on with your cookies.

Two kinds of job (collect/jobs.yaml):

  crawl    BFS from start_urls, following links matching `follow` and saving
           links matching `download`. Resumable: state is kept per job.
  capture  Opens start_urls and lets YOU browse. Every file you download, and
           every PDF you open, is saved to the inbox with its URL. Use this for
           anything the crawler can't reach, or for one-off documents.

Files land in <WOI_DATA>/inbox/<source_id>/ with a .meta.json sidecar. Send
them to the server with `python -m woi push`.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlparse

import yaml

from .. import config
from ..store import save_bytes

JOBS_FILE = Path(__file__).with_name("jobs.yaml")
CHALLENGE_MARKERS = ("_Incapsula_Resource", "perfdrive", "captcha", "Request unsuccessful", "Access Denied",
                     "verify you are human", "Checking your browser")
DOC_TYPES = ("application/pdf", "application/vnd.openxmlformats", "application/vnd.ms-excel", "text/csv",
             "application/msword", "application/zip")


def load_jobs() -> dict:
    return yaml.safe_load(JOBS_FILE.read_text())["jobs"]


def _state_path(job_id: str) -> Path:
    p = config.DATA_DIR / "collector-state" / f"{job_id}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _looks_challenged(page) -> bool:
    try:
        html = page.content()
    except Exception:
        return False
    text_len = len(page.inner_text("body")) if page.query_selector("body") else 0
    return text_len < 200 or any(m.lower() in html.lower() for m in CHALLENGE_MARKERS)


def _wait_for_human(page, headless: bool) -> None:
    if not _looks_challenged(page):
        return
    if headless:
        raise RuntimeError(f"bot challenge at {page.url}; rerun without --headless")
    print(f"\n>>> The site is showing a check at {page.url}")
    print(">>> Solve it in the browser window, wait for the real page to load, then press Enter here.")
    input()
    page.wait_for_load_state("domcontentloaded")


def _filename_for(url: str, resp_headers: dict, link_text: str) -> str:
    cd = resp_headers.get("content-disposition", "")
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', cd)
    if m:
        return m.group(1)
    name = Path(urlparse(url).path).name
    if not name or "." not in name:
        ctype = resp_headers.get("content-type", "")
        ext = ".pdf" if "pdf" in ctype else ".xlsx" if "spreadsheet" in ctype else ".csv" if "csv" in ctype else ".html"
        name = (re.sub(r"\W+", "_", link_text)[:80] or "document") + ext
    return name


def _download(context, page, url: str, job: dict, link_text: str, referer: str, headless: bool) -> Path | None:
    for attempt in range(2):
        resp = context.request.get(url, headers={"Referer": referer}, timeout=120_000)
        ctype = resp.headers.get("content-type", "")
        body = resp.body()
        if resp.ok and not (ctype.startswith("text/html") and any(m.encode() in body for m in
                                                                  (b"_Incapsula_Resource", b"perfdrive"))):
            break
        # Challenge on the file URL itself: open it in the tab so the human can clear it.
        page.goto(url, wait_until="domcontentloaded")
        _wait_for_human(page, headless)
    else:
        print(f"    !! could not fetch {url} ({resp.status})")
        return None
    return save_bytes(
        config.INBOX_DIR / job["source_id"], _filename_for(url, resp.headers, link_text), body,
        {"source_id": job["source_id"], "url": url, "link_text": link_text, "referer": referer,
         "content_type": ctype.split(";")[0], "collector_job": job["id"], "http_status": resp.status},
    )


def _crawl(context, page, job: dict, headless: bool, max_pages: int | None, since: str | None) -> None:
    state_file = _state_path(job["id"])
    state = json.loads(state_file.read_text()) if state_file.exists() else {"visited": [], "downloaded": []}
    visited, downloaded = set(state["visited"]), set(state["downloaded"])
    follow = [re.compile(p) for p in job.get("follow", [])]
    download = [re.compile(p) for p in job["download"]]
    text_filter = re.compile(job["link_text"], re.I) if job.get("link_text") else None
    hosts = {urlparse(u).netloc for u in job["start_urls"]} | set(job.get("extra_hosts", []))
    queue = [u for u in job["start_urls"]]
    limit = max_pages or job.get("max_pages", 300)
    delay = job.get("delay_seconds", 2.0)
    pages = 0

    unmatched: set[str] = set()

    def save_state():
        state_file.write_text(json.dumps({"visited": sorted(visited), "downloaded": sorted(downloaded)}, indent=1))
        state_file.with_suffix(".unmatched.txt").write_text("\n".join(sorted(unmatched)))

    while queue and pages < limit:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        pages += 1
        print(f"[{pages}/{limit}] {url}")
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=90_000)
        except Exception as e:
            print(f"    !! {e}")
            continue
        _wait_for_human(page, headless)
        links = page.eval_on_selector_all(
            "a[href]", "els => els.map(e => [e.href, (e.innerText || e.title || '').trim().slice(0, 200)])")
        for href, text in links:
            href = urldefrag(href)[0]
            if urlparse(href).netloc not in hosts:
                continue
            if any(p.search(href) for p in download):
                if href in downloaded:
                    continue
                if since and (m := re.search(r"(20\d\d)", href + " " + text)) and m.group(1) < since[:4]:
                    continue
                path = _download(context, page, href, job, text, url, headless)
                if path:
                    downloaded.add(href)
                    print(f"    saved {path.name}")
                time.sleep(delay)
            elif any(p.search(href) for p in follow):
                if href in visited or href in queue or (text_filter and not text_filter.search(text + " " + href)):
                    continue
                queue.append(href)
            else:
                unmatched.add(f"{href}\t{text[:80]}")
        save_state()
        time.sleep(delay)
    save_state()
    print(f"done: {pages} pages visited this run, {len(downloaded)} documents downloaded in total "
          f"({len(queue)} pages still queued; rerun to continue)")


def _capture(context, page, job: dict) -> None:
    saved: set[str] = set()

    def on_download(dl):
        try:
            path = dl.path()
            data = Path(path).read_bytes() if path else b""
            p = save_bytes(config.INBOX_DIR / job["source_id"], dl.suggested_filename, data,
                           {"source_id": job["source_id"], "url": dl.url, "collector_job": job["id"],
                            "capture": "download"})
            saved.add(dl.url)
            print(f"  captured download {p.name}")
        except Exception as e:
            print(f"  !! download failed: {e}")

    def on_response(resp):
        ctype = resp.headers.get("content-type", "")
        if resp.url in saved or not any(ctype.startswith(t) for t in DOC_TYPES):
            return
        try:
            body = resp.body()
        except Exception:
            return
        p = save_bytes(config.INBOX_DIR / job["source_id"], _filename_for(resp.url, resp.headers, ""), body,
                       {"source_id": job["source_id"], "url": resp.url, "collector_job": job["id"],
                        "content_type": ctype.split(";")[0], "capture": "response"})
        saved.add(resp.url)
        print(f"  captured {p.name}")

    context.on("download", on_download)
    context.on("response", on_response)
    for u in job["start_urls"][1:]:
        context.new_page().goto(u)
    print("\nCapture mode: browse normally. Every PDF/spreadsheet you open or download is saved to")
    print(f"  {config.INBOX_DIR / job['source_id']}")
    input("Press Enter here when finished.\n")
    print(f"captured {len(saved)} file(s)")


def _launch(p, headless: bool):
    """Prefer the installed Google Chrome over Playwright's bundled Chromium.

    Some sites (beehive.govt.nz's Imperva) hard-block the bundled test build
    ("Error 15") even for a person driving it. Each browser keeps its own
    profile, since Chrome and Chromium profiles are not interchangeable.
    """
    opts = dict(headless=headless, accept_downloads=True, locale="en-NZ", no_viewport=True,
                ignore_default_args=["--enable-automation"])
    try:
        prof = config.PROFILE_DIR / "chrome"
        prof.mkdir(parents=True, exist_ok=True)
        return p.chromium.launch_persistent_context(str(prof), channel="chrome", **opts)
    except Exception as e:  # Chrome not installed
        print(f"(Google Chrome not found: {str(e).splitlines()[0]}; using bundled Chromium)")
        prof = config.PROFILE_DIR / "chromium"
        prof.mkdir(parents=True, exist_ok=True)
        return p.chromium.launch_persistent_context(str(prof), **opts)


def run_job(job_id: str | None, headless: bool = False, max_pages: int | None = None, since: str | None = None) -> int:
    jobs = load_jobs()
    if not job_id or job_id not in jobs:
        print("Available jobs:\n")
        for k, j in jobs.items():
            print(f"  {k:28} [{j.get('mode', 'crawl'):7}] {j.get('description', '')}")
        return 0 if not job_id else 2
    job = {"id": job_id, **jobs[job_id]}
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        context = _launch(p, headless)
        page = context.pages[0] if context.pages else context.new_page()
        if job.get("mode") == "capture":
            page.goto(job["start_urls"][0])
            _capture(context, page, job)
        else:
            _crawl(context, page, job, headless, max_pages, since)
        context.close()
    print("\nNext: python -m woi push   (copies inbox/ to the server)")
    return 0
