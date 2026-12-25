import logging
from datetime import datetime, timedelta
from flask import flash, render_template, request, redirect, url_for, jsonify
from flask_login import current_user
from aggregator.permissions import ROLE_ADMIN, ROLE_SCRAPER, public_or_login, role_required
from sqlalchemy import case, func, or_
from aggregator import db, feed_prefs
from aggregator.feed_export import render_feed_or_template, feed_or_public_or_login
from aggregator.models import Article, Outlet, Story, Topic
from aggregator.search import SearchUnavailableError, search_story_ids
from aggregator.story_view import apply_aggregator_filter
from news_fetcher.llm_client import TIER_QUALITY

from . import admin, MANUAL_FETCH_STATUS_KEY, SCRAPE_STATUS_FILTERS
from ._shared import _load_json_setting, _save_json_setting, fetch_presets, story_bias_totals, redirect_to_articles, apply_scrape_result
from ._tasks import _start_bulk_task, launch_ai_task

logger = logging.getLogger(__name__)

# Time-range filter for the story listings. Matched on article publish date:
# a story is included if any of its articles falls inside the window, and it
# then shows all of its articles, older ones included.
TIME_RANGES = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "all": None,
}
DEFAULT_TIME_RANGE = "7d"


@admin.route("/fetch-page")
@role_required(ROLE_SCRAPER)
def fetch_page():
    return render_template(
        "fetch.html",
        fetch_presets=fetch_presets(),
        topics=Topic.query.filter_by(is_active=True).order_by(Topic.sort_order).all(),
        active_nav="fetch",
    )


# All Stories and Grouped Stories are open to signed-out visitors when
# PUBLIC_READ_ACCESS is on (Regis, 2026-10-04), like Headlines. They get no
# scrape-status filter and no scrape details (see articles.html).
@admin.route("/articles.rss")
@admin.route("/articles/feed.xml")
@admin.route("/articles.json")
@admin.route("/articles")
@feed_or_public_or_login
def list_articles(per_page=25, force_multi=False):
    # A parameter the request leaves out falls back to the reader's saved
    # feed defaults (aggregator/feed_prefs.py), then to the built-in ones.
    prefs = feed_prefs.load(current_user)
    active_label = request.args.get("topic", None)
    active_scrape_status = request.args.get("scrape_status", prefs["scrape_status"]).strip().lower() or None
    active_search_query = request.args.get("q", "").strip() or None
    page = max(1, request.args.get("page", 1, type=int) or 1)
    # "All Stories" includes single-article stories unless the reader's
    # default hides them; show_single=false hides them, true shows them.
    show_single = request.args.get("show_single", "false" if prefs["hide_single"] else "true") != "false"
    story_id = request.args.get("story_id", type=int)
    active_range = request.args.get("range", prefs["range"])
    if active_range not in TIME_RANGES:
        active_range = DEFAULT_TIME_RANGE

    # "all" (or anything unknown) means no scrape filter.
    if active_scrape_status not in SCRAPE_STATUS_FILTERS or not current_user.is_authenticated:
        active_scrape_status = None
    # Links that keep the current filters pass this, not active_scrape_status:
    # dropping the parameter would bring back a saved non-"all" default.
    scrape_param = active_scrape_status or ("all" if prefs["scrape_status"] != "all" else None)

    if story_id:
        return redirect(url_for("public.view_story", story_id=story_id))

    query = Story.query.join(Article).group_by(Story.id)
    ranked_story_ids = None

    # Existence check only: the story is kept if any article is in the window,
    # but its displayed articles are never filtered, so older ones still show.
    window = TIME_RANGES[active_range]
    cutoff = datetime.utcnow() - window if window is not None else None
    if cutoff is not None:
        query = query.filter(Story.articles.any(Article.date >= cutoff))

    # Grouped Stories always hides single-article stories; show_single stays
    # the reader's All Stories choice, so links back to All Stories keep it.
    if force_multi or not show_single:
        query = query.having(func.count(Article.id) > 1)

    if active_label:
        topic = Topic.query.filter_by(name=active_label).first()
        if topic:
            query = query.filter(Story.topics.contains(topic))
        else:
            query = query.filter(False)

    if active_scrape_status:
        query = query.filter(Story.articles.any(Article.scrape_status == active_scrape_status))

    if active_search_query:
        try:
            ranked_story_ids = search_story_ids(active_search_query, since=cutoff)
        except SearchUnavailableError as exc:
            logger.warning("Full-text search failed, falling back to SQL substring search: %s", exc)

        if ranked_story_ids is not None:
            if ranked_story_ids:
                query = query.filter(Story.id.in_(ranked_story_ids))
            else:
                query = query.filter(False)
        else:
            # Keep admin search fast by limiting it to shorter text fields.
            # The previous full-text search scanned large summary/content columns
            # and could time out on short terms like "ICE".
            search_terms = [term for term in active_search_query.split() if term]
            if not search_terms:
                search_terms = [active_search_query]
            for term in search_terms:
                like_term = f"%{term}%"
                query = query.filter(
                    or_(
                        Story.title.ilike(like_term),
                        Story.headline.ilike(like_term),
                        Story.topics.any(Topic.name.ilike(like_term)),
                        Story.articles.any(Article.title.ilike(like_term)),
                        Story.articles.any(Article.source.ilike(like_term)),
                        Story.articles.any(Article.outlet.has(Outlet.name.ilike(like_term))),
                    )
                )

    if ranked_story_ids:
        order_by = [
            case({story_id: index for index, story_id in enumerate(ranked_story_ids)}, value=Story.id),
            func.max(Article.date).desc(),
        ]
    else:
        order_by = [func.max(Article.date).desc()]

    pagination = query.order_by(*order_by).paginate(
        page=page, per_page=per_page, error_out=False
    )
    if pagination.pages and page > pagination.pages:
        # Past the end (e.g. typed into the page box): show the last page.
        page = pagination.pages
        pagination = query.order_by(*order_by).paginate(page=page, per_page=per_page, error_out=False)

    stories = pagination.items if pagination else []
    total_pages = pagination.pages if pagination else 0

    for story in stories:
        apply_aggregator_filter(story)
        story_bias_totals(story)
        # Distinct outlets, counting an article with no outlet row by its raw
        # source name, as the Search page's Sources column does.
        story.source_count = len({a.outlet.name if a.outlet else a.source for a in story.articles})

    if force_multi:
        active_nav = "grouped"
    elif active_label:
        active_nav = None
    else:
        active_nav = "all"

    feed_title = f"MuckScraper — {active_label}" if active_label else "MuckScraper — All Stories"
    feed_desc = f"{active_label} coverage and balanced news analysis from MuckScraper" if active_label else "All stories and balanced news analysis from MuckScraper"

    return render_feed_or_template(
        "articles.html",
        stories=stories,
        feed_title=feed_title,
        feed_description=feed_desc,
        topics=Topic.query.filter_by(is_active=True).order_by(Topic.sort_order).all(),
        active_label=active_label,
        active_scrape_status=active_scrape_status,
        scrape_param=scrape_param,
        feed_defaults=prefs,
        active_search_query=active_search_query,
        scrape_status_filters=SCRAPE_STATUS_FILTERS,
        page=page,
        total_pages=total_pages,
        total_stories=pagination.total if pagination else 0,
        show_single=show_single,
        is_multi_view=force_multi,
        # Filter, search and page links stay on the page they came from.
        list_endpoint="admin.multi_article_stories" if force_multi else "admin.list_articles",
        active_nav=active_nav,
        active_range=active_range,
        time_ranges=[("24h", "24 hours"), ("7d", "7 days"), ("30d", "30 days"), ("all", "All time")],
    )


@admin.route("/multi-stories.rss")
@admin.route("/multi-stories/feed.xml")
@admin.route("/multi-stories.json")
@admin.route("/multi-stories")
@feed_or_public_or_login
def multi_article_stories():
    return list_articles(per_page=50, force_multi=True)


@admin.route("/fetch", methods=["POST"])
@role_required(ROLE_SCRAPER)
def fetch_articles():
    mode = request.form.get("mode", "top").strip()
    query = request.form.get("query", "").strip() or None
    country = request.form.get("country", "").strip() or None
    category = request.form.get("category", "").strip() or None
    label = request.form.get("label", "").strip() or None
    scrape_status = request.form.get("scrape_status", "").strip() or None
    gnews_query = request.form.get("gnews_query", "").strip() or None
    gnews_category = request.form.get("gnews_category", "").strip() or None

    started_at = datetime.utcnow().isoformat()
    _save_json_setting(MANUAL_FETCH_STATUS_KEY, {
        "status": "running",
        "started_at": started_at,
        "label": label or "Custom",
    })
    try:
        from news_fetcher.fetch_and_store_articles import fetch_and_store_articles
        fetch_and_store_articles(
            topic_name=label or "Custom",
            mode=mode,
            query=query,
            country=country,
            category=category,
            gnews_query=gnews_query,
            gnews_category=gnews_category,
        )
    except Exception as e:
        logger.error(f"Fetch error: {e}")
    finally:
        _save_json_setting(MANUAL_FETCH_STATUS_KEY, {
            "status": "idle",
            "started_at": started_at,
            "label": label or "Custom",
            "finished_at": datetime.utcnow().isoformat(),
        })

    return redirect_to_articles(label, scrape_status)


@admin.route("/enrich-story-balance/<int:story_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def enrich_story_balance(story_id):
    story = Story.query.get_or_404(story_id)
    label = request.form.get("label", "")
    scrape_status = request.form.get("scrape_status", "").strip() or None
    try:
        from news_fetcher.rss_fetcher import enrich_story_with_opposite_feeds
        from news_fetcher.fetch_and_store_articles import retry_unrated_outlets

        metrics = enrich_story_with_opposite_feeds(story, max_articles_per_story=3)
        if metrics.get("stored", 0) > 0:
            retry_unrated_outlets()
        logger.info(
            "[Admin] Story balance enrichment story_id=%s direction=%s stored=%s matched=%s status=%s",
            story_id,
            metrics.get("direction"),
            metrics.get("stored", 0),
            metrics.get("matched_articles", 0),
            metrics.get("status"),
        )
    except Exception as e:
        logger.exception(f"Story balance enrichment error for story {story_id}: {e}")
    return redirect_to_articles(label, scrape_status)


@admin.route("/summarize/<int:story_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def summarize_story_route(story_id):
    story = Story.query.get_or_404(story_id)
    label = request.form.get("label", "")
    scrape_status = request.form.get("scrape_status", "").strip() or None
    try:
        from news_fetcher.summarizer import summarize_story, check_ollama_status
        if check_ollama_status(TIER_QUALITY):
            summary = summarize_story(story)
            if summary:
                story.summary = summary
                db.session.commit()
    except Exception as e:
        logger.error(f"Summarization error: {e}")
    return redirect_to_articles(label, scrape_status)


@admin.route("/summarize-article/<int:article_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def summarize_article_route(article_id):
    article = Article.query.get_or_404(article_id)
    try:
        from news_fetcher.summarizer import summarize_article, check_ollama_status
        if check_ollama_status(TIER_QUALITY):
            summary = summarize_article(article)
            if summary:
                article.summary = summary
            db.session.commit()
    except Exception as e:
        logger.error(f"Article summarization error: {e}")
    return redirect(url_for("public.view_article", article_id=article_id))


def _article_page(article_id):
    params = {"article_id": article_id}
    if request.form.get("back"):
        params["back"] = request.form["back"]   # validated where it is used (navigation.safe_back)
    return redirect(url_for("public.view_article", **params))


def _process_paste(article_id):
    """Check the text and write the summaries now if the model is up."""
    from news_fetcher.summarizer import check_ollama_status
    if check_ollama_status(TIER_QUALITY):
        launch_ai_task("pasted_text", article_id)
        flash("Text saved. Checking it and writing the summaries now; this page reloads when that is done.", "success")
    else:
        flash("Text saved. The AI model is offline, so this will be finished on the next run.", "success")


@admin.route("/paste-article/<int:article_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def paste_article_text(article_id):
    """Article text a person copied from their own browser (pasted_text.py)."""
    from news_fetcher import pasted_text
    from news_fetcher.paste_cleanup import tidy_paste

    article = Article.query.get_or_404(article_id)
    text, byline, removed = tidy_paste(pasted_text.clean_paste(request.form.get("text")), article.source)
    problem = pasted_text.paste_problem(text)
    if problem:
        flash(problem, "error")
    elif pasted_text.submit(article, text, current_user.username, byline, removed) == pasted_text.HELD:
        flash("This doesn't look like the right article, so the text is on hold.", "error")
    else:
        _process_paste(article_id)
    return _article_page(article_id)


@admin.route("/paste-article/<int:article_id>/<any(approve, discard):decision>", methods=["POST"])
@role_required(ROLE_ADMIN)
def decide_pasted_text(article_id, decision):
    """Held text: use it anyway, or drop it. Admins only, so the person who
    pasted it can't wave it through unless they are one."""
    from news_fetcher import pasted_text

    article = Article.query.get_or_404(article_id)
    if decision == "approve":
        if pasted_text.approve(article, current_user.username):
            _process_paste(article_id)
    elif pasted_text.discard(article_id):
        flash("Pasted text discarded.", "success")
    return _article_page(article_id)


@admin.route("/rerank-outlet/<int:outlet_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def rerank_outlet(outlet_id):
    from aggregator.models import Outlet
    outlet = Outlet.query.get_or_404(outlet_id)
    label = request.form.get("label", "")
    scrape_status = request.form.get("scrape_status", "").strip() or None
    try:
        from news_fetcher.outlet_bias_llm import get_outlet_bias_from_llm
        bias_score = get_outlet_bias_from_llm(outlet.name)
        if bias_score is not None:
            outlet.bias_score = bias_score
            for article in outlet.articles:
                article.bias_score = bias_score
            db.session.commit()
    except Exception as e:
        logger.error(f"Re-rank error: {e}")
    return redirect_to_articles(label, scrape_status)


@admin.route("/rate-article/<int:article_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def rate_article(article_id):
    article = Article.query.get_or_404(article_id)
    label = request.form.get("label", "")
    scrape_status = request.form.get("scrape_status", "").strip() or None
    try:
        from datetime import datetime
        from news_fetcher.outlet_bias_llm import get_article_bias_from_llm
        # The model's reading is stored on its own; article.bias_score stays
        # the outlet's rating, which the balance counts use.
        lean, reason = get_article_bias_from_llm(article.title, article.content)
        article.model_lean = lean
        article.model_lean_reason = reason
        article.model_lean_at = datetime.utcnow()
        db.session.commit()
    except Exception as e:
        logger.error(f"Article rating error: {e}")
    return redirect_to_articles(label, scrape_status)


@admin.route("/scrape-article/<int:article_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def scrape_article_route(article_id):
    article = Article.query.get_or_404(article_id)
    label = request.form.get("label", "")
    scrape_status = request.form.get("scrape_status", "").strip() or None
    try:
        from news_fetcher.scraper import scrape_article
        result = scrape_article(article.url, fallback_content=article.content, force=True)
        apply_scrape_result(article, result)
        db.session.commit()
    except Exception as e:
        logger.error(f"Scrape error: {e}")
    return redirect_to_articles(label, scrape_status)


@admin.route("/scrape-all-missing", methods=["POST"])
@role_required(ROLE_ADMIN)
def scrape_all_missing():
    label = request.form.get("label", "")
    scrape_status = request.form.get("scrape_status", "").strip() or None
    _start_bulk_task("scrape_all_missing", _scrape_all_missing_task)
    return redirect_to_articles(label, scrape_status)


def _scrape_all_missing_task():
    from news_fetcher.scraper import scrape_article, should_auto_rescrape_article
    candidates = Article.query.filter(
        (Article.content == None) |
        (Article.content == "") |
        (db.func.length(Article.content) < 500) |
        (Article.scrape_status.in_(["pending", "failed"]))
    ).order_by(Article.fetched_at.desc()).limit(100).all()
    eligible = [article for article in candidates if should_auto_rescrape_article(article)][:20]
    if eligible:
        for article in eligible:
            result = scrape_article(article.url, fallback_content=article.content)
            apply_scrape_result(article, result)
        db.session.commit()


@admin.route("/rescrape-article/<int:article_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def rescrape_article_route(article_id):
    article = Article.query.get_or_404(article_id)
    label = request.form.get("label", "")
    scrape_status = request.form.get("scrape_status", "").strip() or None
    try:
        from news_fetcher.scraper import scrape_article
        result = scrape_article(article.url, fallback_content=article.content, force=True)
        apply_scrape_result(article, result)
        db.session.commit()
    except Exception as e:
        logger.error(f"Rescrape error: {e}")
    return redirect_to_articles(label, scrape_status)


@admin.route("/deep-report/<int:story_id>", methods=["POST"])
@role_required(ROLE_SCRAPER)
def deep_report_route(story_id):
    story = Story.query.get_or_404(story_id)
    label = request.form.get("label", "")
    try:
        if len(story.articles) >= 2:
            from news_fetcher.summarizer import generate_deep_report, check_ollama_status
            if check_ollama_status(TIER_QUALITY):
                report = generate_deep_report(story)
                if report:
                    story.deep_report = report
                    db.session.commit()
    except Exception as e:
        logger.error(f"Deep report error: {e}")
    if label:
        return redirect(url_for("admin.list_articles", topic=label))
    return redirect(url_for("admin.list_articles"))


@admin.route("/metrics")
@role_required(ROLE_ADMIN)
def metrics():
    return jsonify({
        "last_run_metrics": _load_json_setting("last_run_metrics"),
        "last_headline_site_metrics": _load_json_setting("last_headline_site_metrics"),
        "scrape_outcome_history": _load_json_setting("scrape_outcome_history_v1"),
    })
