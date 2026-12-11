"""Byline backfill: fill in the bylines of articles stored before bylines were
recorded (Regis, 2026-12-10).

The scraper's text keeps no byline, so the only source is the publisher's page:
fetch it again (one ordinary request, the scraper's own user agent, nothing
else), read the author it declares (JSON-LD, then the author meta tags,
bylines.author_from_html) and clean it with the same rules as ingestion
(bylines.clean_byline, with every outlet's name). No model is called, so the
model box isn't needed.

Only articles fetched before `bylines_since()` with no byline and readable text
(scrape status success or fallback) are tried, newest first. The date is saved
before the first page is fetched, so filling in older bylines can't move it and
the Journalists list keeps showing a dash for the ones never found. A byline is
written only where the article still has none.

Polite: a few pages in flight at once, at most one request a second to any
site, and a site that refuses five times in a row (401, 403, 429) is left
alone for the rest of the pass. It stops for pipeline runs the same way the
summary backfill does (when a run starts, and 10 minutes before a scheduled
one); started with --keep-going it starts again by itself when the run is over.
Progress is a cursor (the last article id done), so a stop or a scheduler
restart loses nothing.

    python -m news_fetcher.byline_backfill start [--keep-going]
    python -m news_fetcher.byline_backfill stop | status | reset

The scheduler polls for a start request every 30 seconds and runs it in a
thread, like the summary backfill.
"""
import json
import logging
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlparse

import requests
from sqlalchemy import func, or_

from news_fetcher import backfill as summary_backfill

logger = logging.getLogger(__name__)

CONTROL_KEY = "byline_backfill_control_v1"
STATUS_KEY = "byline_backfill_status_v1"
CURSOR_KEY = "byline_backfill_cursor_v1"
BATCH = 200
WORKERS = 6
HOST_INTERVAL = 1.0           # seconds between two requests to one site
REFUSALS_TO_SKIP = 5          # in a row, per site, per pass
REFUSAL_CODES = {401, 403, 429}
TIMEOUT = (10, 20)
LOG_LINES_KEPT = 40
MIN_TEXT = 500                # same floor as the content checks elsewhere

_thread = None
_thread_lock = threading.Lock()


# Settings rows ----------------------------------------------------------

def _load(key):
    return summary_backfill._load(key)


def _save(key, value):
    summary_backfill._save(key, value)


def get_status():
    return _load(STATUS_KEY) or {"status": "idle"}


def get_cursor():
    value = _load(CURSOR_KEY)
    return value.get("before_id") if isinstance(value, dict) else None


def request_start(keep_going=False, requested_by="cli"):
    _save(CONTROL_KEY, {"command": "start", "keep_going": bool(keep_going),
                        "requested_by": requested_by, "requested_at": datetime.utcnow().isoformat()})


def request_stop(requested_by="cli"):
    _save(CONTROL_KEY, {"command": "stop", "requested_by": requested_by,
                        "requested_at": datetime.utcnow().isoformat()})
    status = get_status()
    if status.get("status") in ("running", "starting"):
        return
    # Not running: a stop also cancels "keep going".
    status["keep_going"] = False
    _save(STATUS_KEY, status)


def reset_cursor():
    _save(CURSOR_KEY, {})


def mark_interrupted_at_startup():
    """A scheduler restart ends a running pass; say so, keeping its cursor."""
    status = get_status()
    if status.get("status") in ("running", "starting"):
        status.update(status="stopped", stop_reason="scheduler restarted",
                      finished_at=datetime.utcnow().isoformat())
        _save(STATUS_KEY, status)


# Fetching ----------------------------------------------------------------

def host_of(url):
    return urlparse(url or "").netloc.lower().removeprefix("www.")


class Pacer:
    """At most one request per HOST_INTERVAL to any site, from any thread."""

    def __init__(self, interval=HOST_INTERVAL, clock=time.monotonic, sleep=time.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self.next_free = {}
        self.lock = threading.Lock()

    def wait(self, host):
        with self.lock:
            now = self.clock()
            start = max(now, self.next_free.get(host, 0.0))
            self.next_free[host] = start + self.interval
        if start > now:
            self.sleep(start - now)


class Refusals:
    """Refusals in a row per site, kept by the fetching threads themselves, so
    a site that has refused REFUSALS_TO_SKIP times gets no further request,
    even from pages already handed out."""

    def __init__(self, limit=REFUSALS_TO_SKIP):
        self.limit = limit
        self.in_a_row = {}
        self.lock = threading.Lock()

    def blocked(self, host):
        with self.lock:
            return self.in_a_row.get(host, 0) >= self.limit

    def record(self, host, refused):
        with self.lock:
            self.in_a_row[host] = self.in_a_row.get(host, 0) + 1 if refused else 0
            return self.in_a_row[host] == self.limit and refused


SKIPPED = "skipped"


def fetch_author(url, source_name, outlet_names, pacer, get=None, refusals=None):
    """(byline or None, HTTP status, an error name, or SKIPPED)."""
    from news_fetcher.bylines import author_from_html, clean_byline
    from news_fetcher.scraper import HEADERS_DEFAULT
    get = get or requests.get
    host = host_of(url)
    if refusals and refusals.blocked(host):
        return None, SKIPPED
    pacer.wait(host)
    if refusals and refusals.blocked(host):
        return None, SKIPPED
    try:
        response = get(url, headers=HEADERS_DEFAULT, timeout=TIMEOUT)
    except Exception as exc:
        return None, type(exc).__name__
    if refusals:
        refusals.record(host, response.status_code in REFUSAL_CODES)
    if response.status_code != 200 or not response.text:
        return None, response.status_code
    raw = author_from_html(response.text, source_name)
    return (clean_byline(raw, source_name, outlet_names) if raw else None), 200


# Selection ---------------------------------------------------------------

def candidates_query(since, before_id=None):
    """Articles fetched before bylines were recorded, with readable text and
    no byline, newest id first."""
    from aggregator.models import Article
    query = (Article.query
             .filter(Article.fetched_at < since,
                     or_(Article.author.is_(None), Article.author == ""),
                     Article.scrape_status.in_(("success", "fallback")),
                     func.length(Article.content) >= MIN_TEXT))
    if before_id:
        query = query.filter(Article.id < before_id)
    return query.order_by(Article.id.desc())


# The pass ----------------------------------------------------------------

class _Stop(Exception):
    pass


class _Reporter:
    def __init__(self, keep_going):
        self.lines = deque(maxlen=LOG_LINES_KEPT)
        self.started = time.monotonic()
        self.status = {
            "status": "starting", "keep_going": bool(keep_going),
            "started_at": datetime.utcnow().isoformat(), "finished_at": None,
            "stop_reason": None, "remaining": None,
            "counts": {"tried": 0, "found": 0, "no byline on page": 0, "refused": 0,
                       "failed": 0, "skipped (site refusing)": 0},
            "skipped_hosts": [],
        }

    def log(self, line):
        logger.info("[Byline backfill] %s", line)
        self.lines.append(f"{datetime.now(summary_backfill.SCHEDULE_TIMEZONE):%H:%M:%S} {line}")
        self.save()

    def save(self, **fields):
        self.status.update(fields)
        self.status["log"] = list(self.lines)
        self.status["updated_at"] = datetime.utcnow().isoformat()
        self.status["minutes"] = round((time.monotonic() - self.started) / 60, 1)
        _save(STATUS_KEY, self.status)


def _check_stop(report):
    now = datetime.now(summary_backfill.SCHEDULE_TIMEZONE)
    upcoming = summary_backfill.next_run_after(now, summary_backfill._schedule_hours())
    command = (_load(CONTROL_KEY) or {}).get("command")
    run_active = summary_backfill.run_is_active(_load(summary_backfill.FETCH_RUN_STATUS_KEY))
    reason = summary_backfill.stop_reason(now, summary_backfill.stop_time(upcoming), upcoming, command, run_active)
    if reason:
        raise _Stop(reason)


def run_pass(keep_going=False, get=None, pacer=None, workers=WORKERS):
    """One pass from the saved cursor until done or told to stop."""
    from aggregator import db
    from aggregator.blueprints.admin.search_page import bylines_since
    from aggregator.models import Article, Outlet
    report = _Reporter(keep_going)
    pacer = pacer or Pacer()
    try:
        _save(CONTROL_KEY, {})   # a stale "stop" mustn't end this pass at once
        since = bylines_since()  # saved now, before any byline is filled in
        if since is None:
            report.log("No article has a byline yet, so there's no boundary to fill in before.")
            report.save(status="finished", finished_at=datetime.utcnow().isoformat())
            return report.status
        outlet_names = {name.lower() for (name,) in db.session.query(Outlet.name) if name}
        before_id = get_cursor()
        remaining = candidates_query(since, before_id).count()
        report.save(status="running", remaining=remaining, since=since.isoformat())
        report.log(f"Starting: {remaining:,} articles fetched before {since:%Y-%m-%d} to try, newest first.")
        refusals = Refusals()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            while True:
                _check_stop(report)
                batch = candidates_query(since, before_id).limit(BATCH).all()
                if not batch:
                    break
                jobs = {pool.submit(fetch_author, a.url, a.source, outlet_names, pacer, get, refusals): a
                        for a in batch}
                for future, article in jobs.items():
                    name, outcome = future.result()
                    counts = report.status["counts"]
                    host = host_of(article.url)
                    if outcome == SKIPPED:
                        counts["skipped (site refusing)"] += 1
                        continue
                    counts["tried"] += 1
                    if outcome in REFUSAL_CODES:
                        counts["refused"] += 1
                        if refusals.blocked(host) and host not in report.status["skipped_hosts"]:
                            report.status["skipped_hosts"].append(host)
                            report.log(f"Leaving {host} alone for this pass: refused {REFUSALS_TO_SKIP} times in a row.")
                        continue
                    if outcome != 200:
                        counts["failed"] += 1
                    elif name:
                        counts["found"] += 1
                        # Only where it still has none (a run may have filled it).
                        Article.query.filter(Article.id == article.id,
                                             or_(Article.author.is_(None), Article.author == "")).update(
                            {Article.author: name[:300]}, synchronize_session=False)
                    else:
                        counts["no byline on page"] += 1
                before_id = batch[-1].id
                db.session.commit()
                _save(CURSOR_KEY, {"before_id": before_id, "updated_at": datetime.utcnow().isoformat()})
                remaining = max(0, remaining - len(batch))
                c = report.status["counts"]
                report.save(remaining=remaining)
                report.log(f"{c['tried']:,} tried, {c['found']:,} bylines found, {remaining:,} to go.")
        report.save(status="finished", finished_at=datetime.utcnow().isoformat(), remaining=0, keep_going=False)
        report.log("Finished: every older article has been tried.")
    except _Stop as stop:
        db.session.rollback()
        report.save(status="stopped", stop_reason=str(stop), finished_at=datetime.utcnow().isoformat())
        report.log(f"Stopped: {stop}.")
    except Exception as exc:
        db.session.rollback()
        logger.exception("[Byline backfill] failed")
        report.save(status="failed", stop_reason=str(exc)[:200], finished_at=datetime.utcnow().isoformat())
    return report.status


def wants_restart(status, run_active, stop_window):
    """Start again by itself: started with keep_going, stopped only by a
    pipeline run, that run over, and not already within the next run's window."""
    return (bool(status.get("keep_going"))
            and summary_backfill.stopped_by_run(status)
            and not run_active and not stop_window)


def poll(app):
    """Scheduler job, every 30 s: start a requested pass in its own thread, or
    restart a keep-going pass once the run that stopped it is over."""
    global _thread
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return
        with app.app_context():
            control = _load(CONTROL_KEY) or {}
            keep_going = None
            if control.get("command") == "start":
                _save(CONTROL_KEY, {})
                keep_going = bool(control.get("keep_going"))
            else:
                status = get_status()
                now = datetime.now(summary_backfill.SCHEDULE_TIMEZONE)
                upcoming = summary_backfill.next_run_after(now, summary_backfill._schedule_hours())
                stop_at = summary_backfill.stop_time(upcoming)
                run_active = summary_backfill.run_is_active(_load(summary_backfill.FETCH_RUN_STATUS_KEY))
                if wants_restart(status, run_active, bool(stop_at and now >= stop_at)):
                    keep_going = True
            if keep_going is None:
                return

        def target():
            with app.app_context():
                run_pass(keep_going=keep_going)

        _thread = threading.Thread(target=target, name="byline-backfill", daemon=True)
        _thread.start()


# Command line -------------------------------------------------------------

def _print_status(status):
    print(f"Status: {status.get('status')}" + (f" ({status['stop_reason']})" if status.get("stop_reason") else ""))
    if status.get("counts"):
        print("  " + ", ".join(f"{k}: {v:,}" for k, v in status["counts"].items()))
    if status.get("remaining") is not None:
        print(f"  remaining: {status['remaining']:,}   keep going: {bool(status.get('keep_going'))}")
    if status.get("skipped_hosts"):
        print("  sites left alone: " + ", ".join(status["skipped_hosts"]))
    for line in (status.get("log") or [])[-5:]:
        print("  " + line)


def main(argv):
    from aggregator.app import create_app
    command = argv[0] if argv else "status"
    app = create_app()
    with app.app_context():
        if command == "start":
            request_start(keep_going="--keep-going" in argv)
            print("Start requested; the scheduler picks it up within 30 seconds.")
        elif command == "stop":
            request_stop()
            print("Stop requested.")
        elif command == "reset":
            reset_cursor()
            print("Cursor cleared: the next pass starts again from the newest article.")
        elif command == "status":
            _print_status(get_status())
        else:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
