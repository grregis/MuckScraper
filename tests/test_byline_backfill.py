"""Byline backfill (news_fetcher/byline_backfill.py): which articles it tries,
what it writes, how it treats refusing sites, and how it stops for runs."""
import json
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from news_fetcher import byline_backfill as bb

SINCE = datetime(2026, 10, 24, 21, 0)
OLD = SINCE - timedelta(days=20)
TEXT = "x" * 600


@pytest.fixture()
def app():
    from aggregator import create_app, db
    with patch.dict("os.environ", SECRET_KEY="byline-fixture", DATABASE_URL="sqlite://"):
        app = create_app()
    app.config.update(TESTING=True)
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


def _article(n, url, **kw):
    from aggregator.models import Article
    fields = dict(title=f"Article {n}", url=url, source="Example News", fetched_at=OLD,
                  date=OLD, content=TEXT, scrape_status="success")
    fields.update(kw)
    return Article(**fields)


class _Page:
    def __init__(self, status, text=""):
        self.status_code, self.text = status, text


JSONLD = '<script type="application/ld+json">{"@type": "NewsArticle", "author": {"@type": "Person", "name": "Jane Doe"}}</script>'
META = '<meta name="author" content="By John Roe">'
OUTLET_ONLY = '<meta name="author" content="Fox News">'


def _seed():
    from aggregator import db
    from aggregator.models import AppSetting, Outlet
    db.session.add(Outlet(name="Fox News"))
    # As in production: the boundary was saved when the Journalists list was
    # first opened, before any backfill.
    db.session.add(AppSetting(key="bylines_recorded_since_v1", value=SINCE.isoformat()))
    rows = [
        _article(1, "https://a.example/one"),                                       # JSON-LD byline
        _article(2, "https://b.example/two"),                                       # meta byline
        _article(3, "https://c.example/three"),                                     # page names an outlet only
        _article(4, "https://d.example/four"),                                      # no byline on the page
        _article(5, "https://e.example/five", author="Already Here"),               # has one: not tried
        _article(6, "https://f.example/six", content="short"),                      # unreadable: not tried
        _article(7, "https://g.example/seven", scrape_status="blocked"),            # blocked: not tried
        _article(8, "https://h.example/eight", fetched_at=SINCE + timedelta(days=1)),  # recorded era: not tried
        _article(9, "https://i.example/first-with-byline", fetched_at=SINCE, author="First Byline"),
    ]
    db.session.add_all(rows)
    db.session.commit()
    return {r.url: r.id for r in rows}


PAGES = {
    "https://a.example/one": _Page(200, JSONLD),
    "https://b.example/two": _Page(200, META),
    "https://c.example/three": _Page(200, OUTLET_ONLY),
    "https://d.example/four": _Page(200, "<html><p>no byline</p></html>"),
}


def _fake_get(url, headers=None, timeout=None):
    return PAGES.get(url, _Page(404))


class _NoWait:
    def wait(self, host):
        pass


def test_pacer_spaces_requests_per_site():
    now = [0.0]
    slept = []
    pacer = bb.Pacer(interval=1.0, clock=lambda: now[0], sleep=slept.append)
    pacer.wait("a.example")
    pacer.wait("b.example")            # another site: no wait
    pacer.wait("a.example")            # same site: a second later
    pacer.wait("a.example")
    assert slept == [1.0, 2.0]


def test_candidates_are_older_readable_articles_without_a_byline(app):
    ids = _seed()
    got = [a.url for a in bb.candidates_query(SINCE)]
    assert got == ["https://d.example/four", "https://c.example/three", "https://b.example/two", "https://a.example/one"]
    assert [a.url for a in bb.candidates_query(SINCE, before_id=ids["https://c.example/three"])] == [
        "https://b.example/two", "https://a.example/one"]


def test_pass_fills_bylines_and_keeps_the_boundary(app):
    from aggregator.models import AppSetting, Article
    ids = _seed()
    status = bb.run_pass(get=_fake_get, pacer=_NoWait(), workers=2)
    assert status["status"] == "finished"
    author = {a.url: a.author for a in Article.query}
    assert author["https://a.example/one"] == "Jane Doe"
    assert author["https://b.example/two"] == "John Roe"
    assert author["https://c.example/three"] is None          # an outlet's name isn't a person
    assert author["https://d.example/four"] is None
    assert author["https://e.example/five"] == "Already Here"
    assert status["counts"] == {"tried": 4, "found": 2, "no byline on page": 2, "refused": 0,
                                "failed": 0, "skipped (site refusing)": 0}
    # The "recorded since" date was saved from the first real byline, and
    # backfilling older ones didn't move it.
    saved = AppSetting.query.filter_by(key="bylines_recorded_since_v1").one().value
    assert saved == SINCE.isoformat()
    assert bb.get_cursor() == ids["https://a.example/one"]
    # Nothing left: a second pass finishes at once.
    assert bb.run_pass(get=_fake_get, pacer=_NoWait())["counts"]["tried"] == 0


def test_a_refusing_site_is_left_alone_after_five(app):
    from aggregator import db
    for n in range(8):
        db.session.add(_article(100 + n, f"https://refuser.example/{n}"))
    db.session.add(_article(200, "https://i.example/first", fetched_at=SINCE, author="First Byline"))
    db.session.commit()
    calls = []

    def refuse(url, headers=None, timeout=None):
        calls.append(url)
        return _Page(403)

    with patch.object(bb, "BATCH", 4):
        status = bb.run_pass(get=refuse, pacer=_NoWait(), workers=1)
    assert status["skipped_hosts"] == ["refuser.example"]
    assert len(calls) == 5 and status["counts"]["refused"] == 5
    assert status["counts"]["skipped (site refusing)"] == 3


def test_stops_when_a_run_starts_and_restarts_after_it_with_keep_going(app):
    from news_fetcher import backfill
    _seed()
    backfill._save(backfill.FETCH_RUN_STATUS_KEY, {"status": "running", "started_at": datetime.utcnow().isoformat()})
    status = bb.run_pass(keep_going=True, get=_fake_get, pacer=_NoWait())
    assert status["status"] == "stopped" and status["stop_reason"] == "a pipeline run started"
    assert status["counts"]["tried"] == 0
    assert bb.wants_restart(status, run_active=True, stop_window=False) is False
    assert bb.wants_restart(status, run_active=False, stop_window=False) is True
    assert bb.wants_restart(status, run_active=False, stop_window=True) is False
    assert bb.wants_restart({**status, "keep_going": False}, run_active=False, stop_window=False) is False


def test_stop_request_and_cursor_reset(app):
    _seed()
    bb.request_stop()
    assert bb.get_status().get("keep_going") is False
    bb._save(bb.CURSOR_KEY, {"before_id": 3})
    bb.reset_cursor()
    assert bb.get_cursor() is None


def test_scheduler_restart_marks_a_running_pass_stopped(app):
    bb._save(bb.STATUS_KEY, {"status": "running", "keep_going": True})
    bb.mark_interrupted_at_startup()
    status = bb.get_status()
    assert status["status"] == "stopped" and status["stop_reason"] == "scheduler restarted"
    assert bb.wants_restart(status, run_active=False, stop_window=False) is False
