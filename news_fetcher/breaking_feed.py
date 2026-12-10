"""The Breaking News poller: reads the general RSS feeds every few minutes and
stores their headlines as FeedEntries (aggregator/breaking.py). Headlines
only: no scraping, no model call, no Google News link lookups (a Google News
search feed is skipped). Conditional GETs keep it light, and a feed that
ignores them but sends the same bytes is not parsed again.

Then it decides which recent entries are breaking. An event counts when
`min_outlets` or more different outlets carry it within `span_minutes`
(matched on shared title words, like the story grouper's quick check), or when
a feed marks it ("BREAKING:", "LIVE:", "Developing", "Live updates") and at
least two outlets carry it, and it doesn't match a story we already had before
the event began. Each event shows once, as the entry that reported it first.

Headlines the pipeline would refuse (ingestion blocks, betting and gambling,
promos, opinion, roundups) are neither stored nor counted, so the existing
filters apply instead of a second set.

Off unless Breaking News or catch-up is switched on (Settings › Breaking
News, BREAKING_NEWS_ENABLED or FEED_CATCH_UP_ENABLED). With only catch-up on
it collects headlines but flags nothing. The scheduler calls run_if_due()
every minute; it polls when the interval has passed, so a changed setting
applies without a restart.
"""
import hashlib
import logging
import re
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse

import feedparser
import requests
from sqlalchemy.orm import defer

from aggregator import breaking
from aggregator.models import FeedEntry, RssFeed, Story, db
from news_fetcher import google_news

logger = logging.getLogger(__name__)

# Stories this old or newer, made before an event began, mean it isn't new.
STORY_LOOKBACK = timedelta(hours=24)
MAX_ENTRIES_PER_FEED = 30
FEED_TIMEOUT = (10, 20)  # (connect, read) seconds

_MARKER = re.compile(r"^\s*(breaking(\s+news)?|live|developing|just in)\b\s*[:|\-–—]|\blive updates\b", re.I)

# feed URL -> (etag, modified, body hash), for conditional GETs and for feeds
# that ignore them but send the same bytes. Per process.
_validators = {}
# One session for the poller: many feeds every few minutes, several on the
# same hosts, so connections (and their TLS handshakes) are reused.
_session = None
_last_poll = None
_last_prune = None


def _http():
    global _session
    if _session is None:
        _session = requests.Session()
    return _session


# low_value_article_reason() results Breaking keeps: live blogs and video
# pages of a news event are what it is looking for, even though the pipeline
# skips them as articles. Shopping and stock-tip pages (LOW_VALUE_URL_PREFIXES)
# are still dropped; they share the "low_value_url" reason.
_KEPT_REASONS = {"low_value_title", "low_value_url", "video_asset"}


def is_junk(title, url, blocked_sources=(), blocked_title_keywords=()):
    """Whether Breaking should ignore a headline: it matches an active
    ingestion block (Settings › Ingestion blocklist) or is content the
    pipeline refuses as news. The block lists are those of
    get_ingestion_blocks()."""
    from aggregator.article_signals import LOW_VALUE_URL_PREFIXES, low_value_article_reason
    if any(blocked in (url or "").lower() for blocked in blocked_sources):
        return True
    if any(keyword in (title or "").lower() for keyword in blocked_title_keywords):
        return True
    reason = low_value_article_reason(title, url)
    if reason == "low_value_url":
        parsed = urlparse(url or "")
        host_path = parsed.netloc.lower().removeprefix("www.") + parsed.path.lower()
        return any(host_path.startswith(prefix) for prefix in LOW_VALUE_URL_PREFIXES)
    return bool(reason) and reason not in _KEPT_REASONS


def is_marked(title):
    return bool(_MARKER.search(title or ""))


def _tokens(title):
    from news_fetcher.story_grouper import normalize_title_tokens
    return normalize_title_tokens(_MARKER.sub("", title or ""))


def cluster(entries, span):
    """Group entries (oldest first) into events: a list of lists of entries,
    each list's first entry having reported it first. Two headlines are one
    event when they share three or more title words and at least 40% of the
    shorter one's words (looser than titles_are_near_duplicates: outlets word
    a breaking event differently, but share its names and nouns), and the
    later one is within `span` of the event's first.

    Entries are visited oldest first, so events begin in time order and the
    ones still open to an entry (their first entry less than `span` older) are
    a suffix of the list: `start` moves past the closed ones. A token index
    over the members finds those sharing three or more words with the entry,
    instead of testing every member of every event in the window."""
    events = []        # [[(entry, tokens)]]
    members = []       # member id -> (event index, token count)
    index = {}         # token -> [member id]
    start = 0
    for entry in sorted(entries, key=lambda e: (e.published_at, e.id or 0)):
        tokens = _tokens(entry.title)
        while start < len(events) and entry.published_at - events[start][0][0].published_at > span:
            start += 1
        shared = {}
        for token in tokens:
            for member in index.get(token, ()):
                shared[member] = shared.get(member, 0) + 1
        found = None
        for member, count in shared.items():
            event_no, size = members[member]
            if event_no < start or count < 3:
                continue
            if count / max(1, min(len(tokens), size)) >= 0.4 and (found is None or event_no < found):
                found = event_no
        if found is None:
            found = len(events)
            events.append([])
        events[found].append((entry, tokens))
        member = len(members)
        members.append((found, len(tokens)))
        for token in tokens:
            index.setdefault(token, []).append(member)
    return [[e for e, _ in event] for event in events]


def _outlet_key(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


class _StoryTokens:
    """The recent stories' headlines and titles, tokenised once per poll and
    indexed by word, so an event is compared only with the stories that share
    three or more words with it."""

    def __init__(self, stories):
        self.sets = []      # [(created_at, tokens)] per headline / title
        self.index = {}     # token -> [position in sets]
        for title, headline, created_at in stories:
            for text in (headline, title):
                if not text:
                    continue
                tokens = _tokens(text)
                for token in tokens:
                    self.index.setdefault(token, []).append(len(self.sets))
                self.sets.append((created_at, tokens))

    def covers(self, tokens, published_at):
        """Whether a story made before `published_at` covers the event."""
        shared = {}
        for token in tokens:
            for pos in self.index.get(token, ()):
                shared[pos] = shared.get(pos, 0) + 1
        for pos, count in shared.items():
            if count < 3:
                continue
            created_at, story_tokens = self.sets[pos]
            if created_at and created_at >= published_at:
                continue
            if count / max(1, min(len(tokens), len(story_tokens))) >= 0.4:
                return True
        return False


def _block_lists():
    from news_fetcher.fetch_and_store_articles.ingestion import get_ingestion_blocks
    return get_ingestion_blocks()


# entry id -> whether is_junk() said so, under the blocks it was asked with.
# An entry's title and URL never change, so it is asked again only when a
# blocklist rule has.
_junk_verdicts = {"signature": None, "by_id": {}}


def _junk_cached(entry, blocks):
    signature = (tuple(blocks[0]), tuple(blocks[1]))
    if _junk_verdicts["signature"] != signature:
        _junk_verdicts["signature"] = signature
        _junk_verdicts["by_id"] = {}
    verdicts = _junk_verdicts["by_id"]
    if entry.id not in verdicts:
        verdicts[entry.id] = is_junk(entry.title, entry.link, *blocks)
    return verdicts[entry.id]


def mark_breaking(now=None, min_outlets=None, span_minutes=None):
    """Recompute outlet_count, cluster_id and is_breaking for recent entries.
    Commits; returns how many events are breaking."""
    now = now or datetime.utcnow()
    if min_outlets is None or span_minutes is None:
        values = breaking.current()
        min_outlets = min_outlets or values["min_outlets"]
        span_minutes = span_minutes or values["span_minutes"]
    span = timedelta(minutes=span_minutes)
    since = now - breaking.WINDOW - span
    blocks = _block_lists()
    # The image column isn't used here; leave it in the database.
    rows = FeedEntry.query.options(defer(FeedEntry.image_url)).filter(FeedEntry.published_at >= since).all()
    # Entries that left the window no longer need their verdict kept.
    live = {e.id for e in rows}
    for stale in [i for i in _junk_verdicts["by_id"] if i not in live]:
        del _junk_verdicts["by_id"][stale]
    entries = []
    for e in rows:
        # Stored before a block was added, or before the filter existed.
        if _junk_cached(e, blocks):
            e.is_breaking = False
            e.cluster_id = None
            continue
        entries.append(e)
    stories = None  # tokenised on the first event that needs it
    flagged = 0
    for event in cluster(entries, span):
        first = event[0]
        outlets = {_outlet_key(e.source_name) for e in event}
        is_event = (len(outlets) >= min_outlets
                    or (len(outlets) >= breaking.MIN_MARKED_OUTLETS and any(is_marked(e.title) for e in event)))
        recent = first.published_at >= now - breaking.WINDOW
        if is_event and recent and stories is None:
            stories = _StoryTokens(
                Story.query.with_entities(Story.title, Story.headline, Story.created_at)
                .filter(Story.created_at >= since - STORY_LOOKBACK).all())
        is_breaking = (is_event and recent
                       and not stories.covers(_tokens(first.title), first.published_at))
        for e in event:
            e.cluster_id = first.id
            e.outlet_count = len(outlets)
            e.is_breaking = is_breaking and e is first
        flagged += int(is_breaking)
    db.session.commit()
    return flagged


# Reading feeds ----------------------------------------------------------

def read_headlines(url, etag=None, modified=None, body_hash=None):
    """One conditional GET of a feed. Returns (articles or None, etag,
    modified, body hash); None for the articles means nothing changed (304, or
    the same bytes as last time). Raises on an HTTP error or a stalled server."""
    from news_fetcher.fetch_and_store_articles import normalize_source_name
    from news_fetcher.bylines import feed_entry_author
    from news_fetcher.rss_fetcher import _extract_image, _parse_published
    headers = {"User-Agent": feedparser.USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    response = _http().get(url, headers=headers, timeout=FEED_TIMEOUT)
    if response.status_code == 304:
        return None, etag, modified, body_hash
    response.raise_for_status()
    digest = hashlib.sha1(response.content).hexdigest()
    etag, modified = response.headers.get("ETag"), response.headers.get("Last-Modified")
    if digest == body_hash:
        return None, etag, modified, digest
    feed = feedparser.parse(response.content, response_headers={k.lower(): v for k, v in response.headers.items()})
    host = urlparse(url).netloc
    source_name = normalize_source_name((feed.feed.get("title") if feed.feed else None) or host)
    articles = []
    for entry in feed.entries[:MAX_ENTRIES_PER_FEED]:
        title = (entry.get("title") or "").strip()
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue
        articles.append({
            "title": title, "url": link, "source_name": source_name,
            "published_at": _parse_published(entry), "image_url": _extract_image(entry),
            # Kept for catch-up, which ingests the entry as the run's RSS fetch would.
            "description": entry.get("summary", "") or entry.get("description", "") or None,
            "author": feed_entry_author(entry),
        })
    return articles, etag, modified, digest


def poll_feeds(now=None, flag=True):
    """Read every enabled general feed, store new headlines, flag breaking
    events (unless `flag` is false: catch-up only) and prune old entries.
    Returns a small metrics dict."""
    now = now or datetime.utcnow()
    blocks = _block_lists()
    feeds = {row.url for row in RssFeed.query.filter_by(bucket="general", enabled=True).all()}
    skipped = {url for url in feeds if google_news.is_google_news_feed(url)}
    metrics = {"feeds": len(feeds) - len(skipped), "unchanged": 0, "failed": 0, "new": 0}
    for url in sorted(feeds - skipped):
        etag, modified, body_hash = _validators.get(url, (None, None, None))
        try:
            articles, etag, modified, body_hash = read_headlines(url, etag, modified, body_hash)
        except Exception as e:
            db.session.rollback()
            metrics["failed"] += 1
            logger.warning("[Breaking] %s failed: %s", url[:60], e)
            continue
        _validators[url] = (etag, modified, body_hash)
        if articles is None:
            metrics["unchanged"] += 1
            continue
        articles = [a for a in articles if not is_junk(a["title"], a["url"], *blocks)]
        metrics["new"] += breaking.store_headlines(articles, url, now)
    metrics["breaking"] = mark_breaking(now) if flag else 0
    breaking.prune(now)
    logger.info("[Breaking] Polled %(feeds)s feeds: %(new)s new headlines, %(unchanged)s unchanged, "
                "%(failed)s failed, %(breaking)s breaking", metrics)
    return metrics


def run_if_due(now_monotonic=None):
    """The scheduler's once-a-minute job. Does nothing while Breaking News and
    catch-up are both off (apart from clearing out old entries, hourly);
    otherwise polls when the interval has passed since the last poll."""
    global _last_poll, _last_prune
    clock = now_monotonic if now_monotonic is not None else time.monotonic()
    values = breaking.current()
    if not breaking.polling_wanted(values):
        _last_poll = None
        if _last_prune is None or clock - _last_prune >= 3600:
            _last_prune = clock
            breaking.prune()
        return None
    if _last_poll is not None and clock - _last_poll < values["poll_minutes"] * 60 - 5:
        return None
    _last_poll = clock
    return poll_feeds(flag=values["enabled"])
