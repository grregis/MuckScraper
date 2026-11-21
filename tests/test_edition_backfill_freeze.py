"""Published editions stay as printed: a superseded edition is re-exported only
when a gap (story with no text) was filled, not when a story was rewritten
because it gained articles (Regis, 2026-11-20)."""
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest


@pytest.fixture()
def app():
    from aggregator import create_app, db
    with patch.dict("os.environ", SECRET_KEY="freeze-fixture", DATABASE_URL="sqlite://"):
        app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


def _story(db, title, summary, deep_report, n_articles=2):
    from aggregator.models import Article, Story
    story = Story(title=title, summary=summary, deep_report=deep_report)
    db.session.add(story)
    db.session.flush()
    for i in range(n_articles):
        db.session.add(Article(title=f"{title} {i}", url=f"https://example.com/{title}/{i}",
                               source="Example", story_id=story.id, fetched_at=datetime.utcnow()))
    db.session.flush()
    return story


def _edition(db, day, kind, stories, created):
    from aggregator.models import Edition, EditionStory
    ed = Edition(date=day, edition_type=kind, created_at=created, published=True)
    db.session.add(ed)
    db.session.flush()
    for rank, story in enumerate(stories, 1):
        db.session.add(EditionStory(edition_id=ed.id, story_id=story.id, rank=rank))
    db.session.flush()
    return ed


def test_story_text_missing():
    from types import SimpleNamespace as S
    from news_fetcher.fetch_and_store_articles.edition_content import story_text_missing
    assert story_text_missing(S(summary=None, deep_report="r", articles=[1, 2]))
    assert story_text_missing(S(summary="s", deep_report=None, articles=[1, 2]))
    assert not story_text_missing(S(summary="s", deep_report=None, articles=[1]))
    assert not story_text_missing(S(summary="s", deep_report="r", articles=[1, 2]))


def test_only_gap_fills_reexport_superseded_editions(app):
    from aggregator import db
    from news_fetcher.fetch_and_store_articles import edition_content as ec
    today = date.today()
    now = datetime.utcnow()
    rewritten = _story(db, "rewritten", "old summary", "old report")   # gained articles
    gap = _story(db, "gap", None, None)                                 # LLM was down
    current = _story(db, "current", "s", "r")
    ed_rewrite = _edition(db, today - timedelta(days=1), "morning", [rewritten], now - timedelta(hours=30))
    ed_gap = _edition(db, today - timedelta(days=1), "evening", [gap], now - timedelta(hours=20))
    _edition(db, today, "morning", [current], now)
    db.session.commit()

    def fill(story, metrics, **kw):
        story.summary, story.deep_report = "new summary", "new report"
        return story.title != "current"

    with patch.object(ec, "_fill_story_content", side_effect=fill), \
         patch("news_fetcher.summarizer.check_ollama_status", return_value=True):
        metrics = ec.process_current_edition(backfill_recent=True)

    assert metrics["backfilled_edition_ids"] == [ed_gap.id]
    assert rewritten.summary == "new summary"        # still refreshed in the database
    assert ed_rewrite.id not in metrics["backfilled_edition_ids"]
