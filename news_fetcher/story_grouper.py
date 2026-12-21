# muckscraperHeadlinesGoogleNEW/news_fetcher/story_grouper.py
# news_fetcher/story_grouper.py

import os
import re
import unicodedata
import numpy as np
import logging
from dataclasses import dataclass, field
from functools import lru_cache
from langfuse import Langfuse
from langfuse.decorators import observe, langfuse_context

from news_fetcher import llm_client

logger = logging.getLogger(__name__)

langfuse = Langfuse(
    public_key=os.environ.get("LANGFUSE_PUBLIC_KEY", ""),
    secret_key=os.environ.get("LANGFUSE_SECRET_KEY", ""),
    host=os.environ.get("LANGFUSE_HOST", "http://localhost:3000")
)

EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "nomic-embed-text")

SIMILARITY_THRESHOLD = 0.92
LOWER_THRESHOLD = 0.68

TITLE_STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "for", "to", "in", "on", "at",
    "after", "amid", "over", "with", "from", "into", "by", "new",
    "latest", "against", "says", "say", "just", "still", "could", "would",
    "us", "u", "s",
}

# Canonical country/major-territory tokens for the entity veto in
# ask_ollama_for_match(). Deliberately not an exhaustive ISO-3166 list --
# just the countries that actually show up often enough in this pipeline's
# feed to be worth a false-positive-free identity check. Extend as new
# gaps show up in production audits rather than trying to guess ahead.
# A handful of these double as common English words or US state names
# (georgia, jordan, turkey, chad) -- left in deliberately, since the veto
# only fires on *disjoint* country sets, so an ambiguous shared token just
# means the veto quietly doesn't fire for that case, never that it fires
# wrongly.
COUNTRY_TOKENS = {
    "nepal", "india", "pakistan", "bangladesh", "afghanistan", "china",
    "japan", "korea", "taiwan", "russia", "ukraine", "belarus", "poland",
    "germany", "france", "spain", "italy", "portugal", "greece", "turkey",
    "netherlands", "belgium", "austria", "switzerland", "hungary",
    "romania", "bulgaria", "serbia", "croatia", "sweden", "norway",
    "denmark", "finland", "ireland", "iceland", "haiti", "cuba", "mexico",
    "colombia", "venezuela", "brazil", "argentina", "chile", "peru",
    "ecuador", "bolivia", "paraguay", "uruguay", "canada", "guatemala",
    "honduras", "nicaragua", "panama", "iran", "iraq", "syria", "israel",
    "palestine", "gaza", "lebanon", "jordan", "egypt", "libya", "sudan",
    "somalia", "ethiopia", "kenya", "nigeria", "ghana", "chad", "mali",
    "niger", "uganda", "rwanda", "congo", "zimbabwe", "zambia",
    "mozambique", "morocco", "algeria", "tunisia", "yemen", "qatar",
    "kuwait", "bahrain", "oman", "vietnam", "thailand", "cambodia",
    "myanmar", "laos", "philippines", "indonesia", "malaysia", "singapore",
    "australia", "zealand", "fiji",
}

TITLE_TOKEN_REPLACEMENTS = {
    "xi": "xi_jinping",
    "jinping": "xi_jinping",
    "russian": "russia",
    "ukrainian": "ukraine",
    "nepali": "nepal",
    "nepalese": "nepal",
    "haitian": "haiti",
    "iranian": "iran",
    "iraqi": "iraq",
    "syrian": "syria",
    "israeli": "israel",
    "palestinian": "palestine",
    "lebanese": "lebanon",
    "egyptian": "egypt",
    "nigerian": "nigeria",
    "pakistani": "pakistan",
    "afghan": "afghanistan",
    "indian": "india",
    "japanese": "japan",
    "korean": "korea",
    "taiwanese": "taiwan",
    "mexican": "mexico",
    "colombian": "colombia",
    "venezuelan": "venezuela",
    "brazilian": "brazil",
    "canadian": "canada",
    "turkish": "turkey",
    "chinese": "china",
    "pm": "prime_minister",
    "prime": "prime_minister",
    "minister": "prime_minister",
    "orbán": "orban",
    "péter": "peter",
    "cpi": "inflation",
    "hospitalized": "injured",
    "hospitalizes": "injures",
    "injures": "injured",
    "wounded": "injured",
    "dies": "dead",
    "died": "dead",
    "deaths": "dead",
    "evacuated": "evacuate",
    "evacuating": "evacuate",
    "evacuation": "evacuate",
    "disembark": "evacuate",
    "disembarking": "evacuate",
    "years": "year",
    "ejected": "eject",
    "ejection": "eject",
    "elbowing": "elbow",
    "swinging": "swing",
    "surges": "rise",
    "surged": "rise",
    "spikes": "rise",
    "spiked": "rise",
    "soars": "rise",
    "soared": "rise",
    "jumps": "rise",
    "jumped": "rise",
    "accelerated": "rise",
    "shooting": "gunfire",
    "shots": "gunfire",
    "gunshots": "gunfire",
    "gunshot": "gunfire",
    "fired": "gunfire",
    "flees": "escape",
    "fled": "escape",
    "flee": "escape",
    "sentenced": "sentence",
    "sentencing": "sentence",
    "poisoning": "poison",
    "poisoned": "poison",
    "testify": "hearing",
    "testifies": "hearing",
    "testified": "hearing",
    "testimony": "hearing",
    "hearings": "hearing",
    "lawmakers": "congress",
    "lawmaker": "congress",
    "house": "congress",
    "congressional": "congress",
    "says": "say",
    "calls": "call",
    "sees": "say",
}


@observe()
def get_embedding(text):
    langfuse_context.update_current_observation(
        input=text,
        metadata={"model": EMBEDDING_MODEL, "provider": llm_client.EMBEDDING_PROVIDER}
    )
    embedding = llm_client.get_embedding(text)
    if embedding:
        langfuse_context.update_current_observation(output=str(embedding))
    return embedding


def cosine_similarity(vec1, vec2):
    a = np.array(vec1)
    b = np.array(vec2)
    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return float(np.dot(a, b) / (norm_a * norm_b))


def strip_to_snippet(html_content, max_chars=300):
    """Strip HTML tags and return a plain text snippet for LLM context."""
    if not html_content:
        return ""
    text = re.sub(r'<[^<>]+>', ' ', html_content)
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:max_chars]


def strip_video_prefix(title):
    """
    Remove common video/media prefixes that distort embeddings.
    Returns the cleaned title string.
    """
    import re
    prefixes = [
        r'^WATCH\s*:\s*',
        r'^\[WATCH\]\s*',
        r'^WATCH\s*-\s*',
        r'^VIDEO\s*:\s*',
        r'^\[VIDEO\]\s*',
        r'^VIDEO\s*-\s*',
        r'^LISTEN\s*:\s*',
        r'^\[LISTEN\]\s*',
        r'^BREAKING\s*:\s*',
        r'^LIVE\s*:\s*',
        r'^LIVE UPDATES?\s*:\s*',
        r'^UPDATE\s*:\s*',
        r'^PHOTOS?\s*:\s*',
        r'^GALLERY\s*:\s*',
    ]
    for pattern in prefixes:
        title = re.sub(pattern, '', title, flags=re.IGNORECASE).strip()
    return title


@lru_cache(maxsize=32768)
def normalize_title_tokens(title):
    """Normalize headline wording for conservative near-duplicate checks.

    Cached: every new article re-scans the whole recent-stories pool
    (~3,440 stories as of the 2026-07-02 audit), re-tokenizing each story's
    title/headline from scratch every time even though most don't change
    between comparisons within the same run (~2 min/run). maxsize is a
    generous multiple of the current story count rather than unbounded --
    the scheduler process runs for days, so an unbounded cache would grow
    forever; this one just LRU-evicts stale titles from earlier runs as new
    ones come in. The size has to stay above the number of titles one pass
    cycles through (two per story in the lookback window): a cyclic scan over
    more titles than the cache holds misses every time, which cost about
    190 ms per article at 6,000 stories against about 5 ms when it fit.
    Callers must never mutate the returned set in place (only
    read via intersection/union-into-a-copy) since the same set object is
    handed back on every cache hit -- true everywhere it's called today.
    """
    cleaned = strip_video_prefix(title or "")
    cleaned = cleaned.replace("’", "'")
    cleaned = unicodedata.normalize("NFKD", cleaned).encode("ascii", "ignore").decode("ascii").lower()
    cleaned = re.sub(r"\b([a-z0-9]+)'s\b", r"\1", cleaned)
    replacements = (
        ("u.s.", "us"),
        ("u.s", "us"),
        ("cease-fire", "ceasefire"),
        ("cease fire", "ceasefire"),
        ("strikes down", "blocks"),
        ("ruled against", "blocks"),
        ("rules against", "blocks"),
        ("invalidates", "blocks"),
        ("rejects", "blocks"),
        ("blocked", "blocks"),
        ("tariffs", "tariff"),
        ("trump's", "trump"),
    )
    for old, new in replacements:
        cleaned = cleaned.replace(old, new)

    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    tokens = []
    for token in cleaned.split():
        token = TITLE_TOKEN_REPLACEMENTS.get(token, token)
        if token in TITLE_STOPWORDS or len(token) < 3:
            continue
        if token == "universal" or token == "global":
            token = "broad"
        tokens.append(token)
    return set(tokens)


def shared_title_tokens(title_a, title_b):
    return normalize_title_tokens(title_a) & normalize_title_tokens(title_b)


def extract_countries(title, extra_titles=None):
    """Recognized COUNTRY_TOKENS mentioned in title (plus optional extra_titles)."""
    tokens = set(normalize_title_tokens(title))
    for extra in (extra_titles or []):
        if extra:
            tokens |= normalize_title_tokens(extra)
    return tokens & COUNTRY_TOKENS


# Stock event vocabulary that two unrelated stories routinely share. Used ONLY
# by entity_veto's overlap guard: a shared token from this set does not count as
# evidence that two titles describe the same subject.
#
# Derived from the 2026-09-04 Nepal/Ukraine misgrouping this veto was built to
# catch -- a Nepal flood article was merged into a Russian arms-depot strike
# story on nothing but "death toll rises to X". Those three tokens are the whole
# overlap, so the guard must not treat them as a subject match.
#
# NOTE: corpus document frequency does NOT work as a substitute here, measured
# 2026-09-27 over 8,000 story titles: 'toll' (0.09%) and 'rises' (0.13%) are
# RARER than 'netanyahu' (0.18%) or 'games' (0.49%). Stock phrases are rare
# precisely because they are specific boilerplate, so rarity measures the wrong
# thing. This has to stay a curated list of generic event language; keep it
# small, and only add a token after seeing it cause a wrong suppression.
# TODO.md -> "Recurring Checks" has a runnable method for surfacing candidates
# (and records the two statistical approaches that do NOT work, so they don't
# get retried).
VETO_GENERIC_TOKENS = frozenset({
    "death", "toll", "rises", "rise", "rose", "killed", "kills", "dead",
    "injured", "wounded", "hurt", "missing", "dies", "died", "arrested",
    "charged", "report", "reports", "says", "said", "warns", "urges",
    "who", "are", "but", "key", "new", "first", "latest", "amid", "after",
    "live", "updates", "what", "how", "why",
})


def entity_veto(article_title, matched_story):
    """True if article_title and matched_story name different, non-overlapping
    countries -- catches an LLM match approved purely on a shared boilerplate
    phrase ("death toll rises to X") with no actual topical connection.

    Only fires when *both* sides name a recognized country; most articles
    don't, so this can't veto the majority of matches, and an unrecognized
    or ambiguous country name (see COUNTRY_TOKENS) only ever costs a missed
    veto, never a wrong one.

    Overlap guard added 2026-09-27. Disjoint country sets are NOT evidence of a
    different story: one event is routinely described with different countries
    ("Fiery Netanyahu vows *Iran's* demise" vs "*Netanyahu* faces isolation",
    whose {israel} comes from its headline). Measured over all 31 firings in 17
    days of retained logs, 21 wrongly split a single event -- an entire UN
    speech, the BRICS summit and the Okinawa election were each split from
    themselves. So if the two titles share any meaningful token, the subject is
    the same and the country difference is ignored.

    Replayed against those 31 firings before shipping: of the 29 whose article
    could be reliably attributed, this suppresses 21 and leaves 8 -- including
    both firings confirmed correct by hand (a UK front-pages roundup vs a Diana
    book theft, and an Israeli hostage musician vs Ed Sheeran's Gaza remarks),
    which share no tokens at all.

    KNOWN RISK, watch for this: "any shared token" is deliberately loose, and
    some suppressions in the replay rested on weak tokens ('oil', 'parts',
    'who'/'are'/'but' -- the last three survive TITLE_STOPWORDS today). That is
    the same shared-boilerplate hole this veto was built to close, so if
    chimeras start reappearing on generic phrases, tighten this before widening
    it. Tightening by requiring 2+ shared tokens does NOT work -- it loses the
    two cleanest wins, Netanyahu and Okinawa, which share exactly one highly
    distinctive token each. Rank tokens by distinctiveness instead.
    """
    article_countries = extract_countries(article_title)
    if not article_countries:
        return False

    extra_titles = [matched_story.headline]
    extra_titles += [a.title for a in (matched_story.articles or [])[:2]]
    story_countries = extract_countries(matched_story.title, extra_titles=extra_titles)
    if not story_countries:
        return False

    if not article_countries.isdisjoint(story_countries):
        return False

    # Same subject named in both titles -> differing countries are incidental.
    # Compared against the story's own title only, matching the replay above;
    # folding in headline/article titles would suppress considerably more.
    # Stock event language is excluded: "death toll rises" is shared vocabulary
    # without shared subject, and suppressing on it would reopen the very
    # misgrouping this veto exists to catch (see VETO_GENERIC_TOKENS).
    if shared_title_tokens(article_title, matched_story.title) - VETO_GENERIC_TOKENS:
        return False

    return True


def titles_are_near_duplicates(article_title, story_title):
    article_tokens = normalize_title_tokens(article_title)
    story_tokens = normalize_title_tokens(story_title)
    if not article_tokens or not story_tokens:
        return False

    shared = article_tokens & story_tokens
    if len(shared) < 4:
        return False

    overlap = len(shared) / min(len(article_tokens), len(story_tokens))
    if overlap >= 0.8:
        return True

    # Ongoing event titles often differ by update angle ("evacuate" vs
    # "disembark", "injured" vs "hospitalized") while still sharing the
    # event-defining terms.
    if len(shared) >= 5 and overlap >= 0.5:
        return True

    return len(shared) >= 4 and overlap >= 0.55


@dataclass
class MatchDecision:
    story: object = None
    method: str = "none"
    confidence: float = 0.0
    candidate_story_ids: list[int] = field(default_factory=list)
    needs_review: bool = False


def _candidate_story_ids(stories, max_candidates=3):
    ids = []
    for story in stories[:max_candidates]:
        story_id = getattr(story, "id", None)
        if story_id is not None and story_id not in ids:
            ids.append(story_id)
    return ids



def _timestamp(value):
    return value.timestamp() if value is not None else 0.0


def story_priority(story, pool=None):
    """Sort key that settles ties between equally scored stories: the story
    with the most articles first, then the one with the most recent article,
    then the higher id, so the answer never depends on iteration order. Lower
    sorts first."""
    if pool is not None:
        count, latest = pool.article_stats(story)
    else:
        articles = story.articles
        count = len(articles)
        latest = max((a.date for a in articles if a.date), default=None)
    return (-count, -_timestamp(latest or getattr(story, "created_at", None)), -(story.id or 0))


def pick_by_priority(stories, pool=None):
    """The highest-priority story of `stories`, or None."""
    if not stories:
        return None
    if len(stories) == 1:
        return stories[0]
    return min(stories, key=lambda story: story_priority(story, pool))


def order_overlap_candidates(candidates, pool=None):
    """(shared words, story) pairs, most shared words first; stories with the
    same count are ordered by story_priority. The priority is looked up only
    where there is a tie."""
    by_shared = {}
    for shared, story in candidates:
        by_shared.setdefault(shared, []).append(story)
    ordered = []
    for shared in sorted(by_shared, reverse=True):
        stories = by_shared[shared]
        if len(stories) > 1:
            stories = sorted(stories, key=lambda story: story_priority(story, pool))
        ordered.extend((shared, story) for story in stories)
    return ordered


def find_matching_story_with_metadata(article_title, article_embedding, recent_stories, article_content=None, db=None, exclude_article_id=None, incumbent_story=None):
    """Find the best story match for an article.

    `exclude_article_id` keeps an article from being compared against itself.
    It matters only when re-matching an article that is *already* attached to
    one of `recent_stories` -- notably review_ambiguous_grouping_matches(),
    which appends the article's current story to the candidate pool. Without
    it the article's own embedding sits in that pool and scores a perfect 1.0,
    so the match always "confirms" wherever the article already is and the
    review can never correct a misgrouping. Leave it None on the ingestion
    path, where the article has no story yet and there is no self to exclude.

    `incumbent_story`, when set, is guaranteed a seat in the title-overlap-review
    candidate slate even if its raw shared-token count doesn't put it in the top
    3. Without this, a review pass that already appended the article's current
    story to `recent_stories` could still fail to ever show it to the model --
    the slate is ranked by raw token count and capped at 3, so the incumbent
    routinely lost that ranking to unrelated stories that happened to share a
    common word, and the model then picked blind from strangers. Leave it None
    on paths with no current placement to defend (ingestion, merging).
    """
    article_title = strip_video_prefix(article_title)
    if article_embedding is None:
        return MatchDecision()

    best_global_score = 0.0
    best_story = None
    best_title_match = None
    overlap_candidates = []

    from sqlalchemy.orm.exc import ObjectDeletedError

    # A RecentStories pool (news_fetcher/recent_pool.py) answers the title scan
    # from an inverted index and the embedding search from an in-process
    # matrix, with the same results as the loops below, which a plain list of
    # Story objects still goes through.
    pool = recent_stories if getattr(recent_stories, "is_pool", False) else None

    # Title scan (Python): pure string ops, fast regardless of pool size.
    # Finds near-duplicate titles and keyword overlap candidates.
    near_duplicates = []
    if pool is not None:
        near_duplicates, overlap_candidates = pool.title_matches(article_title, titles_are_near_duplicates)
    for story in (() if pool is not None else recent_stories):
        try:
            candidate_titles = [story.title]
            if story.headline:
                candidate_titles.append(story.headline)

            max_shared = 0
            is_near_duplicate = False
            for candidate_title in candidate_titles:
                shared = shared_title_tokens(article_title, candidate_title)
                max_shared = max(max_shared, len(shared))
                if titles_are_near_duplicates(article_title, candidate_title):
                    is_near_duplicate = True
                    break
            if is_near_duplicate:
                near_duplicates.append(story)
            elif max_shared >= 3:
                overlap_candidates.append((max_shared, story))
        except ObjectDeletedError:
            continue

    # Ties are settled by story_priority, not by the order the pool happens to
    # be in, so the plain list and the pool decide alike.
    best_title_match = pick_by_priority(near_duplicates, pool)
    overlap_candidates = order_overlap_candidates(overlap_candidates, pool)

    if best_title_match:
        logger.info(f"  [Grouper] Matched to '{best_title_match.title}' via title overlap")
        return MatchDecision(
            story=best_title_match,
            method="title_overlap",
            confidence=1.0,
            candidate_story_ids=_candidate_story_ids([best_title_match]),
        )

    if overlap_candidates and llm_client.is_configured(llm_client.TIER_FAST):
        unique_candidates = []
        seen_story_ids = set()
        for _, story in overlap_candidates:
            if story.id in seen_story_ids:
                continue
            seen_story_ids.add(story.id)
            unique_candidates.append(story)
            if len(unique_candidates) == 3:
                break

        if incumbent_story is not None and incumbent_story.id not in seen_story_ids:
            if len(unique_candidates) == 3:
                unique_candidates[-1] = incumbent_story
            else:
                unique_candidates.append(incumbent_story)

        story_snippets = []
        for story in unique_candidates:
            snippet = ""
            if story.articles:
                snippet = strip_to_snippet(story.articles[0].content)
            story_snippets.append(snippet)

        ollama_decision = ask_ollama_for_match(
            article_title,
            unique_candidates,
            article_content=article_content,
            story_snippets=story_snippets,
            incumbent_id=incumbent_story.id if incumbent_story is not None else None,
        )
        if ollama_decision:
            logger.info(f"  [Grouper] Matched to '{ollama_decision.title}' via title-overlap review")
            max_shared = max(shared_title_tokens(article_title, candidate.title) and len(shared_title_tokens(article_title, candidate.title)) or 0 for candidate in unique_candidates)
            return MatchDecision(
                story=ollama_decision,
                method="title_overlap_review",
                confidence=min(0.9, 0.6 + (0.05 * max_shared)),
                candidate_story_ids=_candidate_story_ids(unique_candidates),
                needs_review=True,
            )

    # Embedding search: pgvector query when db is available (large pools),
    # Python cosine scan as fallback for small candidate sets or if pgvector fails.
    embedding_match_done = False

    if pool is not None:
        matched_story, similarity = pool.best_embedding_match(article_embedding, exclude_article_id)
        if matched_story is not None and similarity > best_global_score:
            best_global_score = similarity
            best_story = matched_story
        embedding_match_done = True
    elif db is not None and recent_stories:
        story_map = {s.id: s for s in recent_stories if s.id is not None}
        valid_ids = list(story_map)
        if valid_ids:
            emb_str = '[' + ','.join(f'{float(x):.8f}' for x in article_embedding) + ']'
            ids_pg = '{' + ','.join(str(i) for i in valid_ids) + '}'
            try:
                rows = db.session.execute(
                    db.text("""
                        SELECT a.story_id,
                               1 - MIN(a.embedding <=> (:emb)::vector) AS best_sim
                        FROM articles a
                        WHERE a.story_id = ANY((:ids)::int[])
                          AND a.embedding IS NOT NULL
                          AND ((:self_id)::int IS NULL OR a.id <> (:self_id)::int)
                        GROUP BY a.story_id
                        ORDER BY best_sim DESC
                        LIMIT 5
                    """),
                    {"emb": emb_str, "ids": ids_pg, "self_id": exclude_article_id},
                ).fetchall()
                for story_id, sim in rows:
                    sim = float(sim)
                    if sim > best_global_score:
                        best_global_score = sim
                        best_story = story_map.get(story_id)
                embedding_match_done = True
            except Exception as e:
                logger.warning(f"  [Grouper] pgvector search failed, falling back to Python: {e}")

    if not embedding_match_done:
        for story in recent_stories:
            try:
                articles = story.articles
                if not articles:
                    continue
                best_story_score = 0.0
                for article in articles:
                    try:
                        if exclude_article_id is not None and article.id == exclude_article_id:
                            continue
                        if article.embedding is not None:
                            score = cosine_similarity(article_embedding, article.embedding)
                            if score > best_story_score:
                                best_story_score = score
                    except ObjectDeletedError:
                        continue
                if best_story_score > best_global_score:
                    best_global_score = best_story_score
                    best_story = story
            except ObjectDeletedError:
                continue

    if best_global_score >= SIMILARITY_THRESHOLD and best_story:
        logger.info(f"  [Grouper] Matched to '{best_story.title}' (similarity: {best_global_score:.3f})")
        return MatchDecision(
            story=best_story,
            method="embedding_strong",
            confidence=best_global_score,
            candidate_story_ids=_candidate_story_ids([best_story]),
        )

    if best_global_score >= LOWER_THRESHOLD and best_story and llm_client.is_configured(llm_client.TIER_FAST):
        logger.info(f"  [Grouper] Ambiguous match (score: {best_global_score:.3f}), asking Ollama...")
        logger.info(f"  [Grouper] article_content present: {bool(article_content)}, length: {len(article_content) if article_content else 0}")

        story_snippet = ""
        if best_story.articles:
            story_snippet = strip_to_snippet(best_story.articles[0].content)

        ollama_decision = ask_ollama_for_match(
            article_title, [best_story],
            article_content=article_content,
            story_snippets=[story_snippet]
        )
        if ollama_decision:
            logger.info(f"  [Grouper] Ollama confirmed match to '{best_story.title}'")
            return MatchDecision(
                story=ollama_decision,
                method="embedding_review",
                confidence=best_global_score,
                candidate_story_ids=_candidate_story_ids([best_story]),
                needs_review=True,
            )
        else:
            logger.info(f"  [Grouper] Ollama rejected match, creating new story")
            return MatchDecision(
                story=None,
                method="embedding_review_rejected",
                confidence=best_global_score,
                candidate_story_ids=_candidate_story_ids([best_story]),
                needs_review=True,
            )

    logger.info(f"  [Grouper] No match found (best score: {best_global_score:.3f}), creating new story")
    return MatchDecision(
        story=None,
        method="none",
        confidence=best_global_score,
        candidate_story_ids=_candidate_story_ids([best_story] if best_story else []),
    )


def find_matching_story(article_title, article_embedding, recent_stories, article_content=None, db=None, exclude_article_id=None):
    return find_matching_story_with_metadata(
        article_title,
        article_embedding,
        recent_stories,
        article_content=article_content,
        db=db,
        exclude_article_id=exclude_article_id,
    ).story


def find_or_create_story(article_title, db, Story, recent_stories, article_embedding=None, article_content=None):
    article_title = strip_video_prefix(article_title)
    match = find_matching_story_with_metadata(
        article_title,
        article_embedding,
        recent_stories,
        article_content=article_content,
        db=db,
    )
    matched_story = match.story

    if matched_story:
        return matched_story, match

    new_title = clean_story_title(article_title)
    story = Story(title=new_title, summary=None)
    db.session.add(story)
    db.session.flush()
    logger.info(f"  [Grouper] Created new story: '{new_title}'")
    return story, match


def clean_story_title(article_title):
    for sep in [" - ", " | ", " — "]:
        if sep in article_title:
            parts = article_title.rsplit(sep, 1)
            if len(parts[1].split()) <= 4:
                article_title = parts[0]
                break
    words = article_title.split()
    if len(words) > 30:
        return " ".join(words[:30]) + "..."
    return article_title


def get_candidate_stories(article_title, recent_stories, max_candidates=5):
    """Keyword pre-filter — kept for regroup_ungrouped_stories compatibility."""
    article_words = set(w.lower() for w in article_title.split() if len(w) > 3)
    scored = []
    for story in recent_stories:
        story_words = set(w.lower() for w in story.title.split() if len(w) > 3)
        overlap = len(article_words & story_words)
        if overlap > 0:
            scored.append((overlap, story))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [story for _, story in scored[:max_candidates]]


def build_match_prompt(article_title, story_list, article_content=None, incumbent_present=False):
    article_block = f'Article title: "{article_title}"'
    if article_content:
        snippet = strip_to_snippet(article_content)
        if snippet:
            article_block += f"\nArticle context: {snippet}"

    incumbent_rule = ""
    if incumbent_present:
        incumbent_rule = (
            "\n- One option is marked [CURRENT STORY]: that is where this article is "
            "already placed. Only move it away from that story if another story is a "
            "clearly better match on the actual event described in the context "
            "snippets -- do not move it based on title wording alone."
        )

    return f"""You are a news editor grouping articles into stories.

{article_block}

Existing stories:
{story_list}

Does this article cover the same specific event or ongoing situation as any of the stories listed above?

Rules:
- Match if they are clearly about the same specific event or continuing storyline, even when the new article is an update, explainer, reaction, evacuation step, casualty update, or human-interest angle on that same event
- Do not match just because they share a broad topic or the same company/person/country
- Do not match if the stories contradict each other (e.g. "price drop" vs "price increase")
- Do not match broad opinion or analysis to a news event unless it is explicitly anchored to that same concrete event or ongoing situation
- Use the context snippets to distinguish between similar-sounding but different events{incumbent_rule}
- If it matches, respond with only the number of the matching story (e.g. "2")
- If it does not match any story, respond with only "0"
- Respond with a single number and nothing else

Examples of correct NON-matches (should return 0):
- "Meta announces layoffs" vs "Epic Games lays off 900 workers" -> 0 (different companies, different events)
- "Measles outbreak in Michigan" vs "Measles outbreak in Washington state" -> 0 (same disease, different locations)
- "UFC fighter suspended for PED use" vs "MLB player suspended for PED use" -> 0 (different sports, different athletes)
- "iPhone security alert" vs "Chrome zero-day vulnerability" -> 0 (different platforms, different vulnerabilities)
- "NPR funding ruling" vs "Pentagon press policy ruling" -> 0 (different court cases)
- "Grocery chain closing 17 stores" vs "Restaurant chain closing locations" -> 0 (different companies)
- "Gold prices fall amid Iran war" vs "Trump says no ceasefire with Iran" -> 0 (different topics: finance vs diplomacy)
- "How the Iran war affects trade recovery" vs "Iranian official killed in strike" -> 0 (analysis piece vs news event)"""


@observe()
def ask_ollama_for_match(article_title, candidate_stories, article_content=None, story_snippets=None, incumbent_id=None):
    """Kept for regroup_ungrouped_stories compatibility.

    `incumbent_id`, when it matches one of `candidate_stories`, tags that option
    as [CURRENT STORY] in the prompt and turns on a burden-of-proof rule asking
    the model to defend it rather than pick based on title wording alone. Tested
    live against a real bad reassignment (Haiti gang-attack article pulled onto
    an unrelated bird-mortality story by coincidental "more than X ... dead"
    title overlap): without the label, TIER_QUALITY picked the wrong story 3/3
    runs; with it, 4/4 correct. Position in the list matters more than raw
    token-overlap rank, so the label -- not just ordering -- is what fixes it.
    """
    if not candidate_stories:
        return None

    incumbent_present = any(story.id == incumbent_id for story in candidate_stories) if incumbent_id is not None else False

    story_lines = []
    for i, story in enumerate(candidate_stories):
        tag = " [CURRENT STORY -- this article is presently placed here]" if story.id == incumbent_id else ""
        line = f"{i+1}. {story.title}{tag}"
        if story_snippets and i < len(story_snippets) and story_snippets[i]:
            line += f"\n   Context: {story_snippets[i]}"
        story_lines.append(line)
    story_list = "\n".join(story_lines)
    prompt = build_match_prompt(article_title, story_list, article_content=article_content, incumbent_present=incumbent_present)

    langfuse_context.update_current_observation(
        input=prompt,
        metadata={
            "provider": llm_client.provider_for_tier(llm_client.TIER_FAST),
            "model": llm_client.model_for_tier(llm_client.TIER_FAST),
        }
    )
    result = llm_client.generate_text(prompt, timeout=30, tier=llm_client.TIER_FAST)
    if result is None:
        return None
    langfuse_context.update_current_observation(output=result)

    for token in result.split():
        if token.isdigit():
            match_index = int(token)
            if 1 <= match_index <= len(candidate_stories):
                matched = candidate_stories[match_index - 1]
                if entity_veto(article_title, matched):
                    logger.info(
                        f"  [Grouper] Entity veto: rejected match to '{matched.title}' "
                        f"-- article mentions {sorted(extract_countries(article_title))}, "
                        f"story mentions {sorted(extract_countries(matched.title, extra_titles=[matched.headline] + [a.title for a in (matched.articles or [])[:2]]))}"
                    )
                    return None
                logger.info(f"  [Grouper] Matched to story: '{matched.title}'")
                return matched
            elif match_index == 0:
                return None

    return None
