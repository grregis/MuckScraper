"""detect_duplicate_outlet_content keeps each outlet's recent article texts
instead of reading ten whole article bodies for every new article; the answers
are the same as reading the database."""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

WALL = "<p>" + "Please sign in to keep reading this article from our site. " * 4 + "</p>"
OTHER = "<p>" + "A council voted on a bridge budget after a long public hearing. " * 4 + "</p>"


@pytest.fixture
def world():
    from aggregator import create_app, db
    from aggregator.models import Article, Outlet
    from news_fetcher.fetch_and_store_articles import ingestion
    with patch.dict("os.environ", DATABASE_URL="sqlite://", SECRET_KEY="fixture-key"):
        app = create_app()
    with app.app_context():
        db.create_all()
        outlet = Outlet(name="Daily")
        db.session.add(outlet)
        db.session.flush()
        now = datetime.utcnow()
        for n in range(2):
            db.session.add(Article(title=f"Wall {n}", url=f"https://daily.example/{n}", outlet_id=outlet.id,
                                   content=WALL, date=now - timedelta(hours=n)))
        db.session.commit()
        ingestion._OUTLET_TEXTS.clear()
        yield ingestion, outlet.id
        ingestion._OUTLET_TEXTS.clear()
        db.session.remove()
        db.drop_all()


def test_a_page_like_the_outlets_recent_pages_is_a_duplicate(world):
    ingestion, outlet_id = world
    dup, reason = ingestion.detect_duplicate_outlet_content(WALL, outlet_id)
    assert dup and "near-identical to 2 other articles" in reason
    assert ingestion.detect_duplicate_outlet_content(OTHER, outlet_id) == (False, None)


def test_the_outlets_texts_are_read_once(world):
    ingestion, outlet_id = world
    ingestion.detect_duplicate_outlet_content(OTHER, outlet_id)
    with patch.object(ingestion.db.session, "query", side_effect=AssertionError("read the database again")):
        assert ingestion.detect_duplicate_outlet_content(WALL, outlet_id)[0]


def test_an_article_stored_in_the_batch_counts_for_the_next_one(world):
    ingestion, outlet_id = world
    from aggregator import db
    from aggregator.models import Article
    Article.query.delete()
    db.session.commit()
    ingestion._OUTLET_TEXTS.clear()
    assert ingestion.detect_duplicate_outlet_content(WALL, outlet_id) == (False, None)
    ingestion.note_outlet_article(outlet_id, WALL)
    assert ingestion.detect_duplicate_outlet_content(WALL, outlet_id) == (False, None)  # one match is not enough
    ingestion.note_outlet_article(outlet_id, WALL)
    assert ingestion.detect_duplicate_outlet_content(WALL, outlet_id)[0]


def test_only_the_last_ten_are_kept(world):
    ingestion, outlet_id = world
    ingestion.detect_duplicate_outlet_content(OTHER, outlet_id)
    for n in range(15):
        ingestion.note_outlet_article(outlet_id, f"<p>article number {n} " + "x" * 120 + "</p>")
    assert len(ingestion._OUTLET_TEXTS[outlet_id][1]) == ingestion.OUTLET_TEXTS_KEPT


def test_the_audit_reads_the_database_and_leaves_out_the_article_it_is_checking(world):
    ingestion, outlet_id = world
    from aggregator.models import Article
    first = Article.query.order_by(Article.id).first()
    ingestion.detect_duplicate_outlet_content(OTHER, outlet_id)  # primes the cache
    # Only one other article remains once `first` is left out: not a duplicate.
    assert ingestion.detect_duplicate_outlet_content(WALL, outlet_id, exclude_article_id=first.id) == (False, None)
