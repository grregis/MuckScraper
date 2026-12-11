"""Catch-up: ingest the headlines the poller collected between runs.

Busy feeds list only their last hour or two of stories: the New York Post's 25
entries covered about 40 minutes, Fox News's 2.4 hours, the Washington
Examiner's 1.5 (measured 2026-12-10). A run every few hours reads each feed
once, so it never saw most of them: of 2,244 headlines the poller collected in
42 hours, 1,005 never became articles.

With catch-up on (Settings › Breaking News › Collect headlines between runs,
or FEED_CATCH_UP_ENABLED), the headline poller (news_fetcher/breaking_feed.py)
reads the general feeds every few minutes and keeps each headline, with the
feed's description and byline, as a FeedEntry. Every run, right after its own
RSS fetch, calls ingest_polled_headlines(): the entries that aren't articles
yet go through store_articles() exactly as the run's fetch would have sent
them (same topic label per feed, same blocks and filters, scraping, outlet,
grouping), and every entry it looked at is marked `ingested_at` so a refused
one isn't tried again.

No model call happens here beyond what ingestion does for any article.

Catch-up leaves out sports, celebrity and lifestyle sections (Regis,
2026-12-11). The busy feeds are general feeds that carry a whole site: of the
551 articles the first catch-up stored, 306 were sports or gossip, mostly the
New York Post's sports pages and Page Six. Those entries are marked looked at
without being ingested (counted as `catchup_section`). The run's own fetch is
unchanged: it still stores whatever its feeds list at run time.
"""
import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from aggregator.models import Article, FeedEntry, RssFeed, db

logger = logging.getLogger(__name__)

# Entries first seen longer ago than this are left alone: the first run after
# catch-up is switched on doesn't ingest three days of old headlines.
MAX_AGE = timedelta(hours=30)
# store_articles() is called per feed in batches of this size.
BATCH = 50

# First path section (after an optional /yyyy/mm/dd/) that catch-up leaves out.
# Measured on the first catch-up (2026-12-11): these sections were 95% sports
# or celebrity/lifestyle; news sections (us-news, politics, business, health,
# world-news) were mostly news and stay in.
SKIP_SECTIONS = frozenset({
    "sports", "sport", "outkick-sports", "lifestyle", "entertainment", "style",
    "celebrity-news", "hollywood", "travel", "real-estate", "fashion", "food",
    "shopping", "horoscopes",
})
# Hosts that are all celebrity/lifestyle (the New York Post's feed carries them).
SKIP_HOSTS = frozenset({"pagesix.com", "decider.com"})
_DATE_PREFIX = re.compile(r"^\d{4}/\d{2}/\d{2}/")


def skipped_section(url):
    """True for an entry in a sports/celebrity/lifestyle section or host."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host in SKIP_HOSTS:
        return True
    path = _DATE_PREFIX.sub("", parts.path.lstrip("/"))
    first = path.split("/", 1)[0].lower()
    return first in SKIP_SECTIONS


def _empty_metrics():
    return {
        "provider": "rss_catchup",
        "status": "ok",
        "entries": 0,
        "already_stored": 0,
        "input_articles": 0,
        "stored": 0,
        "new_outlets": 0,
        "stories_touched": 0,
        "skipped": {},
        "scrape_statuses": {},
        "bias_buckets": {},
        "bias_sources": {},
        "per_source": {},
    }


def _merge(target, counts):
    for key, value in (counts or {}).items():
        target[key] = target.get(key, 0) + value


def pending_entries(now=None):
    """Entries not yet ingested, first seen within MAX_AGE, oldest first."""
    now = now or datetime.utcnow()
    return (FeedEntry.query
            .filter(FeedEntry.ingested_at.is_(None), FeedEntry.first_seen_at >= now - MAX_AGE)
            .order_by(FeedEntry.first_seen_at, FeedEntry.id)
            .all())


def _stored_urls(urls):
    stored = set()
    urls = list(urls)
    for start in range(0, len(urls), 500):
        chunk = urls[start:start + 500]
        stored.update(url for (url,) in db.session.query(Article.url).filter(Article.url.in_(chunk)))
    return stored


def as_article(entry):
    """The dict rss_fetcher.fetch_feed() would have built for this entry."""
    return {
        "title": entry.title,
        "content": entry.description or "",
        "url": entry.link,
        "source_name": entry.source_name,
        "published_at": entry.published_at,
        "image_url": entry.image_url,
        "author": entry.author,
    }


def ingest_polled_headlines(now=None, store=None):
    """Ingest the polled entries that aren't articles yet. Returns metrics in
    the shape of fetch_and_store_rss()'s, so the run can add them to its
    totals. `store` is store_articles (a parameter for tests)."""
    if store is None:
        from news_fetcher.fetch_and_store_articles import store_articles as store
    now = now or datetime.utcnow()
    metrics = _empty_metrics()
    entries = pending_entries(now)
    metrics["entries"] = len(entries)
    if not entries:
        return metrics

    stored = _stored_urls({e.url for e in entries})
    waiting = []
    left_out = 0
    for entry in entries:
        if entry.url in stored:
            # The run's own fetch (or an earlier run) already has it.
            metrics["already_stored"] += 1
            entry.ingested_at = now
        elif skipped_section(entry.link) or skipped_section(entry.url):
            left_out += 1
            entry.ingested_at = now
        else:
            waiting.append(entry)
    if left_out:
        metrics["skipped"]["catchup_section"] = left_out
    db.session.commit()

    feeds = {}
    for row in RssFeed.query.filter_by(bucket="general").all():
        feeds.setdefault(row.url, row)
    by_feed = defaultdict(list)
    for entry in waiting:
        by_feed[entry.feed_url].append(entry)

    for feed_url, group in by_feed.items():
        feed = feeds.get(feed_url)
        topic_tag = (feed.label if feed and feed.label else None) or "Global News"
        assign_topic = feed.label if (feed and getattr(feed, "assign_topic", False) and feed.label) else None
        for start in range(0, len(group), BATCH):
            batch = group[start:start + BATCH]
            ids = [e.id for e in batch]
            try:
                result = store([as_article(e) for e in batch], topic_tag, provider="rss", assign_topic=assign_topic)
            except Exception as exc:
                db.session.rollback()
                logger.error("[RSS catch-up] %s failed: %s", (feed_url or "?")[:60], exc)
                metrics["status"] = "partial_error"
                continue
            # Ingested or refused, either way it has been looked at.
            FeedEntry.query.filter(FeedEntry.id.in_(ids)).update(
                {FeedEntry.ingested_at: now}, synchronize_session=False)
            db.session.commit()
            metrics["input_articles"] += result.get("input_articles", len(batch))
            metrics["stored"] += result.get("stored", 0)
            metrics["new_outlets"] += result.get("new_outlets", 0)
            metrics["stories_touched"] += result.get("stories_touched", 0)
            for key in ("skipped", "scrape_statuses", "bias_buckets", "bias_sources"):
                _merge(metrics[key], result.get(key))
            name = batch[0].source_name
            per = metrics["per_source"].setdefault(name, {"entries": 0, "stored": 0})
            per["entries"] += len(batch)
            per["stored"] += result.get("stored", 0)

    logger.info("[RSS catch-up] %s polled headlines: %s already stored, %s sports/celebrity left out, "
                "%s sent to ingestion, %s stored",
                metrics["entries"], metrics["already_stored"], left_out, metrics["input_articles"], metrics["stored"])
    return metrics
