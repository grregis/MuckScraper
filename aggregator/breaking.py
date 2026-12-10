"""Breaking News: RSS headlines before anything scrapes them.

When it is switched on (Settings › Breaking News, or BREAKING_NEWS_ENABLED in
.env), the scheduler polls the general RSS feeds every few minutes
(news_fetcher/breaking_feed.py) and stores each headline as a FeedEntry. No
page is scraped and no model is called. An event several outlets report at
once is flagged `is_breaking`, as is one a feed marks ("BREAKING:", "LIVE:")
that at least two outlets carry.

Catch-up ("Collect headlines between runs", FEED_CATCH_UP_ENABLED) uses the
same poller for a different job: busy feeds list only their last hour or two
of stories, so a run every few hours misses most of them. With it on, the
poller runs even while the bar is off, keeps each headline's description and
byline, and every run ingests the ones that aren't articles yet
(news_fetcher/feed_catchup.py).

This module holds the settings, the storage and the cleanup. The settings are
saved as one JSON AppSetting and fall back to the environment variable of the
same name, then to the default, like the other switches that can be set in
either place.
"""
import json
import logging
import os
from datetime import datetime, timedelta
from urllib.parse import urlparse, urlunparse

from sqlalchemy.exc import IntegrityError

from aggregator.models import AppSetting, FeedEntry, db

logger = logging.getLogger(__name__)

SETTINGS_KEY = "breaking_news_settings"

# How long a headline can count as breaking, from when it was published: how
# far back the Headlines bar reaches.
WINDOW = timedelta(hours=12)
# How many events the bar shows.
BAR_SIZE = 3
# Entries are kept this long, then deleted.
KEEP = timedelta(days=3)
# A feed-marked headline ("BREAKING:") still needs this many outlets.
MIN_MARKED_OUTLETS = 2

# name: (environment variable, default, lowest, highest). "enabled" and
# "catch_up" are flags.
FIELDS = {
    "enabled": ("BREAKING_NEWS_ENABLED", False, None, None),
    "catch_up": ("FEED_CATCH_UP_ENABLED", False, None, None),
    "poll_minutes": ("BREAKING_POLL_MINUTES", 10, 1, 1440),
    "min_outlets": ("BREAKING_MIN_OUTLETS", 3, 2, 20),
    "span_minutes": ("BREAKING_SPAN_MINUTES", 90, 10, 720),
}
FLAGS = ("enabled", "catch_up")
_TRUE_WORDS = ("1", "true", "yes", "on")


def _saved():
    row = AppSetting.query.filter_by(key=SETTINGS_KEY).first()
    db.session.commit()  # end the read's transaction: this runs in a long-lived process
    if row is None:
        return {}
    try:
        value = json.loads(row.value)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _clean(name, value):
    """`value` as the setting's type, or None when it isn't usable."""
    _, _, low, high = FIELDS[name]
    if name in FLAGS:
        return value if isinstance(value, bool) else None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None


def settings():
    """{name: {"value", "source": "admin" | "env" | "default"}} for each setting."""
    saved = _saved()
    result = {}
    for name, (env_name, default, _, _) in FIELDS.items():
        value = _clean(name, saved.get(name)) if name in saved else None
        if value is not None:
            result[name] = {"value": value, "source": "admin"}
            continue
        raw = os.environ.get(env_name, "").strip()
        if raw:
            value = raw.lower() in _TRUE_WORDS if name in FLAGS else _clean(name, raw)
            if value is not None:
                result[name] = {"value": value, "source": "env"}
                continue
        result[name] = {"value": default, "source": "default"}
    return result


def current():
    """{name: value} of the settings in force."""
    return {name: entry["value"] for name, entry in settings().items()}


def save(values):
    """Save the settings in `values` ({name: value}); anything unusable raises
    ValueError. Commits."""
    saved = _saved()
    for name, value in values.items():
        cleaned = _clean(name, value)
        if cleaned is None:
            raise ValueError(name)
        saved[name] = cleaned
    payload = json.dumps(saved)
    row = AppSetting.query.filter_by(key=SETTINGS_KEY).first()
    if row is None:
        db.session.add(AppSetting(key=SETTINGS_KEY, value=payload))
    else:
        row.value = payload
    db.session.commit()


def reset():
    """Forget the saved settings, so .env (then the defaults) decide again."""
    AppSetting.query.filter_by(key=SETTINGS_KEY).delete()
    db.session.commit()


def enabled():
    return current()["enabled"]


def polling_wanted(values=None):
    """Whether the poller should run: for the Breaking News bar, catch-up, or both."""
    values = values or current()
    return values["enabled"] or values["catch_up"]


# Storing (the poller) ---------------------------------------------------

def normalize_url(url):
    """The same key ingestion stores Article.url under: no query or fragment."""
    try:
        parsed = urlparse(url)
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    except Exception:
        return url


def store_headlines(articles, feed_url, now=None):
    """Store feed article dicts as FeedEntries, skipping URLs already stored and
    anything older than KEEP. Returns how many were new. Commits."""
    now = now or datetime.utcnow()
    rows = {}
    for a in articles:
        title = (a.get("title") or "").strip()
        link = (a.get("url") or "").strip()
        if not title or not link or len(link) > 2000:
            continue
        published = a.get("published_at") or now
        if published > now:
            published = now
        if published < now - KEEP:
            continue
        url = normalize_url(link)[:2000]
        rows.setdefault(url, FeedEntry(
            url=url, link=link, title=title[:500],
            source_name=(a.get("source_name") or urlparse(link).netloc or "Unknown")[:200],
            feed_url=(feed_url or "")[:2000] or None,
            image_url=(a.get("image_url") or "")[:2000] or None,
            description=(a.get("description") or None),
            author=(a.get("author") or "")[:300] or None,
            published_at=published, first_seen_at=now))
    if not rows:
        return 0
    stored = {url for (url,) in db.session.query(FeedEntry.url).filter(FeedEntry.url.in_(list(rows)))}
    fresh = [row for url, row in rows.items() if url not in stored]
    if not fresh:
        return 0
    try:
        db.session.add_all(fresh)
        db.session.commit()
        return len(fresh)
    except IntegrityError:
        # Another process stored one of them in between; keep the rest.
        db.session.rollback()
        added = 0
        for row in fresh:
            try:
                with db.session.begin_nested():
                    db.session.add(FeedEntry(
                        url=row.url, link=row.link, title=row.title, source_name=row.source_name,
                        feed_url=row.feed_url, image_url=row.image_url,
                        description=row.description, author=row.author,
                        published_at=row.published_at, first_seen_at=row.first_seen_at))
                added += 1
            except IntegrityError:
                pass
        db.session.commit()
        return added


def prune(now=None):
    """Delete entries first seen more than KEEP ago. Commits; returns how many."""
    now = now or datetime.utcnow()
    count = FeedEntry.query.filter(FeedEntry.first_seen_at < now - KEEP).delete(synchronize_session=False)
    db.session.commit()
    return count


# Reading ----------------------------------------------------------------

def bar_entries(limit=BAR_SIZE, now=None):
    """The newest breaking entries, one per event, for the Headlines bar. Empty
    while Breaking News is off."""
    if not enabled():
        return []
    now = now or datetime.utcnow()
    return (FeedEntry.query
            .filter(FeedEntry.is_breaking.is_(True), FeedEntry.published_at >= now - WINDOW)
            .order_by(FeedEntry.published_at.desc(), FeedEntry.id.desc())
            .limit(limit).all())
