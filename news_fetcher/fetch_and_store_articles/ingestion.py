# news_fetcher/fetch_and_store_articles/ingestion.py
"""
Per-batch article storage: the ingestion blocklists, dedupe, outlet
creation, embedding, grouping and classification for one list of
normalized article dicts (store_articles), plus the metrics and
serialization helpers it and the review pass share.
"""

import logging
from datetime import datetime, timedelta
import json
import os
import re
import threading
from aggregator import db
from aggregator.article_signals import (
    bias_bucket_for_score, is_media_oped, is_off_section_oped, is_roundup_article,
    low_value_article_reason,
)
from aggregator.html_safety import strip_title_tags
from aggregator.models import Article, OpinionPiece, Outlet, Story, Topic, IngestionBlock
from news_fetcher.allsides_lookup import get_allsides_score
from news_fetcher.bylines import clean_byline
from news_fetcher.outlet_bias_llm import get_outlet_bias_from_llm
from news_fetcher.scraper import scrape_article
from news_fetcher.story_grouper import find_or_create_story, get_embedding
from news_fetcher.topic_classifier import classify_article
from .story_topics import refresh_story_topics
from .outlets import normalize_source_name, source_name_from_url

logger = logging.getLogger(__name__)


BLOCK_KIND_SOURCE = "source"
BLOCK_KIND_TITLE = "title_keyword"


def get_ingestion_blocks():
    """
    The ingestion blocklists -- DB-backed (IngestionBlock, admin-editable at
    /admin/ingestion-blocks) rather than two hardcoded lists.

    Returns (sources, title_keywords), both lowercased once here so the
    per-article checks don't re-lower on every comparison and an entry typed
    as "NFL.com" in the admin still matches. Loaded once per store_articles()
    batch, not per article: this is the hottest path in the fetch pipeline.
    """
    rows = IngestionBlock.query.filter_by(is_active=True).all()
    sources, title_keywords = [], []
    for row in rows:
        pattern = (row.pattern or "").strip().lower()
        if not pattern:
            continue
        if row.kind == BLOCK_KIND_SOURCE:
            sources.append(pattern)
        elif row.kind == BLOCK_KIND_TITLE:
            title_keywords.append(pattern)
    return sources, title_keywords


GROUPING_LOOKBACK_DAYS = int(os.getenv("MUCKSCRAPER_GROUPING_LOOKBACK_DAYS", "7"))


BIAS_BUCKETS = ("left", "lean_left", "center", "lean_right", "right", "unrated")


def empty_store_metrics(topic_name, provider=None, input_articles=0):
    return {
        "topic_name": topic_name,
        "provider": provider,
        "input_articles": input_articles,
        "stored": 0,
        "new_outlets": 0,
        "stories_touched": 0,
        "skipped": {
            "missing_required": 0,
            "blocked_source": 0,
            "blocked_title": 0,
            "low_value_url": 0,
            "roundup": 0,
            "betting": 0,
            "advice_column": 0,
            "cartoon": 0,
            "opinion": 0,
            "promotional": 0,
            "duplicate_url": 0,
            "duplicate_title_outlet": 0,
        },
        "scrape_statuses": {},
        "bias_buckets": {bucket: 0 for bucket in BIAS_BUCKETS},
        "bias_sources": {
            "allsides": 0,
            "ai": 0,
            "unrated": 0,
        },
    }


def merge_count_maps(target, source):
    for key, value in (source or {}).items():
        target[key] = target.get(key, 0) + value


def serialize_grouping_candidate_ids(candidate_story_ids):
    ids = []
    for story_id in candidate_story_ids or []:
        try:
            ids.append(int(story_id))
        except (TypeError, ValueError):
            continue
    return json.dumps(ids) if ids else None


def deserialize_grouping_candidate_ids(raw_value):
    if not raw_value:
        return []
    try:
        parsed = json.loads(raw_value)
    except Exception:
        return []
    ids = []
    for story_id in parsed if isinstance(parsed, list) else []:
        try:
            ids.append(int(story_id))
        except (TypeError, ValueError):
            continue
    return ids


def truncate_db_string(value, max_length):
    if value is None:
        return None
    value = str(value)
    if len(value) <= max_length:
        return value
    return value[: max_length - 1] + "…"


def get_or_create_topic(topic_name):
    """Get existing topic or create a new one, handling race conditions."""
    topic = Topic.query.filter_by(name=topic_name).first()
    if not topic:
        try:
            topic = Topic(name=topic_name)
            db.session.add(topic)
            db.session.flush()
        except Exception:
            # Another process created it at the same time, roll back and fetch it
            db.session.rollback()
            topic = Topic.query.filter_by(name=topic_name).first()
    return topic


def normalize_url(url):
    """Strip query parameters from URL to detect duplicates."""
    try:
        from urllib.parse import urlparse, urlunparse
        parsed = urlparse(url)
        # Keep only scheme, netloc, and path
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    except Exception:
        return url


_TAG_TEXT = re.compile(r"<[^<>]+>")
_SPACES = re.compile(r"\s+")
# outlet id -> (loaded at, [text of its last articles, newest first])
_OUTLET_TEXTS = {}
_OUTLET_TEXTS_LOCK = threading.Lock()
OUTLET_TEXTS_TTL_SECONDS = 600
OUTLET_TEXTS_KEPT = 10


def _strip_to_text(html, max_chars=2000):
    text = _SPACES.sub(" ", _TAG_TEXT.sub(" ", html)).strip()
    return text[:max_chars]


def _recent_outlet_texts(outlet_id):
    """The first 2,000 characters of text of the outlet's last
    OUTLET_TEXTS_KEPT articles with content, newest first. Read once per
    outlet and then kept (ingestion adds what it stores), instead of loading
    ten whole article bodies for every new article."""
    now = datetime.utcnow()
    with _OUTLET_TEXTS_LOCK:
        cached = _OUTLET_TEXTS.get(outlet_id)
        if cached and (now - cached[0]).total_seconds() < OUTLET_TEXTS_TTL_SECONDS:
            return list(cached[1])
    rows = (db.session.query(Article.content)
            .filter(Article.outlet_id == outlet_id, Article.content != None, Article.content != "")  # noqa: E711
            .order_by(Article.id.desc()).limit(OUTLET_TEXTS_KEPT).all())
    texts = [_strip_to_text(content) for (content,) in rows if content]
    with _OUTLET_TEXTS_LOCK:
        _OUTLET_TEXTS[outlet_id] = (now, texts)
    return list(texts)


def note_outlet_article(outlet_id, content):
    """An article was stored for `outlet_id`: it is among that outlet's
    latest from now on."""
    if not outlet_id or not content:
        return
    with _OUTLET_TEXTS_LOCK:
        cached = _OUTLET_TEXTS.get(outlet_id)
        if cached:
            _OUTLET_TEXTS[outlet_id] = (cached[0], ([_strip_to_text(content)] + cached[1])[:OUTLET_TEXTS_KEPT])


def detect_duplicate_outlet_content(content, outlet_id, exclude_article_id=None):
    """
    Check if scraped content is near-identical to other articles from the same outlet.
    This catches login/error pages that return the same HTML for every blocked request.
    Returns (is_duplicate: bool, reason: str or None).

    Ingestion reads the outlet's recent texts from a small cache; the audit
    (which passes `exclude_article_id` and has just edited articles) reads
    the database.
    """
    if not content or not outlet_id:
        return False, None

    clean_new = _strip_to_text(content)
    if len(clean_new) < 100:
        return False, None

    from difflib import SequenceMatcher

    if exclude_article_id:
        recent = (Article.query.filter(
            Article.outlet_id == outlet_id, Article.content != None, Article.content != "",  # noqa: E711
            Article.id != exclude_article_id).order_by(Article.id.desc()).limit(OUTLET_TEXTS_KEPT).all())
        texts = [_strip_to_text(a.content) for a in recent if a.content]
    else:
        texts = _recent_outlet_texts(outlet_id)

    match_count = 0
    for clean_existing in texts:
        if len(clean_existing) < 100:
            continue
        ratio = SequenceMatcher(None, clean_new, clean_existing).ratio()
        if ratio > 0.85:
            match_count += 1

    if match_count >= 2:
        reason = f"Bad scrape: content near-identical to {match_count} other articles from same outlet (login/error page)"
        return True, reason

    return False, None


def save_opinion_piece(title, url, source_name, published_at, content, image_url, seen_urls, author=None):
    """Add an op-ed/editorial to `opinion_pieces` (committed with the batch).

    Deliberately cheap: no scraping, embedding or LLM call, and an unknown
    outlet is left NULL rather than created (creating one can ask the LLM for
    its bias). A failure here is logged and never stops the news ingestion.
    """
    if url in seen_urls:
        return False
    seen_urls.add(url)
    # A savepoint, so a failure here rolls back only this row. Without it a
    # DB error (say, the table missing on an un-migrated install) aborts the
    # whole batch's transaction and every news article after it fails too.
    savepoint = db.session.begin_nested()
    try:
        if OpinionPiece.query.filter_by(url=url).first():
            savepoint.rollback()
            return False
        outlet = Outlet.query.filter_by(name=source_name).first()
        from news_fetcher.scraper import sanitize_html
        db.session.add(OpinionPiece(
            title=title,
            url=url,
            source=source_name,
            author=clean_byline(author, source_name),
            outlet_id=outlet.id if outlet else None,
            bias_score=outlet.bias_score if outlet else None,
            date=published_at,
            content=sanitize_html(f"<div>{content}</div>") if content else None,
            image_url=image_url,
        ))
        savepoint.commit()
        return True
    except Exception as e:
        savepoint.rollback()
        logger.warning(f"  [OpEd] Could not save opinion piece {url[:80]}: {e}")
        return False


_OPINION_TITLE_PREFIX = re.compile(r"^\s*opinion\s*[|:]\s*", re.IGNORECASE)


def store_opinion_feed(articles_data):
    """Store every entry of an Op/Ed feed (RssFeed bucket `op_ed`) as opinion.

    These feeds are opinion sections, so the URL check in is_opinion_article()
    is not needed and would miss outlets whose column URLs carry no /opinion/
    (Washington Times, National Review, ...). Everything else still applies:
    source and title blocks, and the other low-value reasons (betting,
    roundups, video, promo), and an entry from an outlet in
    OPED_FEED_SECTION_PATHS outside its opinion path is skipped (news the
    NYT Opinion feed carries), as is a video/audio/podcast page
    (is_media_oped()). Nothing here reaches `articles`.
    """
    metrics = {"input_articles": len(articles_data), "saved": 0, "skipped": {}}

    def skip(reason):
        metrics["skipped"][reason] = metrics["skipped"].get(reason, 0) + 1

    blocked_sources, blocked_title_keywords = get_ingestion_blocks()
    seen_urls = set()
    for article in articles_data:
        title = strip_title_tags(article.get("title"))
        # Everything here is opinion already; Google News titles WaPo's
        # columns "Opinion | <headline>" where its own feed did not.
        title = _OPINION_TITLE_PREFIX.sub("", title or "")
        raw_url = article.get("url")
        if not title or not raw_url:
            skip("missing_required")
            continue
        url = normalize_url(raw_url)
        if any(blocked in url.lower() for blocked in blocked_sources):
            skip("blocked_source")
            continue
        if any(kw in title.lower() for kw in blocked_title_keywords):
            skip("blocked_title")
            continue
        reason = low_value_article_reason(title, url)
        if reason and reason != "opinion":
            skip(reason)
            continue
        if is_off_section_oped(url):
            skip("not_opinion_section")
            continue
        if is_media_oped(url):
            skip("media")
            continue
        source_name = source_name_from_url(raw_url) or normalize_source_name(article.get("source_name", "Unknown"))
        if save_opinion_piece(title, url, source_name, article.get("published_at") or datetime.utcnow(),
                              article.get("content") or "", article.get("image_url"), seen_urls,
                              author=article.get("author")):
            metrics["saved"] += 1
        else:
            skip("not_saved")  # already stored, or the save failed (logged)
    db.session.commit()
    return metrics


def load_recent_stories():
    """The pool grouping matches against: stories from the last
    GROUPING_LOOKBACK_DAYS days (news_fetcher/recent_pool.py)."""
    from news_fetcher.recent_pool import RecentStories
    return RecentStories.load(db, Story, GROUPING_LOOKBACK_DAYS)


def store_articles(articles_data, topic_name, provider=None, assign_topic=None):
    """
    Store a list of normalized article dicts into the database,
    tagging them with the given topic.
    articles_data: list of dicts with keys:
        title, content, url, source_name, published_at, image_url
    """
    metrics = empty_store_metrics(topic_name, provider=provider, input_articles=len(articles_data))
    stories_touched = set()

    # The pool of recent stories, once for the whole batch: what every new
    # article is compared against, so the lookback is configurable. It holds
    # (id, title, headline) rows and an in-process embedding matrix, not Story
    # objects: a batch used to hydrate every story of the week, summaries and
    # deep reports included, and ask Postgres for the nearest vector among all
    # their articles for every new article (news_fetcher/recent_pool.py).
    # Stories matching needs (a handful per article) are fetched by id;
    # story.articles lazy-loads per story touched.
    recent_stories = load_recent_stories()
    logger.info(
        "  [Grouper] Loaded %s recent stories from the last %s day(s) for matching",
        len(recent_stories),
        GROUPING_LOOKBACK_DAYS,
    )

    # Same reasoning as the story pre-fetch above: every article in the batch
    # is tested against these, so load them once rather than per article.
    blocked_sources, blocked_title_keywords = get_ingestion_blocks()
    opinion_urls_seen = set()
    # Bylines that are just an outlet's name ("Washington Post" on a Toronto
    # Sun reprint) are dropped; loaded once per batch.
    outlet_names = {name.lower() for (name,) in db.session.query(Outlet.name) if name}

    for article in articles_data:
        # Some outlets (National Review's culture pieces, e.g. "Not Ready for
        # <i>Primetime</i>") embed formatting tags in their RSS <title>. The
        # title is always shown as plain text (story cards, "In Brief",
        # <title>/OG tags), never through the sanitized-HTML content path, so
        # a literal "<i>" leaks straight onto the page instead of rendering.
        # Strip tags once here rather than at every render site.
        title        = strip_title_tags(article.get("title"))
        content      = article.get("content") or ""
        raw_url      = article.get("url")
        source_name  = source_name_from_url(raw_url) or normalize_source_name(article.get("source_name", "Unknown"))
        published_at = article.get("published_at", datetime.utcnow())
        image_url    = article.get("image_url")
        author       = clean_byline(article.get("author"), source_name, outlet_names)

        if not title or not raw_url:
            metrics["skipped"]["missing_required"] += 1
            continue
            
        url = normalize_url(raw_url)

        if any(blocked in url.lower() for blocked in blocked_sources):
            logger.debug(f"Skipping blocked source: {url}")
            metrics["skipped"]["blocked_source"] += 1
            continue

        low_value_reason = low_value_article_reason(title, url)
        if low_value_reason == "opinion":
            # Still refused as news (and counted as skipped), but kept in the
            # separate Op/Ed table unless a title block applies.
            if not any(kw in title.lower() for kw in blocked_title_keywords):
                save_opinion_piece(title, url, source_name, published_at, content, image_url, opinion_urls_seen,
                                   author=article.get("author"))
        if low_value_reason:
            logger.debug(f"Skipping low-value article ({low_value_reason}): {title} [{url}]")
            metrics["skipped"][low_value_reason if low_value_reason in metrics["skipped"] else "low_value_url"] += 1
            continue

        if any(kw in title.lower() for kw in blocked_title_keywords):
            logger.debug(f"Skipping blocked title: {title}")
            metrics["skipped"]["blocked_title"] += 1
            continue

        # Check for URL duplicate (normalized)
        existing = Article.query.filter_by(url=url).first()
        if existing:
            logger.debug(f"Skipping duplicate URL: {title}")
            metrics["skipped"]["duplicate_url"] += 1
            continue

        # Check for Title + Source duplicate (catch same article, different URL)
        # First get/create outlet to have the ID
        outlet = Outlet.query.filter_by(name=source_name).first()
        if outlet:
            existing_title = Article.query.filter_by(title=title, outlet_id=outlet.id).first()
            if existing_title:
                logger.debug(f"Skipping duplicate Title+Outlet: {title}")
                metrics["skipped"]["duplicate_title_outlet"] += 1
                continue
        
        logger.info(f"Processing: {title}")

        is_roundup = is_roundup_article(title, raw_url)
        if is_roundup:
            image_url = None

        if not outlet:
            as_score = get_allsides_score(source_name)
            if as_score is not None:
                logger.info(f"  New outlet {source_name}: AllSides rating {as_score}")
                bias_score = as_score
                bias_source = "allsides"
                allsides_bias_score = as_score
            else:
                logger.info(f"  New outlet {source_name}: no AllSides rating, asking Ollama...")
                bias_score = get_outlet_bias_from_llm(source_name)
                bias_source = "ai" if bias_score is not None else None
                allsides_bias_score = None

            outlet = Outlet(
                name=source_name,
                url=url,
                description="N/A",
                bias_score=bias_score,
                allsides_bias_score=allsides_bias_score,
                bias_source=bias_source
            )
            db.session.add(outlet)
            db.session.flush()
            metrics["new_outlets"] += 1

        # Generate embedding for this article
        # Use title + snippet for better semantic matching
        from news_fetcher.story_grouper import strip_video_prefix
        clean_title = strip_video_prefix(title)
        embed_text = clean_title
        if content:
            from news_fetcher.summarizer import strip_html
            snippet = strip_html(content)[:200].strip()
            embed_text = f"{clean_title}. {snippet}"
        article_embedding = get_embedding(embed_text)
        
        story, match = find_or_create_story(title, db, Story, recent_stories,
                                            article_embedding=article_embedding,
                                            article_content=content)
        stories_touched.add(story.id)

        # Add new story to recent_stories so subsequent articles
        # in this same batch can match against it
        if story not in recent_stories:
            recent_stories.append(story)

        # Classify article into topics via Ollama. These are the article's own
        # topics; the story's are recomputed from its articles once it joins
        # (story_topics.refresh_story_topics, 2026-11-17).
        from aggregator.models import Topic as TopicModel
        article_topics = []
        classified_topic_names = classify_article(title, content)
        for classified_name in classified_topic_names:
            classified_topic = TopicModel.query.filter_by(name=classified_name).first()
            if not classified_topic:
                classified_topic = TopicModel(name=classified_name)
                db.session.add(classified_topic)
                db.session.flush()
            if classified_topic not in article_topics:
                article_topics.append(classified_topic)

        # If this article was fetched from an opted-in feed whose label matches
        # an active topic, the article carries that topic too.
        if assign_topic:
            feed_topic = TopicModel.query.filter_by(name=assign_topic, is_active=True).first()
            if feed_topic and feed_topic not in article_topics:
                article_topics.append(feed_topic)

        scrape_result = scrape_article(url, fallback_content=content)
        scraped_content = scrape_result.content
        if scraped_content:
            # Check if this looks like a duplicate login/error page across the outlet
            is_dup, dup_reason = detect_duplicate_outlet_content(scraped_content, outlet.id)
            if is_dup:
                logger.warning(f"  [Scraper] {dup_reason} — clearing content and blocking domain for {url[:60]}")
                from news_fetcher.scraper import add_to_blocklist
                add_to_blocklist(url, dup_reason)
                scraped_content = None
                scrape_result.content = None
                scrape_result.status = "blocked"
                scrape_result.failure_reason = dup_reason

        if scraped_content:
            final_content = scraped_content
        else:
            from news_fetcher.scraper import sanitize_html
            final_content = sanitize_html(f"<div>{content}</div>") if content else ""

        # Ensure embedding is a list, not a string
        if isinstance(article_embedding, str):
            import json
            article_embedding = json.loads(article_embedding)

        new_article = Article(
            title=title,
            content=final_content,
            source=source_name,
            author=author or clean_byline(scrape_result.author, source_name, outlet_names),
            outlet_id=outlet.id,
            # story_id is deliberately NOT set here -- the append below establishes
            # it. Setting the FK here as well makes the collection's first lazy
            # load autoflush this row, so the load returns it AND the append adds
            # the same object again, double-counting len(story.articles).
            url=url,
            date=published_at,
            fetched_at=datetime.utcnow(),
            bias_score=outlet.bias_score,
            # Use the page's own picture when the feed carried none. Roundups are
            # excluded on purpose: the branch above clears their picture, and a
            # plain `or` would put the page picture back.
            image_url=image_url or (None if is_roundup else getattr(scrape_result, "image", None)),
            embedding=article_embedding,
            scrape_status=scrape_result.status,
            scrape_method=truncate_db_string(scrape_result.method, 255),
            scrape_failure_reason=truncate_db_string(scrape_result.failure_reason, 1024),
            scrape_http_status=scrape_result.http_status,
            grouping_match_method=truncate_db_string(getattr(match, "method", None), 32),
            grouping_confidence=getattr(match, "confidence", None),
            grouping_candidate_story_ids=serialize_grouping_candidate_ids(
                getattr(match, "candidate_story_ids", None)
            ),
            grouping_needs_review=bool(getattr(match, "needs_review", False)),
        )

        # IMPORTANT: append BEFORE session.add, and keep the FK out of the
        # constructor above. Appending is what makes the new article visible to
        # find_matching_story for subsequent articles in this SAME loop iteration;
        # doing it while the article is still transient means the collection's
        # first lazy load has nothing pending to flush, so the article lands in
        # story.articles exactly once and the >= 2 guard below is honest.
        story.articles.append(new_article)
        db.session.add(new_article)
        recent_stories.note_article(story, article_embedding)

        # The article keeps its own topics; it no longer inherits the
        # story's whole list (that snowballed big stories into every topic).
        new_article.topics = list(article_topics)
        refresh_story_topics(story)

        # Headlines are no longer generated here. They run in one batch pass
        # (generate_headlines_for_stale_stories) after grouping settles, so the
        # quality model loads once per run instead of being swapped in and out
        # around every grouping/classification call. This story is now stale by
        # definition -- it just gained an article -- and the pass finds it via
        # headline_generated_at being older than the newest article.
        if len(story.articles) < 2:
            # For single-article stories, ensure story headline is cleared
            # so the UI falls back to story.title (original article title)
            story.headline = None
            story.headline_generated_at = None
                
        metrics["stored"] += 1
        note_outlet_article(outlet.id, final_content)
        metrics["scrape_statuses"][scrape_result.status] = (
            metrics["scrape_statuses"].get(scrape_result.status, 0) + 1
        )
        bias_bucket = bias_bucket_for_score(outlet.bias_score)
        metrics["bias_buckets"][bias_bucket] += 1
        bias_source = outlet.bias_source or "unrated"
        metrics["bias_sources"][bias_source] = metrics["bias_sources"].get(bias_source, 0) + 1

    db.session.commit()
    recent_stories.finish()
    metrics["stories_touched"] = len(stories_touched)
    logger.info(
        "Stored %s new articles for topic: %s (provider=%s, skipped=%s)",
        metrics["stored"],
        topic_name,
        provider or "unknown",
        metrics["skipped"],
    )
    return metrics
