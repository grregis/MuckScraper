# news_fetcher/fetch_and_store_articles/outlets.py
"""
Outlet identity and bias: source-name normalization, duplicate-outlet
merging, and the AllSides / LLM bias retry and sync passes.
"""

import logging
from urllib.parse import urlparse
from aggregator import db
from aggregator.models import Outlet
from news_fetcher.allsides_lookup import get_allsides_score
from news_fetcher.outlet_bias_llm import get_outlet_bias_from_llm

logger = logging.getLogger(__name__)


def retry_unrated_outlets():
    """Find outlets with no bias score and retry.
    Checks AllSides lookup table first, then falls back to Ollama.
    Outlets that have failed Ollama 15 or more times are permanently skipped.
    """
    unrated = Outlet.query.filter(
        Outlet.bias_score == None,
        Outlet.bias_retry_count < 15
    ).all()

    if not unrated:
        logger.info("No unrated outlets to retry.")
        return

    skipped = Outlet.query.filter(
        Outlet.bias_score == None,
        Outlet.bias_retry_count >= 15
    ).count()

    if skipped:
        logger.info(f"Permanently skipping {skipped} outlets that have failed 15+ times.")

    logger.info(f"Found {len(unrated)} unrated outlets, checking AllSides then Ollama...")

    for outlet in unrated:
        # Check AllSides lookup table first
        as_score = get_allsides_score(outlet.name)
        if as_score is not None:
            logger.info(f"  AllSides rating found for {outlet.name}: {as_score}")
            outlet.bias_score = as_score
            outlet.allsides_bias_score = as_score
            outlet.bias_source = "allsides"
            outlet.bias_retry_count = 0
            for article in outlet.articles:
                article.bias_score = as_score
            continue

        # Fall back to Ollama
        logger.info(f"  No AllSides rating for {outlet.name}, trying Ollama...")
        bias_score = get_outlet_bias_from_llm(outlet.name)

        if bias_score is not None:
            logger.info(f"  Ollama score {bias_score} for {outlet.name}")
            outlet.bias_score = bias_score
            outlet.bias_source = "ai"
            outlet.bias_retry_count = 0
            for article in outlet.articles:
                article.bias_score = bias_score
        else:
            outlet.bias_retry_count = (outlet.bias_retry_count or 0) + 1
            logger.warning(
                f"  Still couldn't rate {outlet.name} "
                f"(attempt {outlet.bias_retry_count}/15)."
            )

    db.session.commit()
    logger.info("Finished retrying unrated outlets.")


# Domain -> canonical outlet name overrides. Used when a feed's channel
# <title> can't be trusted to identify the outlet -- e.g. the Washington
# Post's world-section RSS feed has a channel title of literally "World",
# which normalize_source_name() has no way to map back to "Washington Post".
# The article's own URL is a much more reliable signal than a feed-level
# title, so this takes priority over normalize_source_name() in store_articles().
DOMAIN_SOURCE_OVERRIDES = {
    "washingtonpost.com": "Washington Post",
    # The LA Times opinion feed is titled "Opinion Voices" (2026-10-09).
    "latimes.com": "Los Angeles Times",
    # Op/Ed feed titles ("Opinion - Washington Examiner", "Opinion – Latest
    # Op-Eds & News Commentary | New York Post") don't normalize (2026-10-09).
    "nypost.com": "New York Post",
    "washingtonexaminer.com": "Washington Examiner",
    # Feeds added 2026-10-16: the Free Beacon feed has an empty title, and the
    # Dispatch was split across "The Dispatch" and "Thedispatch.com".
    "freebeacon.com": "Washington Free Beacon",
    "thedispatch.com": "The Dispatch",
    # Feed titles that never matched the AllSides name, so the outlets were
    # AI-rated instead (2026-10-18): "Reason Magazine" (Center, 737 articles,
    # beside an AllSides-rated "Reason"), "Newsmax - Newsfront" (Lean Right),
    # "The Daily Wire - Breaking News, Videos & Podcasts".
    "reason.com": "Reason",
    "newsmax.com": "Newsmax",
    "dailywire.com": "The Daily Wire",
    # Its feed is titled just "Politics": 299 articles AI-rated Center under
    # that name (AllSides: Politico, Lean Left). Too generic to map by name.
    "politico.com": "Politico",
}


def source_name_from_url(url):
    """Look up a canonical outlet name by the article URL's domain, if known."""
    if not url:
        return None
    domain = urlparse(url).netloc.lower()
    if domain.startswith("www."):
        domain = domain[4:]
    return DOMAIN_SOURCE_OVERRIDES.get(domain)


def normalize_source_name(name):
    """Clean up and standardize outlet names."""
    if not name:
        return "Unknown"

    name_lower = name.lower().strip()

    # Define normalization map
    mapping = {
        "npr topics": "NPR",
        "home - cbsnews.com": "CBS News",
        "pbs newshour": "PBS News",
        "the associated press": "Associated Press",
        "fox news": "Fox News",
        "abc news": "ABC News",
        "nbc news": "NBC News",
        "the wall street journal": "WSJ",
        "the new york times": "New York Times",
        "the washington post": "Washington Post",
        "reason magazine": "Reason",
        "newsmax - newsfront": "Newsmax",
        "the daily wire - breaking news, videos & podcasts": "The Daily Wire",
        # AllSides rates BuzzFeed News; feeds call it "BuzzFeed" (2026-12-14).
        "buzzfeed": "BuzzFeed News",

    }

    # Direct match in mapping
    if name_lower in mapping:
        return mapping[name_lower]

    # Bare-domain names (some providers report the source as "nypost.com"),
    # which otherwise become AI-rated duplicates of the AllSides-rated outlet.
    domain_names = {
        "cnn.com": "CNN",
        "nypost.com": "New York Post",
        "thedispatch.com": "The Dispatch",
        "washingtonpost.com": "Washington Post",
        "usatoday.com": "USA Today",
        "huffpost.com": "HuffPost",
        "vox.com": "Vox",
        "businessinsider.com": "Business Insider",
        "the-independent.com": "The Independent",
        "dailymail.com": "Daily Mail",
        "upi.com": "UPI",
        "reason.com": "Reason",
        # Found by the 2026-12-14 review: AI-rated (or unrated) duplicates of
        # AllSides-rated outlets. Cbn.com had been AI-rated Lean Left.
        "semafor.com": "Semafor",
        "buzzfeed.com": "BuzzFeed News",
        "jacobin.com": "Jacobin",
        "cbn.com": "CBN",
    }
    domain = name_lower[4:] if name_lower.startswith("www.") else name_lower
    if domain in domain_names:
        return domain_names[domain]

    # Partial matches/cleaning

    # Al Jazeera — strip long feed title
    if "al jazeera" in name_lower:
        return "Al Jazeera"

    # The Hill — strip " news" suffix
    if "the hill" in name_lower:
        return "The Hill"

    # New York Times variants
    if "nyt" in name_lower or "new york times" in name_lower:
        return "New York Times"

    # The Guardian variants
    if "guardian" in name_lower:
        return "The Guardian"

    # AP / Associated Press
    if "associated press" in name_lower or name_lower == "ap news":
        return "Associated Press"

    # Google News — flag as aggregator
    if name_lower == "google news":
        return "Google News"

    # Reuters variants
    if "reuters" in name_lower:
        return "Reuters"

    # Washington Post variants
    if "washington post" in name_lower:
        return "Washington Post"

    # Washington Times RSS section titles
    if "washington times" in name_lower:
        return "The Washington Times"

    # Wall Street Journal variants  
    if "wall street journal" in name_lower or name_lower == "wsj":
        return "WSJ"

    # NBC variants — keep NBCSports separate
    if "nbc news" in name_lower:
        return "NBC News"
    if "nbcsports" in name_lower or "nbc sports" in name_lower:
        return "NBC Sports"

    # CBS variants
    if "cbs news" in name_lower:
        return "CBS News"

    # PBS variants
    if "pbs" in name_lower and "news" in name_lower:
        return "PBS News"

    # ABC News
    if "abc news" in name_lower:
        return "ABC News"

    # NPR variants
    if "npr" in name_lower:
        return "NPR"

    # BBC variants
    if "bbc" in name_lower:
        return "BBC News"

    # International right-leaning RSS variants
    if "national post" in name_lower:
        return "National Post"
    if "telegraph" in name_lower and "india" not in name_lower:
        return "The Telegraph"
    if "toronto sun" in name_lower:
        return "Toronto Sun"

    # Fox News — keep Fox Business separate
    if "fox news" in name_lower:
        return "Fox News"
    if "fox business" in name_lower:
        return "Fox Business"

    # Bloomberg
    if "bloomberg" in name_lower:
        return "Bloomberg"

    # Axios
    if "axios" in name_lower:
        return "Axios"

    # CNN
    if name_lower == "cnn" or name_lower.startswith("cnn "):
        return "CNN"

    # CNBC
    if "cnbc" in name_lower and "tv18" not in name_lower:
        return "CNBC"

    return name


def merge_duplicate_outlets():
    """
    One-time (and periodic) cleanup:
    1. Re-normalizes all outlet names using normalize_source_name().
    2. Finds outlets whose normalized name matches another outlet.
    3. Merges duplicates — reassigns all articles to the canonical outlet,
       then deletes the duplicate.
    Returns a summary dict with counts for logging/display.
    """
    from aggregator.models import Outlet, Article

    outlets = Outlet.query.all()
    renamed = 0
    merged = 0
    deleted = 0

    # Step 1: Normalize all names in-place
    for outlet in outlets:
        clean = normalize_source_name(outlet.name)
        if clean != outlet.name:
            logger.info(f"  [Merge] Renaming '{outlet.name}' → '{clean}'")
            outlet.name = clean
            renamed += 1

    db.session.flush()

    # Step 2: Find duplicates by name (case-insensitive)
    # For each group of outlets with the same normalized name,
    # keep the one with the most articles (canonical), merge the rest into it.
    outlets = Outlet.query.all()
    name_map = {}
    for outlet in outlets:
        key = outlet.name.lower().strip()
        if key not in name_map:
            name_map[key] = []
        name_map[key].append(outlet)

    for name_key, group in name_map.items():
        if len(group) <= 1:
            continue

        # Canonical = outlet with the most articles
        canonical = max(group, key=lambda o: len(o.articles))
        duplicates = [o for o in group if o.id != canonical.id]

        for dup in duplicates:
            article_count = Article.query.filter_by(outlet_id=dup.id).count()
            logger.info(
                f"  [Merge] Merging '{dup.name}' (id={dup.id}, "
                f"{article_count} articles) → '{canonical.name}' (id={canonical.id})"
            )

            # CRITICAL: Reassign articles BEFORE deleting the outlet.
            # Use direct SQL update to avoid SQLAlchemy session conflicts
            # that can cause articles to be orphaned.
            db.session.execute(
                db.text(
                    "UPDATE articles SET outlet_id = :canonical_id "
                    "WHERE outlet_id = :dup_id"
                ),
                {"canonical_id": canonical.id, "dup_id": dup.id}
            )
            # Article bias is a copy of outlet bias, so re-copy it from the
            # outlet the articles now belong to (nypost.com's AI 4 vs New
            # York Post's AllSides 5).
            if canonical.bias_score is not None:
                db.session.execute(
                    db.text(
                        "UPDATE articles SET bias_score = :score "
                        "WHERE outlet_id = :canonical_id"
                    ),
                    {"score": canonical.bias_score, "canonical_id": canonical.id}
                )
            db.session.flush()

            # Verify reassignment before deleting
            remaining = Article.query.filter_by(outlet_id=dup.id).count()
            if remaining > 0:
                logger.error(
                    f"  [Merge] ABORT: {remaining} articles still attached to "
                    f"'{dup.name}' after reassignment — skipping delete"
                )
                continue

            # Copy bias data if canonical is missing it
            if canonical.bias_score is None and dup.bias_score is not None:
                canonical.bias_score = dup.bias_score
                canonical.bias_source = dup.bias_source
                canonical.allsides_bias_score = getattr(dup, 'allsides_bias_score', None)

            # dup.articles was loaded by len(o.articles) above and still
            # holds the moved rows; deleting dup with that stale collection
            # makes SQLAlchemy NULL their outlet_id (341 orphans found
            # 2026-09-30). Expire it so the delete sees the empty truth.
            db.session.expire(dup, ["articles"])
            db.session.delete(dup)
            merged += article_count
            deleted += 1

    db.session.commit()

    summary = {
        'renamed': renamed,
        'outlets_deleted': deleted,
        'articles_reassigned': merged,
    }
    logger.info(f"  [Merge] Complete: {summary}")
    return summary


def sync_allsides_ratings():
    """
    Sync all outlets against the AllSides ratings (the built-in list plus any
    update pasted on Settings › AllSides ratings).
    - Upgrades Ollama-rated outlets to AllSides ratings where a match exists
    - Updates outlets whose AllSides score has changed since last sync
    - Propagates any score changes to all articles for that outlet
    Run monthly via scheduler, and after a pasted update.

    Each outlet is updated and committed on its own, its articles in one
    UPDATE (2026-12-11: setting them one by one took minutes for an outlet
    with 11,000 articles, ran a pasted update past the web worker's time
    limit, and deadlocked against the byline backfill writing the same rows).
    A deadlock is retried. Returns the number of outlets updated.
    """
    import time
    from sqlalchemy.exc import OperationalError
    from news_fetcher.allsides_lookup import get_allsides_score
    from aggregator.models import Article, Outlet

    logger.info("=== AllSides sync starting ===")

    plan = []
    skipped = 0
    with db.session.no_autoflush:
        for outlet_id, name, bias_score, allsides_score, source in db.session.query(
                Outlet.id, Outlet.name, Outlet.bias_score, Outlet.allsides_bias_score, Outlet.bias_source):
            as_score = get_allsides_score(name)
            if as_score is None:
                skipped += 1
                continue
            if allsides_score != as_score or source != "allsides":
                plan.append((outlet_id, name, bias_score, as_score, source != "allsides"))
    db.session.rollback()   # end the read transaction before writing

    updated = 0
    for outlet_id, name, old_score, as_score, upgraded in plan:
        for attempt in range(3):
            try:
                Outlet.query.filter_by(id=outlet_id).update({
                    Outlet.bias_score: as_score, Outlet.allsides_bias_score: as_score,
                    Outlet.bias_source: "allsides", Outlet.bias_retry_count: 0,
                }, synchronize_session=False)
                Article.query.filter_by(outlet_id=outlet_id).update(
                    {Article.bias_score: as_score}, synchronize_session=False)
                db.session.commit()
                break
            except OperationalError as exc:
                db.session.rollback()
                if attempt == 2 or "deadlock" not in str(exc).lower():
                    raise
                time.sleep(1 + attempt)
        logger.info(
            f"  [AllSides Sync] {name}: "
            f"{old_score} -> {as_score} "
            f"({'upgraded from AI' if upgraded else 'score updated'})"
        )
        updated += 1

    logger.info(f"=== AllSides sync complete. Updated {updated}, no match for {skipped} outlets. ===")
    return updated
