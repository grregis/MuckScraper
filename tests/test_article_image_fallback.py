"""The page's lead picture fills in when a feed carried none (2026-12-31).

`scraper.py` now reads the publisher page's og:image/twitter:image onto
`ScrapeResult.image`. `store_articles` uses it only when the feed supplied no
picture, and never for roundups (whose picture is cleared on purpose). Opinion
pieces are not scraped when first saved, so `save_opinion_piece` must not touch
`scrape_result` (a NameError there loses the piece).
"""
import os
from datetime import datetime
from unittest.mock import patch

import pytest

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SECRET_KEY"] = "test-secret-key-1234567890abcdef1234567890abcdef"

from aggregator import create_app, db
from aggregator.models import Article, OpinionPiece, Outlet, Topic
from news_fetcher.fetch_and_store_articles.ingestion import (
    save_opinion_piece,
    store_articles,
)
from news_fetcher.scraper import ScrapeResult


@pytest.fixture
def app_ctx():
    app = create_app()
    app.config["TESTING"] = True
    with app.app_context():
        db.create_all()
        db.session.add(Outlet(name="Test Wire", url="https://example.com", description="N/A"))
        db.session.add(Topic(name="US News", is_active=True))
        db.session.commit()
        yield app
        db.session.remove()
        db.drop_all()


def _article(url, title="A headline", image_url=None):
    article = {
        "title": title,
        "url": url,
        "content": "Article body snippet for testing.",
        "source_name": "Test Wire",
    }
    if image_url is not None:
        article["image_url"] = image_url
    return article


def _scrape(image=None):
    return ScrapeResult(content="Readable article body for testing.", status="success", image=image)


def _store(url, title="A headline", image_url=None, page_image=None):
    with patch("news_fetcher.fetch_and_store_articles.ingestion.get_embedding", return_value=[0.1] * 768), \
         patch("news_fetcher.fetch_and_store_articles.ingestion.classify_article", return_value=[]), \
         patch("news_fetcher.fetch_and_store_articles.ingestion.scrape_article", return_value=_scrape(page_image)):
        store_articles([_article(url, title=title, image_url=image_url)], "US News", provider="rss")
    return Article.query.filter_by(url=url).first()


def test_news_article_gets_the_page_picture(app_ctx):
    saved = _store("https://example.com/news/one", page_image="https://cdn.example.com/a.jpg")
    assert saved is not None
    assert saved.image_url == "https://cdn.example.com/a.jpg"


def test_feed_picture_is_kept(app_ctx):
    saved = _store("https://example.com/news/two",
                   image_url="https://feed.example.com/f.jpg",
                   page_image="https://page.example.com/p.jpg")
    assert saved is not None
    assert saved.image_url == "https://feed.example.com/f.jpg"


def test_roundup_never_gets_a_page_picture(app_ctx):
    # A roundup is dropped as low value before the picture step, so it never
    # picks up a page picture. (store_articles also clears a roundup's picture
    # explicitly; the `is_roundup` guard there keeps the new fallback from
    # putting one back.)
    saved = _store("https://example.com/news/morning-roundup",
                   title="Morning Rundown: A, and more",
                   page_image="https://page.example.com/r.jpg")
    assert saved is None


def test_opinion_piece_without_a_picture_still_saves(app_ctx):
    saved = save_opinion_piece(
        "An opinion title",
        "https://example.com/opinion/one",
        "Test Wire",
        datetime.utcnow(),
        "Opinion body.",
        None,
        set(),
    )
    assert saved is True
    assert OpinionPiece.query.filter_by(url="https://example.com/opinion/one").first() is not None
