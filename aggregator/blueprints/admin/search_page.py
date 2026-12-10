"""Search page: dense story and article tables with no images.

Two tabs share one query box and one time window:
- Stories: a story matches when any of its articles is in the window (the same
  rule as the story listings). Counts cover all of the story's articles.
- Articles: an article matches on its own publish date. It can also be limited
  to one journalist (`author=`, the exact byline), one outlet (`outlet=<id>`),
  or an outlet's unbylined articles (`outlet=<id>&nobyline=1`).

Two more tabs are directories rather than searches (Regis, 2026-12-10):
Outlets and Journalists, all time, alphabetical, with A-Z links and a filter
that narrows the list as you type. A journalist is a byline name, whoever they
were writing for; an outlet's articles with no byline are listed among the
journalists as "<Outlet> coverage". Each entry opens the Articles tab limited
to it. Articles fetched before bylines were recorded at all (bylines_since())
and still without one show a dash and are left out of the list: for them "no
byline" means "not known", not "unsigned".

Text queries go through Postgres full-text search, capped at SEARCH_CANDIDATE_LIMIT hits, and
the exact window is then applied in SQL. Without a query the tables are browsed
straight from SQL.
"""
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta

from flask import jsonify, render_template, request, url_for
from aggregator.permissions import ROLE_READER, role_required
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import aliased

from aggregator import db
from aggregator.article_signals import bias_bucket_for_score
from aggregator.display_time import local_day_end_utc, local_day_start_utc, short_datetime
from aggregator.models import AppSetting, Article, Outlet, Story, Topic, story_topics
from aggregator.search import SearchUnavailableError, search_article_ids, search_story_ids

from . import admin
from .articles import DEFAULT_TIME_RANGE, TIME_RANGES

logger = logging.getLogger(__name__)

SEARCH_TABS = ("stories", "articles", "outlets", "journalists")
DIRECTORY_TABS = ("outlets", "journalists")
DIRECTORY_CACHE_SECONDS = 120
LETTERS = [chr(code) for code in range(ord("A"), ord("Z") + 1)] + ["#"]
COVERAGE_SUFFIX = " coverage"
SEARCH_PER_PAGE = 25
# Rows a page, chosen with ?per= (Regis, 2026-12-10); the same on every tab.
PER_PAGE_OPTIONS = (25, 50, 100)


def per_page_choice(args):
    value = args.get("per", type=int)
    return value if value in PER_PAGE_OPTIONS else SEARCH_PER_PAGE
SEARCH_CANDIDATE_LIMIT = 1000
# Bias buckets: the same thresholds as story_bias_totals() in admin/_shared.py,
# so the Left / Center / Right columns agree with the grouped view. Keep them in step.
LEFT_MAX = 2.5
CENTER_MAX = 3.5

# (key, label, numeric, default direction) for each tab's sortable columns.
STORY_COLUMNS = [
    ("headline", "Headline", False, "asc"),
    ("topics", "Topics", False, None),
    ("articles", "Articles", True, "desc"),
    # Distinct outlets: one outlet can file many articles on a story (The Hill
    # filed 30 of the 125 on the 09-18 White House press-ban story), so this,
    # not Articles, is "most reported" (GitHub issue #6).
    ("sources", "Sources", True, "desc"),
    ("left", "Left", True, "desc"),
    ("center", "Center", True, "desc"),
    ("right", "Right", True, "desc"),
    ("created", "Created", False, "desc"),
    ("updated", "Latest article", False, "desc"),
]
ARTICLE_COLUMNS = [
    ("title", "Title", False, "asc"),
    ("byline", "Byline", False, "asc"),
    ("outlet", "Outlet", False, "asc"),
    ("date", "Published", False, "desc"),
    ("bias", "Bias", True, "desc"),
    ("story", "Story", False, "asc"),
    ("story_articles", "Story articles", True, "desc"),
]
STORY_SORTABLE = {"headline", "articles", "sources", "left", "center", "right", "created", "updated"}
ARTICLE_SORTABLE = {"title", "byline", "outlet", "date", "bias", "story", "story_articles"}


# With a text query the rows default to Postgres full-text search's own ranking, best match
# first. Sorting the <= 1000 candidates by date instead put strong matches
# pages behind weak recent ones.
RELEVANCE = "relevance"


def _relevance_order(id_column, ranked_ids):
    """ORDER BY position in Postgres full-text search's ranked id list, or None if there is
    no ranked list (no query, or the SQL fallback)."""
    if not ranked_ids:
        return None
    return case({row_id: index for index, row_id in enumerate(ranked_ids)}, value=id_column)


def _parse_day(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None


def _resolve_window(args):
    """The time window as {since, until, range, start, end}. `since` is inclusive
    and `until` exclusive; either may be None (no bound). A bad custom range
    falls back to the default."""
    key = args.get("range", DEFAULT_TIME_RANGE)
    if key == "custom":
        start = _parse_day(args.get("start"))
        end = _parse_day(args.get("end"))
        if start and end and start <= end:
            # Whole days in the display time zone, as naive UTC bounds.
            return {
                "range": "custom",
                "since": local_day_start_utc(start.date()),
                "until": local_day_end_utc(end.date()),
                "start": start.date().isoformat(),
                "end": end.date().isoformat(),
            }
        key = DEFAULT_TIME_RANGE
    if key not in TIME_RANGES:
        key = DEFAULT_TIME_RANGE
    span = TIME_RANGES[key]
    since = datetime.utcnow() - span if span is not None else None
    return {"range": key, "since": since, "until": None, "start": "", "end": ""}


def _in_window(column, since, until):
    clauses = []
    if since is not None:
        clauses.append(column >= since)
    if until is not None:
        clauses.append(column < until)
    return and_(*clauses) if clauses else None


# Article bias chips use the five-level scale (bias_bucket_for_score), with
# the 1-5 chip colours from theme.css; the story columns keep three buckets.
BIAS_CHIPS = {
    "left": ("L", "Left", "bias-1"),
    "lean_left": ("LL", "Lean left", "bias-2"),
    "center": ("C", "Center", "bias-3"),
    "lean_right": ("LR", "Lean right", "bias-4"),
    "right": ("R", "Right", "bias-5"),
    "unrated": ("—", "Unrated", "bias-unrated"),
}


def _bias_chip(score):
    """(label, tooltip, css class) for an article's bias score."""
    label, name, css_class = BIAS_CHIPS[bias_bucket_for_score(score)]
    tooltip = f"{name} ({score:.1f})" if score is not None else name
    return label, tooltip, css_class


def _effective_bias():
    # Article rating, falling back to the outlet's, as story_bias_totals() does.
    return func.coalesce(Article.bias_score, Outlet.bias_score)


def _story_rows(story_ids, window, sort_key, descending, page, text_query, per_page=SEARCH_PER_PAGE):
    eff = _effective_bias()
    article_count = func.count(Article.id)
    # An article with no outlet row counts by its raw source name.
    source_count = func.count(func.distinct(func.coalesce(Outlet.name, Article.source)))
    left = func.sum(case((eff <= LEFT_MAX, 1), else_=0))
    center = func.sum(case((and_(eff > LEFT_MAX, eff <= CENTER_MAX), 1), else_=0))
    right = func.sum(case((eff > CENTER_MAX, 1), else_=0))
    last_update = func.max(Article.date)

    sort_columns = {
        "headline": func.lower(func.coalesce(Story.headline, Story.title)),
        "articles": article_count,
        "sources": source_count,
        "left": left,
        "center": center,
        "right": right,
        "created": Story.created_at,
        "updated": last_update,
    }
    order = _relevance_order(Story.id, story_ids) if sort_key == RELEVANCE else None
    if order is None:
        order = sort_columns[sort_key if sort_key in sort_columns else "updated"]
        order = order.desc() if descending else order.asc()

    query = (
        db.session.query(
            Story,
            article_count.label("article_count"),
            source_count.label("source_count"),
            left.label("left"),
            center.label("center"),
            right.label("right"),
            last_update.label("last_update"),
        )
        .join(Article, Article.story_id == Story.id)
        .outerjoin(Outlet, Outlet.id == Article.outlet_id)
        .group_by(Story.id)
    )
    window_clause = _in_window(Article.date, *window_bounds(window))
    if window_clause is not None:
        # EXISTS, not a join filter: the counts and bias columns stay whole-story.
        query = query.filter(Story.articles.any(window_clause))
    if story_ids is not None:
        query = query.filter(Story.id.in_(story_ids)) if story_ids else query.filter(False)
    if text_query and story_ids is None:
        query = query.filter(_story_text_match(text_query))

    pagination = query.order_by(order.nullslast(), Story.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    items = pagination.items

    story_id_list = [row[0].id for row in items]
    topics_by_story = {}
    if story_id_list:
        topic_rows = (
            db.session.query(story_topics.c.story_id, Topic.name)
            .join(Topic, Topic.id == story_topics.c.topic_id)
            .filter(story_topics.c.story_id.in_(story_id_list))
            .order_by(Topic.name)
            .all()
        )
        for story_id, name in topic_rows:
            topics_by_story.setdefault(story_id, []).append(name)

    rows = []
    for story, count, n_sources, n_left, n_center, n_right, last in items:
        rows.append({
            "id": story.id,
            "headline": story.headline or story.title or f"Story {story.id}",
            "topics": topics_by_story.get(story.id, []),
            "articles": count,
            "sources": n_sources or 0,
            "left": n_left or 0,
            "center": n_center or 0,
            "right": n_right or 0,
            "created": story.created_at,
            "updated": last,
        })
    return rows, pagination


# Shared bylines are stored as "A and B", "A, B and C", "A & B" or
# "A, B and others" (news_fetcher/bylines.py). Each name counts for itself.
_BYLINE_SPLIT_RE = re.compile(r"\s*,\s*(?:and\s+)?|\s+and\s+|\s*&\s*")
_BYLINE_SEPARATORS = (", ", " and ", " & ")


def byline_names(author):
    """The journalists named in a stored byline. A part needs two words to be a
    name, so a credential after a comma ("Jane Doe, CFP") isn't one; a byline
    with no such part counts as one name as written."""
    text = (author or "").strip()
    if not text:
        return []
    parts = [part.strip(" ,") for part in _BYLINE_SPLIT_RE.split(text)]
    names = [part for part in parts if len(part.split()) >= 2 and part.casefold() != "and others"]
    return list(dict.fromkeys(names)) or [text]


# The Journalists list shows "Doe, Jane" (directory style); everywhere else a
# name stays as the byline has it (Regis, 2026-12-10).
_NAME_SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"}
_SURNAME_PARTICLES = {"van", "von", "de", "del", "della", "der", "den", "da", "di", "du",
                      "dos", "das", "la", "le", "al", "bin", "ibn", "st", "st."}


def _is_particle(word):
    """ "de", "van", or a joined form: "al-Hassan", "el-Sisi", "d'Arcy"."""
    lowered = word.casefold()
    head = re.split(r"[-'’]", lowered, maxsplit=1)[0]
    return lowered in _SURNAME_PARTICLES or (head != lowered and head in _SURNAME_PARTICLES | {"el", "d", "l"})


def directory_name(name):
    """ "Jane Doe" -> "Doe, Jane": the surname is the last word, with the
    particles before it ("de la Cruz, Rosa") and a suffix kept at the end
    ("King, Martin Luther, Jr."). A one-word name, or one with lowercase words
    that aren't particles ("A reporter in southern Yemen"), or an outlet after a
bar or "for" ("Eli Hoff | Post-Dispatch"), stays as written.
    A guess for names written family-name first or with two surnames; it only
    decides where a name is filed, and the filter still finds every part."""
    text = (name or "").strip()
    # A note in brackets stays at the end ("Wong, Anna (Economist)"); a
    # sponsored byline is an advertiser, not a journalist, and stays as written.
    note = re.search(r"\s*\(([^()]*)\)\s*$", text)
    if note:
        if "sponsor" in note.group(1).casefold():
            return name
        flipped = directory_name(text[:note.start()])
        return f"{flipped} ({note.group(1)})"
    # Stray punctuation ("Dee-Ann Durbin -") isn't a word of the name.
    words = [word for word in text.split() if any(ch.isalnum() for ch in word)]
    suffix = None
    if len(words) > 2 and words[-1].casefold() in _NAME_SUFFIXES:
        suffix = words.pop()
    if len(words) < 2:
        return " ".join(words) or name
    # Not a plain name: an outlet after a bar or "for", or ordinary words.
    if "|" in text or any(word in ("for", "For", "FOR") for word in words):
        return name
    if words[0][:1].islower() and not _is_particle(words[0]):
        return name
    for word in words[1:]:
        if word[:1].islower() and not _is_particle(word):
            return name
    start = len(words) - 1
    while start > 1 and words[start - 1].casefold() in _SURNAME_PARTICLES:
        start -= 1
    shown = " ".join(words[start:]) + ", " + " ".join(words[:start])
    return f"{shown}, {suffix}" if suffix else shown


def _escape_like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _author_match(name):
    """Articles whose byline names `name`, alone or as one of several."""
    n = _escape_like(name)
    patterns = []
    for sep in _BYLINE_SEPARATORS:
        patterns.append(n + sep + "%")                 # first of several
        patterns.append("%" + sep + n)                 # last
        for sep2 in _BYLINE_SEPARATORS:
            patterns.append("%" + sep + n + sep2 + "%")  # in the middle
    return or_(Article.author == name, *(Article.author.like(p, escape="\\") for p in patterns))


BYLINES_SINCE_KEY = "bylines_recorded_since_v1"


def bylines_since():
    """When this install started recording bylines: the fetch time of its first
    article with one, saved the first time it's found so a later byline
    backfill of older articles can't move it. None until any article has one."""
    row = AppSetting.query.filter_by(key=BYLINES_SINCE_KEY).first()
    if row and row.value:
        try:
            return datetime.fromisoformat(row.value)
        except ValueError:
            pass
    first = (db.session.query(func.min(Article.fetched_at))
             .filter(Article.author.isnot(None), Article.author != "").scalar())
    if first is None:
        return None
    try:
        if row is None:
            db.session.add(AppSetting(key=BYLINES_SINCE_KEY, value=first.isoformat()))
        else:
            row.value = first.isoformat()
        db.session.commit()
    except Exception:
        db.session.rollback()
        logger.warning("Could not save %s", BYLINES_SINCE_KEY)
    return first


def _no_byline():
    return or_(Article.author.is_(None), Article.author == "")


def _unsigned(since):
    """An article that really had no byline: none, and fetched since bylines
    were recorded."""
    if since is None:
        return False
    return and_(_no_byline(), Article.fetched_at >= since)


def _outlet_label():
    # An article with no outlet row goes by its raw source name.
    return func.coalesce(Outlet.name, Article.source)


def _byline_label(since):
    """The byline as shown: the journalist's name, "<Outlet> coverage", or NULL
    (a dash) for an older article whose byline isn't known."""
    if since is None:
        return func.nullif(Article.author, "")
    return case(
        (and_(Article.author.isnot(None), Article.author != ""), Article.author),
        (Article.fetched_at >= since, _outlet_label() + COVERAGE_SUFFIX),
        else_=None,
    )


def _article_rows(article_ids, window, sort_key, descending, page, text_query, per_page=SEARCH_PER_PAGE, filters=None):
    filters = filters or {}
    since = bylines_since()
    eff = _effective_bias()
    sibling = aliased(Article)
    story_article_count = (
        db.session.query(func.count(sibling.id))
        .filter(sibling.story_id == Article.story_id)
        .correlate(Article)
        .scalar_subquery()
    )
    sort_columns = {
        "title": func.lower(Article.title),
        "byline": func.lower(_byline_label(since)),
        "outlet": func.lower(Outlet.name),
        "date": Article.date,
        "bias": eff,
        "story": func.lower(Story.title),
        "story_articles": story_article_count,
    }
    order = _relevance_order(Article.id, article_ids) if sort_key == RELEVANCE else None
    if order is None:
        order = sort_columns[sort_key if sort_key in sort_columns else "date"]
        order = order.desc() if descending else order.asc()

    query = (
        db.session.query(
            Article,
            Outlet,
            Story,
            story_article_count.label("story_articles"),
            eff.label("bias"),
        )
        .outerjoin(Outlet, Outlet.id == Article.outlet_id)
        .outerjoin(Story, Story.id == Article.story_id)
    )
    window_clause = _in_window(Article.date, *window_bounds(window))
    if window_clause is not None:
        query = query.filter(window_clause)
    if article_ids is not None:
        query = query.filter(Article.id.in_(article_ids)) if article_ids else query.filter(False)
    if filters.get("author"):
        query = query.filter(_author_match(filters["author"]))
    if filters.get("outlet_id"):
        query = query.filter(Article.outlet_id == filters["outlet_id"])
    if filters.get("nobyline"):
        query = query.filter(_unsigned(since))
    if text_query and article_ids is None:
        like = f"%{text_query}%"
        query = query.filter(or_(Article.title.ilike(like), Article.source.ilike(like), Outlet.name.ilike(like)))

    pagination = query.order_by(order.nullslast(), Article.id.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    rows = []
    for article, outlet, story, story_articles, bias in pagination.items:
        outlet_name = outlet.name if outlet else (article.source or "")
        unsigned = not article.author and since is not None and article.fetched_at is not None and article.fetched_at >= since
        rows.append({
            "id": article.id,
            "title": article.title or f"Article {article.id}",
            "author": article.author or None,
            "authors": [(name, url_for("admin.search_page", tab="articles", author=name, range="all"))
                        for name in byline_names(article.author)],
            "more_authors": (article.author or "").endswith(" and others"),
            "byline_url": _byline_url(article.author, outlet.id if (outlet and unsigned) else None),
            "coverage_label": (outlet_name + COVERAGE_SUFFIX) if (outlet_name and unsigned) else "",
            "outlet_name": outlet_name,
            "outlet_url": url_for("admin.search_page", tab="articles", outlet=outlet.id, range="all") if outlet else None,
            "date": article.date,
            "bias": bias,
            "bias_chip": _bias_chip(bias),
            "story_id": story.id if story else None,
            "story_title": (story.headline or story.title) if story else "",
            "story_articles": story_articles or 0,
        })
    return rows, pagination


def window_bounds(window):
    return window["since"], window["until"]


def _story_text_match(text):
    like = f"%{text}%"
    return or_(
        Story.title.ilike(like),
        Story.headline.ilike(like),
        Story.summary.ilike(like),
        Story.articles.any(Article.title.ilike(like)),
    )


def _byline_url(author, outlet_id):
    """Where a byline cell links: the journalist's articles, or for an article
    with no byline, its outlet's unbylined articles."""
    if author:
        return url_for("admin.search_page", tab="articles", author=author, range="all")
    if outlet_id:
        return url_for("admin.search_page", tab="articles", outlet=outlet_id, nobyline=1, range="all")
    return None


# Directories (Outlets, Journalists) ----------------------------------------

_directory_cache = {}


def letter_of(name):
    """The A-Z link a name is filed under ("#" for digits and symbols); accents
    are folded, so "Émile" files under E."""
    first = unicodedata.normalize("NFKD", (name or "").strip()[:1]).encode("ascii", "ignore").decode().upper()
    return first if "A" <= first <= "Z" else "#"


def _sort_name(name):
    return unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().casefold()


def _outlet_entries():
    rows = (
        db.session.query(Outlet.id, Outlet.name, Outlet.bias_score,
                         func.count(Article.id), func.max(Article.date))
        .join(Article, Article.outlet_id == Outlet.id)
        .group_by(Outlet.id, Outlet.name, Outlet.bias_score)
        .all()
    )
    return [{
        "name": name,
        "kind": "outlet",
        "articles": count,
        "latest": latest,
        "bias": bias,
        "bias_chip": _bias_chip(bias),
        "link": {"outlet": outlet_id},
    } for outlet_id, name, bias, count, latest in rows if name]


def _journalist_entries():
    """Every byline name, plus "<Outlet> coverage" for each outlet's articles
    that have no byline."""
    groups = (
        db.session.query(Article.author, _outlet_label(), func.count(Article.id), func.max(Article.date))
        .outerjoin(Outlet, Outlet.id == Article.outlet_id)
        .filter(Article.author.isnot(None), Article.author != "")
        .group_by(Article.author, _outlet_label())
        .all()
    )
    people = {}
    for author, outlet_name, count, latest in groups:
        for name in byline_names(author):
            person = people.setdefault(name, {"articles": 0, "latest": None, "outlets": {}})
            person["articles"] += count
            if latest and (person["latest"] is None or latest > person["latest"]):
                person["latest"] = latest
            if outlet_name:
                person["outlets"][outlet_name] = person["outlets"].get(outlet_name, 0) + count
    entries = [{
        "name": name,
        "display": directory_name(name),
        "kind": "person",
        "articles": person["articles"],
        "latest": person["latest"],
        # Most of their articles first.
        "outlets": [o for o, _ in sorted(person["outlets"].items(), key=lambda p: (-p[1], p[0]))],
        "link": {"author": name},
    } for name, person in people.items()]

    since = bylines_since()
    unbylined = [] if since is None else (
        db.session.query(Outlet.id, Outlet.name, func.count(Article.id), func.max(Article.date))
        .join(Article, Article.outlet_id == Outlet.id)
        .filter(_unsigned(since))
        .group_by(Outlet.id, Outlet.name)
        .all()
    )
    entries.extend({
        "name": name + COVERAGE_SUFFIX,
        "kind": "coverage",
        "articles": count,
        "latest": latest,
        "outlets": [name],
        "link": {"outlet": outlet_id, "nobyline": 1},
    } for outlet_id, name, count, latest in unbylined if name)
    return entries


def directory_entries(kind):
    """All entries of a directory, alphabetical. Cached for a couple of minutes:
    the journalist list groups every article."""
    cached = _directory_cache.get(kind)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    entries = _outlet_entries() if kind == "outlets" else _journalist_entries()
    for entry in entries:
        entry.setdefault("display", entry["name"])
        entry["letter"] = letter_of(entry["display"])
    entries.sort(key=lambda e: (_sort_name(e["display"]), e["display"]))
    _directory_cache[kind] = (time.monotonic() + DIRECTORY_CACHE_SECONDS, entries)
    return entries


def filter_directory(entries, letter=None, text=None):
    """Entries under `letter`, or matching `text` anywhere in the name: names
    that start with it first, then names with a word that starts with it, then
    the rest, each alphabetical."""
    if text:
        needle = _sort_name(text.strip())
        matches = []
        for entry in entries:
            # Both orders: "doe", "jane doe" and "doe, jane" all find Jane Doe.
            name = _sort_name(entry["name"])
            shown = _sort_name(entry.get("display", entry["name"]))
            if needle not in name and needle not in shown:
                continue
            if shown.startswith(needle) or name.startswith(needle):
                rank = 0
            elif any(word.startswith(needle) for word in (name + " " + shown).split()):
                rank = 1
            else:
                rank = 2
            matches.append((rank, entry))
        return [entry for rank, entry in sorted(matches, key=lambda m: m[0])]
    if letter in LETTERS:
        return [entry for entry in entries if entry["letter"] == letter]
    return entries


def _sort_links(tab, base_args, sort_key, descending):
    columns = STORY_COLUMNS if tab == "stories" else ARTICLE_COLUMNS
    links = []
    for key, label, numeric, default_dir in columns:
        active = key == sort_key
        if active:
            next_dir = "asc" if descending else "desc"
        else:
            next_dir = default_dir or "desc"
        href = url_for("admin.search_page", tab=tab, **base_args, sort=key, dir=next_dir) if default_dir else None
        links.append({
            "key": key,
            "label": label,
            "numeric": numeric,
            "href": href,
            "active": active,
            "arrow": ("▼" if descending else "▲") if active else "",
        })
    return links


@admin.route("/search")
@role_required(ROLE_READER)
def search_page():
    args = request.args
    tab = args.get("tab", "stories")
    if tab not in SEARCH_TABS:
        tab = "stories"
    text_query = args.get("q", "").strip() or None
    page = max(1, args.get("page", 1, type=int) or 1)
    per_page = per_page_choice(args)
    if tab in DIRECTORY_TABS:
        return _directory_page(tab, text_query, page, per_page)
    window = _resolve_window(args)
    filters = _article_filters(args) if tab == "articles" else {}

    sortable = STORY_SORTABLE if tab == "stories" else ARTICLE_SORTABLE
    column_default = "updated" if tab == "stories" else "date"
    default_sort = RELEVANCE if text_query else column_default
    sort_key = args.get("sort", default_sort)
    if sort_key not in sortable and not (sort_key == RELEVANCE and text_query):
        sort_key = default_sort
    descending = args.get("dir", "desc") != "asc"

    base_args = {"range": window["range"]}
    if window["range"] == "custom":
        base_args.update(start=window["start"], end=window["end"])
    if text_query:
        base_args["q"] = text_query
    if per_page != SEARCH_PER_PAGE:
        base_args["per"] = per_page
    filter_args = _filter_args(filters)

    degraded = False
    candidate_ids = None
    if text_query:
        try:
            if tab == "stories":
                candidate_ids = search_story_ids(
                    text_query, limit=SEARCH_CANDIDATE_LIMIT, since=window["since"], until=window["until"]
                )
            else:
                candidate_ids = search_article_ids(
                    text_query, limit=SEARCH_CANDIDATE_LIMIT, since=window["since"], until=window["until"]
                )
        except SearchUnavailableError as exc:
            logger.warning("Postgres full-text search unavailable for search page, using SQL match: %s", exc)
            degraded = True
            candidate_ids = None

    if sort_key == RELEVANCE and candidate_ids is None:
        # SQL fallback has no ranking to follow.
        sort_key = column_default

    def load_rows(page_number):
        if tab == "stories":
            return _story_rows(candidate_ids, window, sort_key, descending, page_number, text_query, per_page=per_page)
        return _article_rows(candidate_ids, window, sort_key, descending, page_number, text_query,
                             per_page=per_page, filters=filters)

    rows, pagination = load_rows(page)
    if pagination.pages and page > pagination.pages:
        # Past the end (e.g. typed into the page box): show the last page.
        page = pagination.pages
        rows, pagination = load_rows(page)

    per_arg = {"per": per_page} if per_page != SEARCH_PER_PAGE else {}
    tab_urls = {
        # The directories don't take the search's text or window.
        key: url_for("admin.search_page", tab=key, **(per_arg if key in DIRECTORY_TABS else base_args))
        for key in SEARCH_TABS
    }

    return render_template(
        "search.html",
        tab=tab,
        tab_urls=tab_urls,
        q=text_query or "",
        window=window,
        sort_key=sort_key,
        descending=descending,
        columns=_sort_links(tab, {**base_args, **filter_args}, sort_key, descending),
        filter_chip=_filter_chip(filters, base_args),
        filter_args=filter_args,
        rows=rows,
        per_page=per_page,
        page=pagination.page,
        total_pages=pagination.pages,
        total=pagination.total,
        degraded=degraded,
        sorted_by_relevance=sort_key == RELEVANCE,
        relevance_url=url_for("admin.search_page", tab=tab, sort=RELEVANCE, **base_args, **filter_args)
        if text_query and candidate_ids is not None else None,
        topics=Topic.query.filter_by(is_active=True).order_by(Topic.sort_order).all(),
        time_ranges=[("24h", "24 hours"), ("7d", "7 days"), ("30d", "30 days"), ("all", "All time"), ("custom", "Custom")],
        active_nav="search",
    )


def _article_filters(args):
    """The Articles tab's exact filters: one byline, one outlet, or an outlet's
    unbylined articles."""
    filters = {}
    author = (args.get("author") or "").strip()
    if author:
        filters["author"] = author
    outlet_id = args.get("outlet", type=int)
    if outlet_id:
        outlet = db.session.get(Outlet, outlet_id)
        if outlet:
            filters["outlet_id"] = outlet.id
            filters["outlet_name"] = outlet.name
            if args.get("nobyline") == "1" and not author:
                filters["nobyline"] = True
    return filters


def _filter_args(filters):
    out = {}
    if filters.get("author"):
        out["author"] = filters["author"]
    if filters.get("outlet_id"):
        out["outlet"] = filters["outlet_id"]
    if filters.get("nobyline"):
        out["nobyline"] = 1
    return out


def _filter_chip(filters, base_args):
    """(label, remove link, directory link) for the active filter, or None."""
    if not filters:
        return None
    if filters.get("nobyline"):
        label = f"{filters['outlet_name']}{COVERAGE_SUFFIX} (no byline)"
        directory = "journalists"
    elif filters.get("author") and filters.get("outlet_id"):
        label = f"{filters['author']} at {filters['outlet_name']}"
        directory = "journalists"
    elif filters.get("author"):
        label = f"Journalist: {filters['author']}"
        directory = "journalists"
    else:
        label = f"Outlet: {filters['outlet_name']}"
        directory = "outlets"
    return {
        "label": label,
        "remove_url": url_for("admin.search_page", tab="articles", **base_args),
        "directory_url": url_for("admin.search_page", tab=directory),
        "directory_label": "Journalists" if directory == "journalists" else "Outlets",
    }


# (key, label, numeric, default direction) for the directory columns.
DIRECTORY_COLUMNS = {
    "outlets": [("name", "Outlet", False, "asc"), ("leaning", "Leaning", True, "asc"),
                ("articles", "Articles", True, "desc"), ("latest", "Latest article", False, "desc")],
    "journalists": [("name", "Journalist", False, "asc"), ("outlets", "Outlets", True, "desc"),
                    ("articles", "Articles", True, "desc"), ("latest", "Latest article", False, "desc")],
}


def sort_directory(entries, key, descending):
    """Entries sorted by a column, name breaking ties; entries with no value
    (an unrated outlet's leaning) go last either way."""
    by_name = sorted(entries, key=lambda e: (_sort_name(e.get("display", e["name"])), e["name"]))
    if key == "name":
        return list(reversed(by_name)) if descending else by_name
    value = {
        "leaning": lambda e: e.get("bias"),
        "outlets": lambda e: len(e.get("outlets") or []),
        "articles": lambda e: e["articles"],
        "latest": lambda e: e["latest"],
    }[key]
    present = [e for e in by_name if value(e) is not None]
    missing = [e for e in by_name if value(e) is None]
    return sorted(present, key=value, reverse=descending) + missing


def _directory_page(tab, text_query, page, per_page=SEARCH_PER_PAGE):
    """The Outlets or Journalists tab: an alphabetical list, a letter at a time
    or narrowed by `q`. With the X-Directory-Fragment header it returns just
    the list, for the filter box's live update."""
    letter = (request.args.get("letter") or "").upper() or None
    if letter not in LETTERS:
        letter = None
    entries = directory_entries(tab)
    shown = filter_directory(entries, None if text_query else letter, text_query)
    columns = DIRECTORY_COLUMNS[tab]
    defaults = {key: direction for key, _, _, direction in columns}
    sort_key = request.args.get("sort")
    if sort_key not in defaults:
        sort_key = None              # A to Z, or best match while filtering
    descending = request.args.get("dir", defaults.get(sort_key, "asc")) == "desc"
    if sort_key:
        shown = sort_directory(shown, sort_key, descending)
    keep = {k: v for k, v in (("q", text_query), ("letter", None if text_query else letter)) if v}
    if per_page != SEARCH_PER_PAGE:
        keep["per"] = per_page
    header = []
    for key, label, numeric, default_dir in columns:
        active = key == sort_key or (sort_key is None and key == "name" and not text_query)
        is_desc = descending if key == sort_key else False
        next_dir = ("asc" if is_desc else "desc") if active else default_dir
        header.append({
            "key": key, "label": label, "numeric": numeric,
            "href": url_for("admin.search_page", tab=tab, sort=key, dir=next_dir, **keep),
            "arrow": ("▼" if is_desc else "▲") if active else "",
        })
    total_pages = max(1, -(-len(shown) // per_page))
    page = min(page, total_pages)
    start = (page - 1) * per_page
    letter_counts = {}
    for entry in entries:
        letter_counts[entry["letter"]] = letter_counts.get(entry["letter"], 0) + 1
    context = dict(
        tab=tab,
        q=text_query or "",
        letter=None if text_query else letter,
        letters=[(key, letter_counts.get(key, 0)) for key in LETTERS],
        entries=shown[start:start + per_page],
        per_page=per_page,
        columns=header,
        sort_key=sort_key,
        sort_dir="desc" if descending else "asc",
        total=len(shown),
        all_total=len(entries),
        page=page,
        total_pages=total_pages,
    )
    if request.headers.get("X-Directory-Fragment") == "1":
        return render_template("_search_directory.html", **context)
    return render_template(
        "search.html",
        tab_urls={key: url_for("admin.search_page", tab=key, **({"per": per_page} if per_page != SEARCH_PER_PAGE else {}))
                  for key in SEARCH_TABS},
        topics=Topic.query.filter_by(is_active=True).order_by(Topic.sort_order).all(),
        active_nav="search",
        **context,
    )


# Live search under the header's search box (static/js/search_suggest.js):
# the Search page's matching and rows, cut to a few of each.
SUGGEST_MIN_CHARS = 2
SUGGEST_STORIES = 5
SUGGEST_ARTICLES = 4


@admin.route("/search/suggest")
@role_required(ROLE_READER)
def search_suggest():
    """The best few stories and articles for `q` in the feed's time window, as
    JSON. Same matching as the Search page (the configured search backend, or
    the SQL match if that fails), relevance first."""
    text_query = request.args.get("q", "").strip()
    if len(text_query) < SUGGEST_MIN_CHARS:
        return jsonify({"q": text_query, "stories": [], "articles": [], "story_total": 0})
    window = _resolve_window(request.args)

    story_ids = article_ids = None
    try:
        story_ids = search_story_ids(text_query, limit=SEARCH_CANDIDATE_LIMIT, since=window["since"], until=window["until"])
        article_ids = search_article_ids(text_query, limit=SEARCH_CANDIDATE_LIMIT, since=window["since"], until=window["until"])
    except SearchUnavailableError as exc:
        logger.warning("Full-text search failed for search suggestions, using SQL match: %s", exc)
        story_ids = article_ids = None

    story_sort = RELEVANCE if story_ids is not None else "updated"
    article_sort = RELEVANCE if article_ids is not None else "date"
    story_rows, story_page = _story_rows(story_ids, window, story_sort, True, 1, text_query, per_page=SUGGEST_STORIES)
    article_rows, _ = _article_rows(article_ids, window, article_sort, True, 1, text_query, per_page=SUGGEST_ARTICLES)

    stories = [{
        "title": row["headline"],
        "url": url_for("public.view_story", story_id=row["id"]),
        "articles": row["articles"],
        "sources": row["sources"],
        "left": row["left"],
        "center": row["center"],
        "right": row["right"],
        "date": short_datetime(row["updated"]),
    } for row in story_rows]
    articles = [{
        "title": row["title"],
        "url": url_for("public.view_article", article_id=row["id"]),
        "outlet": row["outlet_name"],
        "lean": BIAS_CHIPS[bias_bucket_for_score(row["bias"])][1],
        "lean_class": row["bias_chip"][2],
        "date": short_datetime(row["date"]),
    } for row in article_rows]

    args = {"q": text_query, "range": window["range"]}
    if window["range"] == "custom":
        args.update(start=window["start"], end=window["end"])
    all_url = url_for("admin.search_page", **args)
    return jsonify({
        "q": text_query,
        "stories": stories,
        "articles": articles,
        "story_total": story_page.total,
        # True when the match list hit SEARCH_CANDIDATE_LIMIT, so story_total
        # is a floor ("1,000+") rather than the exact number.
        "story_total_capped": story_ids is not None and len(story_ids) >= SEARCH_CANDIDATE_LIMIT,
        "all_url": all_url,
    })
