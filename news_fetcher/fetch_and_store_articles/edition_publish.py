# news_fetcher/fetch_and_store_articles/edition_publish.py
"""
Edition selection: publish_edition() and the same-event dedupe and
left/center/right balance helpers it ranks candidates with.
"""

import logging
import re
from datetime import datetime, timedelta
import numpy as np
from aggregator import db
from aggregator.article_copies import original_articles
from aggregator.article_signals import ROUNDUP_TITLE_PATTERNS, bias_bucket_for_score
from news_fetcher.story_grouper import COUNTRY_TOKENS, normalize_title_tokens, titles_are_near_duplicates

logger = logging.getLogger(__name__)

# Which stories can go into an edition (2026-11-12, Regis). A story qualifies
# when it gained an article in the last EDITION_RECENT_ARTICLE_DAYS, as long as
# it started within EDITION_STORY_MAX_AGE_DAYS (the grouping window, so a story
# can't keep collecting coverage forever). Before this the test was the story's
# own created_at within 3 days, so a long-running story dropped out of every
# edition on day 4 however much new coverage it got (Nvidia/Huang, 11-09: 142
# articles and in no edition), and the event only came back through newer
# split-off stories. Repeats are still limited elsewhere: a story in the
# previous edition needs new articles, and the ranker's staleness penalty.
EDITION_RECENT_ARTICLE_DAYS = 3
EDITION_STORY_MAX_AGE_DAYS = 7


def edition_candidate_query(now=None):
    """Stories eligible for an edition: started within
    EDITION_STORY_MAX_AGE_DAYS and with an article fetched within
    EDITION_RECENT_ARTICLE_DAYS. Returns (query, newest-article column) so
    callers can order by either score or recency."""
    from aggregator.models import Article, Story

    now = now or datetime.utcnow()
    latest = (
        db.session.query(Article.story_id.label("story_id"),
                         db.func.max(Article.fetched_at).label("latest_fetched_at"))
        .group_by(Article.story_id)
        .subquery()
    )
    query = (
        Story.query.join(latest, latest.c.story_id == Story.id)
        .filter(Story.created_at >= now - timedelta(days=EDITION_STORY_MAX_AGE_DAYS))
        .filter(latest.c.latest_fetched_at >= now - timedelta(days=EDITION_RECENT_ARTICLE_DAYS))
    )
    return query, latest.c.latest_fetched_at


def is_generic_roundup_title(title):
    normalized = (title or "").strip()
    return any(pattern.search(normalized) for pattern in ROUNDUP_TITLE_PATTERNS)


def guess_story_title(title):
    if ":" in title:
        return title.split(":")[0]
    if "-" in title:
        return title.split("-")[0]
    return " ".join(title.split()[:6])


def _strip_outlet_suffix(title, outlet_names):
    """Drop a trailing " - CNBC" / " | Reuters" naming one of the story's own
    outlets, so the outlet name doesn't count as a shared title word."""
    for sep in (" - ", " | ", " — ", " – "):
        head, found, tail = title.rpartition(sep)
        if found and head and tail.strip().lower() in outlet_names:
            return head
    return title


def _story_dedupe_titles(story, max_article_titles=5):
    outlet_names = set()
    for article in story.articles:
        source = getattr(article, "source", None)
        outlet = getattr(article, "outlet", None)
        if source:
            outlet_names.add(source.strip().lower())
        if outlet is not None and getattr(outlet, "name", None):
            outlet_names.add(outlet.name.strip().lower())

    titles = []
    if story.title:
        titles.append(story.title)
    if story.headline and story.headline != story.title:
        titles.append(story.headline)
    for article in story.articles[:max_article_titles]:
        if article.title:
            titles.append(article.title)
    return [_strip_outlet_suffix(title, outlet_names) for title in titles]


def _story_signature_tokens(story):
    tokens = set()
    for title in _story_dedupe_titles(story):
        tokens.update(normalize_title_tokens(title))
    return tokens


EDITION_DEDUPE_GENERIC_TOKENS = {
    "advances",
    "around",
    "asks",
    "call",
    "calls",
    "crowds",
    "deal",
    "desperate",
    "early",
    "experts",
    "faces",
    "gather",
    "guy",
    "her",
    "here",
    "house",
    "inside",
    "just",
    "live",
    "meets",
    "month",
    "more",
    "out",
    "panel",
    "press",
    "questions",
    "readies",
    "release",
    "releases",
    "running",
    "say",
    "scepticism",
    "security",
    "seeks",
    "senate",
    "spotlight",
    "talks",
    "test",
    "tight",
    "visit",
    "vote",
    "wire",
    "where",
    "wife",
    "win",
}

# Added 2026-10-01: edition 475 dropped "A'ja Wilson receives technical foul"
# as a duplicate of a Schumer/Cornell story on was/what/who, and a $200bn
# South Korea energy story as a duplicate of an Iowa steel mill on
# announce/announces/trump/watch. Function words and stock event words carry
# no event identity.
EDITION_DEDUPE_GENERIC_TOKENS |= {
    # function words TITLE_STOPWORDS (grouping) deliberately leaves in
    "about", "all", "also", "any", "are", "been", "being", "but", "can",
    "did", "does", "get", "gets", "got", "had", "has", "have", "his", "how",
    "its", "may", "most", "not", "now", "one", "our", "she", "than", "that",
    "their", "them", "then", "they", "this", "two", "very", "was", "were",
    "what", "when", "who", "why", "will", "you", "your",
    # stock news and event vocabulary
    "announce", "announced", "announces", "day", "first", "game", "games",
    "loss", "losses", "report", "reports", "season", "today", "update",
    "updates", "watch", "week", "wins", "year", "years",
    # outlet/site fragments and filler that survive the suffix strip
    "news", "com", "top", "again", "during", "down", "off", "man", "nears",
    "plan", "order", "orders", "coach",
    # edition 486 (2026-10-01): Gershkovich vs Kasparov on him/life/russia,
    # UK air base vs FlyDubai on attack/behind/iran
    "him", "life", "behind",
    # 2026-12-17 (reviews 12-15 and 12-16): "UK accuses Russia of
    # cyberattack" dropped against "Albanese at G20" on
    # cyberattack/leader/russia; a Saudi defence minister meeting against
    # Eisenkot at Mar-a-Lago on .../meet/...; the 65-article G20 story
    # against an India trade deal on g20/trump/unclear.
    "leader", "leaders", "meet", "unclear",
}


def _distinctive_shared_tokens(tokens_a, tokens_b):
    return {
        token for token in (tokens_a & tokens_b)
        if token not in EDITION_DEDUPE_GENERIC_TOKENS
    }


# Countries and the leaders who headline most days. Two stories about different
# events in the same war routinely share all three of russia/trump/ukraine (and
# their embeddings sit near 0.80 too): edition 683 and 684 both dropped
# "Ukraine resumes attacks on Russian oil refineries" as a duplicate of a
# Starlink story on exactly those words. They still count, since "Netanyahu
# fiery UN speech" or "Trump, Xi, Beijing" can be what marks a real duplicate,
# but a match made of names alone is not enough: at least one shared word must
# be something else. Demonyms are already folded into these by
# normalize_title_tokens (russian -> russia, chinese -> china).
EDITION_DEDUPE_NAME_TOKENS = COUNTRY_TOKENS | {
    "america", "american", "americans", "britain", "british", "europe",
    "european", "trump", "biden", "vance", "putin", "zelensky", "zelenskyy",
    "netanyahu", "xi_jinping", "starmer", "carney", "modi", "macron",
}


def _has_non_name_token(tokens):
    return any(token not in EDITION_DEDUPE_NAME_TOKENS for token in tokens)


# Shared title words alone over-match: by 2026-10-03 the remaining wrong skips
# shared real content words (arrests/charged/fbi, trump/republicans,
# college/football) that no word list should ignore. A word match now also
# needs the two stories' article embeddings to agree. Measured on the 22
# logged skips (10-01 to 10-03): real duplicates 0.78-0.97 (all but one
# >= 0.889), wrong matches 0.56-0.79; 0.80 drops every wrong skip and lets one
# borderline follow-up story through.
EDITION_DEDUPE_MIN_SIMILARITY = 0.80
# Same floor as story_view.has_good_original: blocked/paywalled articles have
# near-empty content and degenerate embeddings that match each other.
EDITION_DEDUPE_CONTENT_FLOOR = 500


def _story_embedding_centroid(story):
    """Unit-length mean embedding of the story's readable articles, or None."""
    vectors = []
    for article in getattr(story, "articles", None) or []:
        embedding = getattr(article, "embedding", None)
        if embedding is None or len(getattr(article, "content", None) or "") < EDITION_DEDUPE_CONTENT_FLOOR:
            continue
        vectors.append(np.asarray(embedding, dtype=float))
    if not vectors:
        return None
    centroid = np.mean(vectors, axis=0)
    norm = np.linalg.norm(centroid)
    return centroid / norm if norm else None


def _stories_semantically_differ(story_a, story_b):
    """True only when both stories have usable embeddings and they disagree.
    No embeddings (e.g. an Ollama outage) means no veto: the word match stands."""
    centroid_a = _story_embedding_centroid(story_a)
    centroid_b = _story_embedding_centroid(story_b)
    if centroid_a is None or centroid_b is None:
        return False
    return float(centroid_a @ centroid_b) < EDITION_DEDUPE_MIN_SIMILARITY


def stories_look_duplicate_for_edition(story_a, story_b):
    titles_a = _story_dedupe_titles(story_a)
    titles_b = _story_dedupe_titles(story_b)

    # A near-identical title pair is strong evidence, but not proof: a
    # newsletter title ("Mary Peltola flips Alaska's Senate seat. And, Nvidia
    # won't reinstate Jensen Huang") or two events sharing one setting
    # ("...as Xi meets Carney ahead of APEC summit" / "Trump arrives ...
    # ahead of Xi Jinping summit") matches a title from an unrelated story.
    # So this path gets the same embedding veto as the word match below
    # (2026-11-18): those two pairs sat at 0.575 and 0.641; replaying 12
    # days of logged skips, the other 37 near-title skips were all >= 0.80.
    for title_a in titles_a:
        for title_b in titles_b:
            if titles_are_near_duplicates(title_a, title_b):
                return not _stories_semantically_differ(story_a, story_b)

    tokens_a = _story_signature_tokens(story_a)
    tokens_b = _story_signature_tokens(story_b)
    shared_tokens = tokens_a & tokens_b
    distinctive_shared = _distinctive_shared_tokens(tokens_a, tokens_b)
    word_match = len(distinctive_shared) >= 3
    if not _has_non_name_token(distinctive_shared):
        return False
    if not word_match:
        outlets_a = {((article.outlet.name or "").strip().lower()) for article in story_a.articles if article.outlet and article.outlet.name}
        outlets_b = {((article.outlet.name or "").strip().lower()) for article in story_b.articles if article.outlet and article.outlet.name}
        word_match = bool(outlets_a & outlets_b) and len(distinctive_shared) >= 2 and len(shared_tokens) >= 3

    return word_match and not _stories_semantically_differ(story_a, story_b)


# Running-story cap (2026-11-14, Regis). One big scandal can fill an edition
# with angles the same-event check rightly keeps apart: edition 793 ran five
# Nvidia/Huang stories (testimony calls, export controls, a Democratic probe,
# the resignation, the Megaspeed blacklist), each pair at 0.66-0.82 similarity,
# under the 0.80 floor above. So at most EDITION_RUNNING_STORY_CAP kept stories
# may form one running story: stories linked, directly or through each other,
# by a shared proper noun in their headlines (a capitalised word other than the
# first; headlines are written in sentence case) whose article embeddings are
# at least EDITION_RUNNING_STORY_MIN_SIMILARITY alike.
#
# Shared title WORDS were tried first and don't work: 111 wrong drops over 49
# editions (alleged, democrats, congress...), and "nvidia" is about as common
# in titles as "alleged" (0.66% vs 0.69% of all titles), so word frequency
# can't tell them apart either. Proper nouns in headlines, less the ones below,
# capped only the five Nvidia stories in editions 789-793 and nothing else in
# a 77-edition replay. Only the generated headline is used: article titles are
# in title case, where every word is capitalised.
EDITION_RUNNING_STORY_CAP = 2
EDITION_RUNNING_STORY_MIN_SIMILARITY = 0.60

# Proper nouns that headline unrelated stories every day: parties,
# institutions, leagues, calendar words and US states. Countries and leaders
# are already in EDITION_DEDUPE_NAME_TOKENS. Add here, with a regression case
# in tests/test_edition_running_story.py, rather than lowering the cap.
EDITION_RUNNING_STORY_COMMON_TOKENS = {
    "democrat", "democrats", "democratic", "dem", "dems", "republican",
    "republicans", "gop", "senate", "house", "congress", "white", "supreme",
    "court", "doj", "fbi", "cia", "ice", "dhs", "pentagon", "justice",
    "department", "state", "states", "usa", "nato", "eu", "un", "federal",
    "fed", "nfl", "nba", "mlb", "nhl", "ncaa", "cfp", "sec", "ceo",
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "monday", "tuesday",
    "wednesday", "thursday", "friday", "saturday", "sunday", "new", "north",
    "south", "east", "west", "city", "county", "national", "international",
    "world", "global", "black", "christmas", "olympics", "olympic",
    # Holidays: every story that week says "Thanksgiving"; on 2026-11-27/28 it
    # capped an Allstate outage and a storm power story as part of the
    # Macy's parade.
    "thanksgiving", "easter", "halloween", "hanukkah", "passover", "ramadan",
    "eid", "diwali", "kwanzaa", "juneteenth", "valentine", "eve", "day",
    # US states (two-word names by their distinctive half)
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho",
    "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "hampshire", "jersey",
    "mexico", "york", "carolina", "dakota", "ohio", "oklahoma", "oregon",
    "pennsylvania", "rhode", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "wisconsin", "wyoming",
}

_HEADLINE_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'’.&-]*")


def headline_proper_tokens(headline):
    """Normalized tokens of the capitalised words in a sentence-case headline,
    skipping the first word and common proper nouns."""
    tokens = set()
    for index, word in enumerate(_HEADLINE_WORD.findall(headline or "")):
        if index == 0 or not word[0].isupper():
            continue
        for token in normalize_title_tokens(word):
            if (
                token.isdigit()
                or token in EDITION_DEDUPE_GENERIC_TOKENS
                or token in EDITION_DEDUPE_NAME_TOKENS
                or token in EDITION_RUNNING_STORY_COMMON_TOKENS
            ):
                continue
            tokens.add(token)
    return tokens


def stories_share_running_story(story_a, story_b):
    """The shared headline proper nouns linking two stories into one running
    story, or an empty set. Needs a generated headline on both (single-article
    stories have none) and usable embeddings that agree."""
    shared = headline_proper_tokens(story_a.headline) & headline_proper_tokens(story_b.headline)
    if not shared:
        return set()
    centroid_a = _story_embedding_centroid(story_a)
    centroid_b = _story_embedding_centroid(story_b)
    if centroid_a is None or centroid_b is None:
        return set()
    if float(centroid_a @ centroid_b) < EDITION_RUNNING_STORY_MIN_SIMILARITY:
        return set()
    return shared


def running_story_members(story, kept_stories, link=stories_share_running_story):
    """Kept stories in the same running story as `story`: those it links to,
    and the kept stories linked to them in turn. Returns (members, shared
    words of the direct links)."""
    direct = []
    words = set()
    for kept in kept_stories:
        shared = link(story, kept)
        if shared:
            direct.append(kept)
            words |= shared
    members = list(direct)
    frontier = list(direct)
    while frontier:
        current = frontier.pop()
        for kept in kept_stories:
            if kept in members:
                continue
            if link(current, kept):
                members.append(kept)
                frontier.append(kept)
    return members, words


def _story_balance_bucket(story):
    counts = {
        "leftish": 0,
        "center": 0,
        "rightish": 0,
        "unrated": 0,
    }
    for article in original_articles(story.articles):
        score = article.bias_score
        if score is None and article.outlet:
            score = article.outlet.bias_score
        bucket = bias_bucket_for_score(score)
        if bucket in ("left", "lean_left"):
            counts["leftish"] += 1
        elif bucket in ("right", "lean_right"):
            counts["rightish"] += 1
        elif bucket == "center":
            counts["center"] += 1
        else:
            counts["unrated"] += 1

    leftish = counts["leftish"]
    center = counts["center"]
    rightish = counts["rightish"]
    rated_total = leftish + center + rightish

    if rated_total == 0:
        return "unrated"

    # A story with comparable left/right coverage should not be treated as
    # ideologically dominated just because of dict insertion order.
    if leftish and rightish and abs(leftish - rightish) <= 1:
        return "center"

    if center >= leftish and center >= rightish:
        return "center"
    if rightish > leftish:
        return "rightish"
    return "leftish"


def _story_has_left_and_right_coverage(story):
    has_leftish = False
    has_rightish = False

    for article in original_articles(story.articles):
        score = article.bias_score
        if score is None and article.outlet:
            score = article.outlet.bias_score
        bucket = bias_bucket_for_score(score)

        if bucket in ("left", "lean_left"):
            has_leftish = True
        elif bucket in ("right", "lean_right"):
            has_rightish = True

        if has_leftish and has_rightish:
            return True

    return False


def _story_primary_outlet(story):
    outlet_counts = {}
    for article in original_articles(story.articles):
        if not article.outlet or not article.outlet.name:
            continue
        key = article.outlet.name.strip()
        if not key:
            continue
        outlet_counts[key] = outlet_counts.get(key, 0) + 1
    if not outlet_counts:
        return "unknown"
    return max(sorted(outlet_counts.items()), key=lambda item: item[1])[0]


def _story_outlet_count(story):
    """Distinct outlets among a story's articles (articles with no outlet
    count by their source name, so an unlinked article isn't ignored)."""
    keys = set()
    for article in original_articles(story.articles):
        if article.outlet_id is not None:
            keys.add(("id", article.outlet_id))
        elif article.source:
            keys.add(("name", article.source.strip().lower()))
    return len(keys)


def _first_story_article(story):
    for article in story.articles:
        if article is not None:
            return article
    return None


def new_original_article_count(story, since):
    """Original (non-copy) articles fetched after `since`; all of them when
    there is no previous edition."""
    originals = original_articles(story.articles)
    if since is None:
        return len(originals)
    return sum(1 for article in originals if article.fetched_at and article.fetched_at > since)


# Larger story wins a same-event match (2026-12-17, Regis). The selection
# below keeps whichever duplicate the ranker put first, and the ranker often
# prefers a small angle: eds. 854, 856 and 857 kept a 4- or 15-article angle
# and dropped the main G20 / Eisenkot story (24-65 articles). Size is the
# articles new since the previous edition, not the total, so a long-running
# story with one new article doesn't push out the new development the ranker
# picked (the 91-article Eisenkot story vs the Oct 7 inquiry, ed. 855).
def prefer_larger_same_event_stories(candidates, size, look_duplicate=None):
    """`candidates` is the ranked list of (story, has_updates). Walks it in
    order keeping one representative per same-event group; a later story that
    matches a representative and is strictly larger (by `size`) takes the
    representative's place, and the representative is dropped. A smaller
    match stays where it is (the selection's own check skips it as before).
    Returns (new list, [(dropped, replaced_by), ...])."""
    look_duplicate = look_duplicate or stories_look_duplicate_for_edition
    result = list(candidates)
    representatives = []  # indexes into result
    removed = set()
    swaps = []
    sizes = {}

    def size_of(story):
        if story.id not in sizes:
            sizes[story.id] = size(story)
        return sizes[story.id]

    for index, (story, _) in enumerate(candidates):
        matched = None
        for rep_index in representatives:
            if look_duplicate(story, result[rep_index][0]):
                matched = rep_index
                break
        if matched is None:
            representatives.append(index)
            continue
        representative = result[matched][0]
        if size_of(story) > size_of(representative):
            swaps.append((representative, story))
            result[matched] = candidates[index]
            removed.add(index)
    return [pair for index, pair in enumerate(result) if index not in removed], swaps


def story_has_two_sides(story):
    """Rated original articles from at least two of left-ish / center /
    right-ish. Unrated articles don't count."""
    sides = set()
    for article in original_articles(story.articles):
        score = article.bias_score
        if score is None and article.outlet:
            score = article.outlet.bias_score
        bucket = bias_bucket_for_score(score)
        if bucket in ("left", "lean_left"):
            sides.add("left")
        elif bucket in ("right", "lean_right"):
            sides.add("right")
        elif bucket == "center":
            sides.add("center")
        if len(sides) >= 2:
            return True
    return False


# Top 10 needs two sides (2026-12-17, Regis): a story covered by one side only
# ran at #2 (ed. 859, 0/0/5) and #18 (ed. 857) with its sources' verdicts as
# the headline and summary. Such a story still runs, below #10. If fewer than
# 10 stories have two sides, the best-ranked one-sided stories fill the gap.
TOP_SLOTS_NEEDING_TWO_SIDES = 10


def order_with_two_sided_top(ranked, has_two_sides=None, top=TOP_SLOTS_NEEDING_TWO_SIDES):
    """`ranked` is the display order. Returns it with one-sided stories moved
    below the first `top` slots, keeping score order within each part."""
    has_two_sides = has_two_sides or story_has_two_sides
    slots = min(top, len(ranked))
    flags = [has_two_sides(pair[0]) for pair in ranked]
    one_sided_allowed = max(0, slots - sum(flags))
    head, tail = [], []
    for pair, two_sided in zip(ranked, flags):
        if len(head) < slots and (two_sided or one_sided_allowed > 0):
            if not two_sided:
                one_sided_allowed -= 1
            head.append(pair)
        else:
            tail.append(pair)
    return head + tail


def publish_edition():
    """
    Create an Edition record for the current fetch cycle.
    Determines edition type (morning: 5am-4:59pm, evening: 5pm-4:59am) from Eastern time.
    Only includes stories that are new since the last edition, or have received
    new articles since then. Prefers stories covered by two or more outlets and
    only falls back to single-outlet stories when needed to fill the edition.
    Skips if this edition slot already exists.
    """
    from zoneinfo import ZoneInfo
    from aggregator.models import Edition, Story, EditionStory

    eastern = ZoneInfo('America/New_York')
    now_eastern = datetime.now(eastern)
    hour = now_eastern.hour
    today = now_eastern.date()

    edition_type = 'morning' if 5 <= hour < 17 else 'evening'

    # Skip if this edition slot already published
    existing = Edition.query.filter_by(date=today, edition_type=edition_type).first()
    if existing:
        logger.info(f"[Edition] {edition_type} edition for {today} already published, skipping.")
        return {
            "status": "skipped_existing",
            "edition_id": existing.id,
            "date": str(today),
            "edition_type": edition_type,
            "story_count": existing.edition_stories.count(),
        }

    # Only suppress repeats from the immediately previous edition. Older
    # stories may return if they remain important in a later news cycle.
    prev_edition = Edition.query.filter(
        Edition.published == True
    ).order_by(Edition.created_at.desc()).first()
    prev_published_at = prev_edition.created_at if prev_edition else None
    prev_story_ids = set()
    if prev_edition:
        prev_story_ids = {es.story_id for es in prev_edition.edition_stories.all()}

    # Get top scored stories as candidates. Pull extra depth so suppressing
    # unchanged previous-edition stories does not leave the edition short.
    eligible_query, latest_fetched_at = edition_candidate_query()
    candidates = eligible_query.filter(
        Story.headline_score > 0
    ).order_by(Story.headline_score.desc()).limit(100).all()

    # Fallback for deployments running without the private headline-ranking
    # plugin: nothing in the open-source code assigns Story.headline_score, so
    # every story stays at 0 and the score gate above returns no candidates --
    # which leaves the edition (and therefore all automatic summary/deep-report
    # generation, which only runs over the latest edition) empty forever. When
    # that happens, fall back to recent stories ordered by recency and let the
    # multi-article preference and bias balancing below rank them, so the
    # open-source app can still publish editions on its own. When the ranking
    # plugin IS active, at least one story scores > 0 and this branch is skipped,
    # leaving the scored behavior unchanged.
    if not candidates:
        candidates = eligible_query.order_by(latest_fetched_at.desc()).limit(100).all()
        if candidates:
            logger.info(
                "[Edition] No stories have a positive headline_score "
                "(headline-ranking plugin inactive); falling back to %d recent "
                "stories ordered by their newest article.",
                len(candidates),
            )

    # Exclude stories with no scraped content on any article, and
    # single-article stories with generic roundup titles.
    filtered_candidates = []
    for story in candidates:
        first_article = _first_story_article(story)
        if first_article is None:
            logger.warning(
                "[Edition] Skipping story %s with no articles attached.",
                story.id,
            )
            continue

        from news_fetcher.summarizer import strip_html, story_has_readable_prompt_text
        has_readable_content = any(
            len(strip_html(a.content or "").strip()) >= 200 for a in story.articles
        )
        if not has_readable_content:
            logger.warning(
                "[Edition] Skipping story %s — no article has readable content (%s article(s)).",
                story.id, len(story.articles),
            )
            continue
        # A story with no text yet will only get one if the articles its
        # summary is written from are readable (103110 went out empty: its one
        # readable article was a misgrouped outlier the summary leaves out).
        # A story that already has its text keeps it, so it isn't affected.
        if not story.summary and not story_has_readable_prompt_text(story):
            logger.warning(
                "[Edition] Skipping story %s — no summary yet and its readable article(s) "
                "are outliers the summary would leave out.", story.id,
            )
            continue

        if len(story.articles) == 1 and (
            is_generic_roundup_title(story.title) or
            is_generic_roundup_title(first_article.title)
        ):
            continue

        filtered_candidates.append(story)

    candidates = filtered_candidates

    eligible_multi = []
    eligible_single = []
    seen_story_ids = set()

    for story in candidates:
        if story.id in seen_story_ids:
            continue
        seen_story_ids.add(story.id)
        # "Multi" means two or more OUTLETS, not articles: one outlet's pair
        # (a 60 Minutes transcript plus its write-up, a run of Fox sportsbook
        # promos) otherwise jumps ahead of every single-source story.
        # Replayed over 20 editions on 2026-10-06: ~1.3 swaps per edition,
        # one-outlet pairs out, multi-outlet stories in.
        target_eligible = eligible_multi if _story_outlet_count(story) >= 2 else eligible_single

        if story.id not in prev_story_ids:
            # New story not in previous edition
            target_eligible.append((story, False))
        elif prev_published_at:
            # Story was in previous edition — only include if new articles arrived
            new_articles = [
                a for a in story.articles
                if a.fetched_at and a.fetched_at > prev_published_at
            ]
            if new_articles:
                target_eligible.append((story, True))

    eligible = eligible_multi + eligible_single

    # Final dedup safety net — ensures no story_id appears twice
    # regardless of how eligible was built
    seen = set()
    deduped = []
    for story, has_updates in eligible:
        if story.id not in seen:
            seen.add(story.id)
            deduped.append((story, has_updates))
    top_20 = []
    # Stories skipped as duplicates, each once: the selection passes below see
    # the same candidate up to four times, and counting every refusal made the
    # total about a third higher than the logged skips (12 counted against 4
    # logged in ed. 861). The count is now taken from these sets at the end.
    logged_duplicate_ids = set()

    deduped, larger_swaps = prefer_larger_same_event_stories(
        deduped, lambda story: new_original_article_count(story, prev_published_at))
    for dropped, larger in larger_swaps:
        logged_duplicate_ids.add(dropped.id)
        logger.info(
            "[Edition] Skipping same-event duplicate candidate %s '%s' -- larger %s '%s' takes its place (%s vs %s new original articles)",
            dropped.id, (dropped.headline or dropped.title or "")[:90],
            larger.id, (larger.headline or larger.title or "")[:90],
            new_original_article_count(dropped, prev_published_at),
            new_original_article_count(larger, prev_published_at),
        )

    def is_duplicate_of_kept(story):
        """Same-event check against the stories kept so far. Logs each skipped
        story once, with the kept story it matched, so a wrong skip can be
        audited (previously only the last fill loop logged, without the match)."""
        for kept_story, _ in top_20:
            if stories_look_duplicate_for_edition(story, kept_story):
                if story.id not in logged_duplicate_ids:
                    logged_duplicate_ids.add(story.id)
                    logger.info(
                        "[Edition] Skipping same-event duplicate candidate %s '%s' -- matches kept %s '%s'",
                        story.id, (story.headline or story.title or "")[:90],
                        kept_story.id, (kept_story.headline or kept_story.title or "")[:90],
                    )
                return True
        members, shared = running_story_members(story, [kept for kept, _ in top_20], link=running_story_link)
        if len(members) >= EDITION_RUNNING_STORY_CAP:
            if story.id not in logged_running_story_ids:
                logged_running_story_ids.add(story.id)
                running_story_skip_ids.append(story.id)
                logger.info(
                    "[Edition] Skipping running-story candidate %s '%s' -- %s kept stories already on it (%s), shared %s",
                    story.id, (story.headline or story.title or "")[:90],
                    len(members), ", ".join(str(kept.id) for kept in members),
                    "/".join(sorted(shared)),
                )
            return True
        return False

    running_story_links = {}

    def running_story_link(story_a, story_b):
        """stories_share_running_story(), cached per pair for this publish."""
        key = (min(story_a.id, story_b.id), max(story_a.id, story_b.id))
        if key not in running_story_links:
            running_story_links[key] = stories_share_running_story(story_a, story_b)
        return running_story_links[key]

    logged_running_story_ids = set()
    running_story_skip_ids = []
    constrained_skip_counts = {
        "bias_cap": 0,
        "outlet_cap": 0,
    }
    balance_bucket_counts = {
        "leftish": 0,
        "center": 0,
        "rightish": 0,
        "unrated": 0,
    }
    mixed_coverage_count = 0
    outlet_story_counts = {}
    max_stories_per_balance_bucket = 8
    max_stories_per_primary_outlet = 4
    target_mixed_coverage_stories = 8
    target_minimums = {
        "leftish": 7,
        "center": 7,
        "rightish": 5,
    }
    available_by_bucket = {
        "leftish": 0,
        "center": 0,
        "rightish": 0,
        "unrated": 0,
    }
    for story, _ in deduped:
        available_by_bucket[_story_balance_bucket(story)] += 1

    def can_add_balanced(story):
        balance_bucket = _story_balance_bucket(story)
        primary_outlet = _story_primary_outlet(story)

        if balance_bucket_counts.get(balance_bucket, 0) >= max_stories_per_balance_bucket:
            constrained_skip_counts["bias_cap"] += 1
            return False
        if outlet_story_counts.get(primary_outlet, 0) >= max_stories_per_primary_outlet:
            constrained_skip_counts["outlet_cap"] += 1
            return False
        return True

    def add_story(story, has_updates):
        nonlocal mixed_coverage_count
        balance_bucket = _story_balance_bucket(story)
        primary_outlet = _story_primary_outlet(story)
        balance_bucket_counts[balance_bucket] = balance_bucket_counts.get(balance_bucket, 0) + 1
        outlet_story_counts[primary_outlet] = outlet_story_counts.get(primary_outlet, 0) + 1
        if _story_has_left_and_right_coverage(story):
            mixed_coverage_count += 1
        top_20.append((story, has_updates))

    # First reserve room for high-ranked stories that already have both
    # leftish and rightish coverage, then fill major balance buckets.
    selected_ids = set()
    for story, has_updates in deduped:
        if len(top_20) >= 20:
            break
        if not _story_has_left_and_right_coverage(story):
            continue
        if is_duplicate_of_kept(story):
            continue
        if not can_add_balanced(story):
            continue
        add_story(story, has_updates)
        selected_ids.add(story.id)
        if mixed_coverage_count >= target_mixed_coverage_stories:
            break

    for bucket in ("rightish", "center", "leftish"):
        if len(top_20) >= 20:
            break
        target = min(target_minimums[bucket], available_by_bucket.get(bucket, 0))
        if target <= 0:
            continue
        for story, has_updates in deduped:
            if len(top_20) >= 20:
                break
            if story.id in selected_ids:
                continue
            if _story_balance_bucket(story) != bucket:
                continue
            if is_duplicate_of_kept(story):
                continue
            if not can_add_balanced(story):
                continue
            add_story(story, has_updates)
            selected_ids.add(story.id)
            if balance_bucket_counts.get(bucket, 0) >= target or len(top_20) >= 20:
                break

    for story, has_updates in deduped:
        if len(top_20) >= 20:
            break
        if story.id in selected_ids:
            continue
        if is_duplicate_of_kept(story):
            continue
        if not can_add_balanced(story):
            continue
        add_story(story, has_updates)
        if len(top_20) >= 20:
            break

    # If caps left us short, fill remaining slots from same deduped list
    # while still preserving same-event dedupe and hard outlet caps. Bias caps
    # are relaxed only when every remaining candidate would breach them.
    if len(top_20) < 20:
        selected_ids = {story.id for story, _ in top_20}
        for relax_bias_cap in (False, True):
            for story, has_updates in deduped:
                if len(top_20) >= 20:
                    break
                if story.id in selected_ids:
                    continue
                if is_duplicate_of_kept(story):
                    continue

                balance_bucket = _story_balance_bucket(story)
                primary_outlet = _story_primary_outlet(story)
                if outlet_story_counts.get(primary_outlet, 0) >= max_stories_per_primary_outlet:
                    constrained_skip_counts["outlet_cap"] += 1
                    continue
                if (
                    not relax_bias_cap and
                    balance_bucket_counts.get(balance_bucket, 0) >= max_stories_per_balance_bucket
                ):
                    constrained_skip_counts["bias_cap"] += 1
                    continue

                add_story(story, has_updates)
                selected_ids.add(story.id)
            if len(top_20) >= 20:
                break

    if len(top_20) > 20:
        logger.warning(
            "[Edition] Selection produced %s stories; trimming to 20.",
            len(top_20),
        )
        top_20 = top_20[:20]

    if not top_20:
        logger.warning(f"[Edition] No stories available for {edition_type} edition on {today}.")
        return {
            "status": "empty",
            "date": str(today),
            "edition_type": edition_type,
            "story_count": 0,
        }

    edition = Edition(date=today, edition_type=edition_type)
    db.session.add(edition)
    db.session.flush()

    # Selection above balances political/outlet diversity, which can pick a
    # lower-scored story before a higher-scored one. Display order should
    # still reflect importance, so sort by headline_score after selection.
    top_20.sort(key=lambda pair: pair[0].headline_score or 0, reverse=True)
    score_order_ids = [story.id for story, _ in top_20]
    top_20 = order_with_two_sided_top(top_20)
    moved_below_top = [
        story.id for story, _ in top_20[TOP_SLOTS_NEEDING_TWO_SIDES:]
        if story.id in score_order_ids[:TOP_SLOTS_NEEDING_TWO_SIDES]
    ]
    if moved_below_top:
        logger.info(
            "[Edition] One-sided stories moved below #%s: %s",
            TOP_SLOTS_NEEDING_TWO_SIDES, ", ".join(str(story_id) for story_id in moved_below_top),
        )

    updated_repeat_count = 0
    carryover_count = 0
    for rank, (story, has_updates) in enumerate(top_20, 1):
        if has_updates:
            updated_repeat_count += 1
        elif story.id in prev_story_ids:
            carryover_count += 1
        es = EditionStory(
            edition_id=edition.id,
            story_id=story.id,
            rank=rank,
            headline_score_at_publish=story.headline_score,
            has_updates=has_updates,
        )
        db.session.add(es)

    db.session.commit()
    dedupe_skip_count = len(logged_duplicate_ids | set(running_story_skip_ids))
    logger.info(
        f"[Edition] Published {edition_type} edition for {today} "
        f"with {len(top_20)} stories ({carryover_count} unchanged carry-overs, "
        f"{updated_repeat_count} repeated stories with new updates, "
        f"{dedupe_skip_count} same-event candidates skipped "
        f"(of which {len(running_story_skip_ids)} for the running-story cap), "
        f"caps_skipped bias={constrained_skip_counts['bias_cap']} outlet={constrained_skip_counts['outlet_cap']}, "
        f"mixed_coverage={mixed_coverage_count}, balance={balance_bucket_counts})."
    )
    return {
        "status": "published",
        "edition_id": edition.id,
        "date": str(today),
        "edition_type": edition_type,
        "story_count": len(top_20),
        "carryover_count": carryover_count,
        "updated_repeat_count": updated_repeat_count,
        "dedupe_skip_count": dedupe_skip_count,
        "running_story_skip_count": len(running_story_skip_ids),
        "larger_duplicate_swap_count": len(larger_swaps),
        "one_sided_moved_below_top": len(moved_below_top),
        "mixed_coverage_count": mixed_coverage_count,
        "balance_bucket_counts": balance_bucket_counts,
        "caps_skipped_bias": constrained_skip_counts["bias_cap"],
        "caps_skipped_outlet": constrained_skip_counts["outlet_cap"],
    }
