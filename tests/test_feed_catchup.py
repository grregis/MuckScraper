"""Catch-up: the headline poller collects between runs, and each run ingests
what it hasn't got (news_fetcher/feed_catchup.py, aggregator/breaking.py,
news_fetcher/breaking_feed.py)."""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

NOW = datetime(2026, 12, 10, 12, 0)


@pytest.fixture()
def app(monkeypatch):
    from aggregator import create_app, db
    monkeypatch.delenv("BREAKING_NEWS_ENABLED", raising=False)
    monkeypatch.delenv("FEED_CATCH_UP_ENABLED", raising=False)
    with patch.dict("os.environ", SECRET_KEY="catchup-fixture", DATABASE_URL="sqlite://"):
        app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


def _entry(url, title, feed_url="https://feeds.example.test/news", seen=NOW - timedelta(hours=1), **kw):
    from aggregator.models import FeedEntry
    return FeedEntry(url=url, link=url + "?utm=x", title=title, source_name="Example News",
                     feed_url=feed_url, published_at=seen, first_seen_at=seen, **kw)


# Settings ------------------------------------------------------------------

def test_catch_up_is_its_own_switch_off_by_default(app, monkeypatch):
    from aggregator import breaking
    assert breaking.current()["catch_up"] is False and breaking.polling_wanted() is False
    monkeypatch.setenv("FEED_CATCH_UP_ENABLED", "true")
    assert breaking.settings()["catch_up"] == {"value": True, "source": "env"}
    assert breaking.polling_wanted() is True and breaking.current()["enabled"] is False
    breaking.save({"catch_up": False})
    assert breaking.settings()["catch_up"]["source"] == "admin" and breaking.polling_wanted() is False
    with pytest.raises(ValueError):
        breaking.save({"catch_up": "yes"})


def test_poller_runs_for_catch_up_alone_without_flagging(app, monkeypatch):
    from aggregator import breaking
    from news_fetcher import breaking_feed
    breaking.save({"catch_up": True})
    monkeypatch.setattr(breaking_feed, "_last_poll", None)
    with patch.object(breaking_feed, "poll_feeds", return_value={"new": 0}) as poll:
        breaking_feed.run_if_due(now_monotonic=1000.0)
    poll.assert_called_once_with(flag=False)
    breaking.save({"enabled": True})
    monkeypatch.setattr(breaking_feed, "_last_poll", None)
    with patch.object(breaking_feed, "poll_feeds", return_value={"new": 0}) as poll:
        breaking_feed.run_if_due(now_monotonic=5000.0)
    poll.assert_called_once_with(flag=True)


def test_both_off_means_no_poll(app, monkeypatch):
    from news_fetcher import breaking_feed
    monkeypatch.setattr(breaking_feed, "_last_poll", None)
    with patch.object(breaking_feed, "poll_feeds") as poll:
        assert breaking_feed.run_if_due(now_monotonic=1000.0) is None
    poll.assert_not_called()


def test_headlines_keep_description_and_byline(app):
    from aggregator import breaking
    from aggregator.models import FeedEntry
    breaking.store_headlines([{"title": "Senate passes bill", "url": "https://news.example.test/a",
                               "source_name": "Example", "published_at": NOW,
                               "description": "<p>The Senate voted 60-40.</p>", "author": "Jane Doe"}],
                             "https://feeds.example.test/news", now=NOW)
    row = FeedEntry.query.one()
    assert row.description == "<p>The Senate voted 60-40.</p>" and row.author == "Jane Doe"
    assert row.ingested_at is None


# The run step --------------------------------------------------------------

def test_ingests_only_what_the_run_does_not_have(app):
    from aggregator import db
    from aggregator.models import Article, FeedEntry, RssFeed
    from news_fetcher import feed_catchup
    db.session.add(RssFeed(url="https://feeds.example.test/news", bucket="general", label="US News", enabled=True))
    db.session.add(Article(title="Already here", url="https://news.example.test/have", source="Example News"))
    db.session.add_all([
        _entry("https://news.example.test/have", "Already here"),
        _entry("https://news.example.test/new", "Scrolled off the feed", description="Teaser text", author="Jane Doe"),
        _entry("https://news.example.test/old", "Too old", seen=NOW - timedelta(days=2)),
        _entry("https://news.example.test/done", "Done before", ingested_at=NOW - timedelta(hours=5)),
    ])
    db.session.commit()
    calls = []

    def fake_store(articles, topic, provider=None, assign_topic=None):
        calls.append((articles, topic, provider))
        return {"input_articles": len(articles), "stored": len(articles), "skipped": {"duplicate_title": 0}}

    metrics = feed_catchup.ingest_polled_headlines(now=NOW, store=fake_store)
    assert len(calls) == 1
    (articles, topic, provider), = calls
    assert topic == "US News" and provider == "rss"
    assert articles == [{
        "title": "Scrolled off the feed", "content": "Teaser text",
        "url": "https://news.example.test/new?utm=x", "source_name": "Example News",
        "published_at": NOW - timedelta(hours=1), "image_url": None, "author": "Jane Doe",
    }]
    assert metrics["entries"] == 2 and metrics["already_stored"] == 1 and metrics["stored"] == 1
    marked = {e.url.rsplit("/", 1)[1]: e.ingested_at for e in FeedEntry.query}
    assert marked["have"] == NOW and marked["new"] == NOW     # looked at: not tried again
    assert marked["old"] is None                              # outside the window: left alone
    # A second run has nothing left to do.
    assert feed_catchup.ingest_polled_headlines(now=NOW + timedelta(hours=5), store=fake_store)["entries"] == 0
    assert len(calls) == 1


def test_a_failed_batch_is_tried_again_next_run(app):
    from aggregator import db
    from aggregator.models import FeedEntry
    from news_fetcher import feed_catchup
    db.session.add(_entry("https://news.example.test/x", "Will fail once"))
    db.session.commit()

    def broken(*args, **kwargs):
        raise RuntimeError("database hiccup")

    metrics = feed_catchup.ingest_polled_headlines(now=NOW, store=broken)
    assert metrics["status"] == "partial_error"
    assert FeedEntry.query.one().ingested_at is None
    later = feed_catchup.ingest_polled_headlines(
        now=NOW + timedelta(hours=1), store=lambda a, t, provider=None, assign_topic=None: {"stored": 1})
    assert later["stored"] == 1 and FeedEntry.query.one().ingested_at is not None


def test_unknown_feed_uses_the_runs_default_topic(app):
    from aggregator import db
    from news_fetcher import feed_catchup
    db.session.add(_entry("https://news.example.test/y", "From a feed since removed", feed_url="https://gone.example.test/rss"))
    db.session.commit()
    topics = []
    feed_catchup.ingest_polled_headlines(
        now=NOW, store=lambda a, t, provider=None, assign_topic=None: topics.append(t) or {"stored": 0})
    assert topics == ["Global News"]


# Sports and celebrity sections (option C, 2026-12-11) -----------------------

@pytest.mark.parametrize("url, left_out", [
    ("https://nypost.com/2026/12/10/sports/giants-lose-again/", True),
    ("https://nypost.com/2026/12/10/lifestyle/struggle-meals/", True),
    ("https://pagesix.com/2026/12/10/celebrity-news/a-scandal/", True),
    ("https://www.foxnews.com/outkick-sports/a-rant", True),
    ("https://www.bbc.co.uk/sport/football/12345", True),
    ("https://nypost.com/2026/12/10/us-news/subway-attack-trial/", False),
    ("https://nypost.com/2026/12/10/health/measles-outbreak/", False),
    ("https://www.foxnews.com/politics/senate-vote", False),
    ("https://www.washingtonexaminer.com/news/house/123/stopgap/", False),
    ("https://example.test/", False),
    ("", False),
])
def test_skipped_section(url, left_out):
    from news_fetcher.feed_catchup import skipped_section
    assert skipped_section(url) is left_out


def test_sports_and_gossip_are_marked_but_not_ingested(app):
    from aggregator import db
    from aggregator.models import FeedEntry, RssFeed
    from news_fetcher import feed_catchup
    db.session.add(RssFeed(url="https://feeds.example.test/news", bucket="general", label="US News", enabled=True))
    db.session.add_all([
        _entry("https://nypost.com/2026/12/10/us-news/a-trial/", "Trial delayed"),
        _entry("https://nypost.com/2026/12/10/sports/a-rant/", "Quarterback fires back"),
        _entry("https://pagesix.com/2026/12/10/celebrity-news/x/", "Star reveals diagnosis"),
    ])
    db.session.commit()
    sent = []

    def fake_store(articles, topic, provider=None, assign_topic=None):
        sent.extend(a["title"] for a in articles)
        return {"input_articles": len(articles), "stored": len(articles)}

    metrics = feed_catchup.ingest_polled_headlines(now=NOW, store=fake_store)
    assert sent == ["Trial delayed"]
    assert metrics["skipped"]["catchup_section"] == 2 and metrics["stored"] == 1
    assert all(e.ingested_at == NOW for e in FeedEntry.query)   # not tried again


# Analyse-all leaves out catch-up-only one-outlet stories (option D) ---------

def test_analyse_all_skips_one_outlet_catch_up_stories(app):
    from aggregator import db
    from aggregator.models import Article, FeedEntry, Story
    with patch.dict("os.environ", SECRET_KEY="catchup-fixture", DATABASE_URL="sqlite://"):
        from news_fetcher.fetch_and_store_articles.edition_content import stories_to_analyze
    run = NOW                      # the run's own fetch stores first ...
    marked = NOW + timedelta(minutes=5)   # ... then catch-up marks entries
    late = NOW + timedelta(minutes=6)     # ... and stores what was missing

    def story(sid, *articles):
        db.session.add(Story(id=sid, title=f"story {sid}", headline=f"story {sid}"))
        for n, (source, fetched, catch_up) in enumerate(articles):
            url = f"https://news.example.test/{sid}/{n}"
            db.session.add(Article(title=f"{sid}-{n}", url=url, source=source, story_id=sid, fetched_at=fetched))
            if catch_up is not None:
                db.session.add(FeedEntry(url=url, link=url, title=f"{sid}-{n}", source_name=source,
                                         published_at=NOW, first_seen_at=NOW - timedelta(hours=2),
                                         ingested_at=marked))
    story(1, ("New York Post", late, True))                                  # catch-up only, one outlet: out
    story(2, ("New York Post", late, True), ("CNN", run, None))              # two outlets: in
    story(3, ("Fox News", run, True))                                        # run's own fetch (entry marked later): in
    story(4, ("Fox News", late, True), ("Fox News", run - timedelta(days=3), None))  # old own article, new only catch-up: out
    story(5, ("BBC News", run, None))                                        # no feed entry: in
    db.session.commit()
    assert sorted(stories_to_analyze(NOW - timedelta(hours=24))) == [2, 3, 5]
