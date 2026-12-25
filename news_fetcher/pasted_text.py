# news_fetcher/pasted_text.py
"""
Article text pasted in by hand ("Paste article text" on the article page).

Some publishers block MuckScraper from reading their articles. A person can
still open the page in their own browser, read it, and paste the text here.
Nothing automated touches the publisher's site.

A pasted article counts as fully read (scrape_status "success"), so counts,
filters and pages treat it like any other. scrape_method records where the
text came from: PENDING until its summaries are written, then PASTED.
"""

import html
import logging
import re
from datetime import datetime

logger = logging.getLogger(__name__)

PASTED = "pasted"
PENDING = "pasted_pending"

MIN_CHARS = 500        # the floor for real reporting used across the app
MAX_CHARS = 200_000

_INVISIBLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f​‌‍⁠﻿­]")


def is_pasted(article):
    return getattr(article, "scrape_method", None) in (PASTED, PENDING)


def clean_paste(text):
    """The pasted text with line endings, odd spaces and invisible characters
    normalised."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    text = _INVISIBLE.sub("", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def paste_problem(text):
    """Why cleaned text can't be saved, or None."""
    if len(text) < MIN_CHARS:
        return f"That is only {len(text):,} characters. Paste the whole article (at least {MIN_CHARS})."
    if len(text) > MAX_CHARS:
        return f"That is {len(text):,} characters; the limit is {MAX_CHARS:,}. Paste only the article."
    return None


def to_html(text):
    """Paragraphs as HTML, the form scraped articles are stored in. Any markup
    in the paste is escaped and shows as text."""
    blocks = text.split("\n\n") if "\n\n" in text else text.split("\n")
    paragraphs = []
    for block in blocks:
        block = html.escape(" ".join(block.split()), quote=False)
        if block:
            paragraphs.append(f"<p>{block}</p>")
    return "\n".join(paragraphs)


def save_paste(article, text):
    """Store cleaned text on the article; the caller commits. Existing
    summaries stay until finish_article() has replacements."""
    article.content = to_html(text)
    article.scrape_status = "success"
    article.scrape_method = PENDING
    article.scrape_failure_reason = None
    article.scrape_http_status = None
    # A person read this page, so the bad-scrape audit must not clear it (and
    # put the publisher on the blocklist).
    article.scrape_audited = True


def finish_article(article):
    """Write everything that depends on a pasted article's text: embedding,
    copy check, its own summary and analysis, then its story's summary and
    report. Returns True when all of it landed; otherwise the article stays
    PENDING and the next run tries again."""
    from aggregator import db
    from news_fetcher.copy_detector import mark_story_copies
    from news_fetcher.story_grouper import get_embedding, strip_video_prefix
    from news_fetcher.summarizer import (
        generate_article_deep_analysis,
        generate_deep_report,
        strip_html,
        summarize_article,
        summarize_story,
    )

    pasted = article.content
    done = True

    # Same text as ingestion embeds, or the vectors don't compare.
    snippet = strip_html(article.content)[:200].strip()
    embedding = get_embedding(f"{strip_video_prefix(article.title)}. {snippet}")
    if embedding is not None:
        article.embedding = embedding
    else:
        done = False

    summary = summarize_article(article)
    if summary:
        article.summary = summary
    else:
        done = False
    analysis = generate_article_deep_analysis(article)
    if analysis:
        article.deep_analysis = analysis
    db.session.commit()

    story = article.story
    if story is not None and len(story.articles) >= 2:
        mark_story_copies(story)
        db.session.commit()
        started = datetime.utcnow()
        story_summary = summarize_story(story)
        if story_summary:
            story.summary = story_summary
        report = generate_deep_report(story)
        if report:
            story.deep_report = report
        if story_summary and report:
            # When the texts were read, not when the calls ended: an article
            # that arrived in between still counts as new.
            story.summary_generated_at = started
        else:
            done = False
    elif story is not None and summary:
        story.summary = summary
        story.summary_generated_at = datetime.utcnow()
    db.session.commit()

    if done:
        # Only if the text is still the one just summarised: a second paste
        # while this ran leaves the article PENDING.
        db.session.refresh(article)
        if article.content == pasted:
            article.scrape_method = PASTED
            db.session.commit()
        else:
            done = False
    logger.info("  [Pasted] Article %s: %s", article.id, "done" if done else "not finished, retrying next run")
    return done


def finish_pasted_articles(limit=20):
    """Run step: finish pastes saved while the model was unavailable."""
    from aggregator import db
    from aggregator.models import Article
    from news_fetcher import llm_client
    from news_fetcher.summarizer import check_ollama_status

    ids = [row[0] for row in db.session.query(Article.id).filter(Article.scrape_method == PENDING)
           .order_by(Article.id.desc()).limit(limit)]
    if not ids:
        return {"status": "ok", "pending": 0, "finished": 0}
    if not check_ollama_status(llm_client.TIER_QUALITY):
        return {"status": "skipped", "reason": "llm_offline", "pending": len(ids), "finished": 0}
    finished = 0
    for article_id in ids:
        try:
            article = db.session.get(Article, article_id)
            if article is not None and finish_article(article):
                finished += 1
        except Exception:
            db.session.rollback()
            logger.exception("  [Pasted] Article %s failed", article_id)
    return {"status": "ok", "pending": len(ids), "finished": finished}
