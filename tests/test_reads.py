"""Per-user read state (aggregator/reads.py): the Mark as read buttons,
Headlines hiding what a reader has read, and the Recently read page."""
from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest


@pytest.fixture
def world():
    from aggregator import create_app, db
    from aggregator.models import Article, Edition, EditionStory, Outlet, Story, User
    with patch.dict("os.environ", DATABASE_URL="sqlite://", SECRET_KEY="fixture-key"):
        app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, PUBLIC_READ_ACCESS=False)
    with app.app_context():
        db.create_all()
        now = datetime.utcnow().replace(microsecond=0)
        reader = User(username="reader", email="r@example.com", role="reader")
        reader.set_password("password123")
        other = User(username="other", email="o@example.com", role="reader")
        other.set_password("password123")
        outlet = Outlet(name="Daily", bias_score=3)
        stories = [Story(title=f"Headline {n}", headline=f"Headline {n}", created_at=now - timedelta(hours=n))
                   for n in range(3)]
        db.session.add_all([reader, other, outlet, *stories])
        db.session.flush()
        articles = [Article(title=f"Article {n}", url=f"https://daily.example/{n}", outlet=outlet, story=s,
                            date=now - timedelta(hours=n), scrape_status="success")
                    for n, s in enumerate(stories)]
        edition = Edition(date=date.today(), edition_type="morning", created_at=now, published=True)
        db.session.add_all([*articles, edition])
        db.session.flush()
        for rank, s in enumerate(stories, 1):
            db.session.add(EditionStory(edition_id=edition.id, story_id=s.id, rank=rank))
        db.session.commit()
        ids = {"reader": reader.id, "other": other.id, "stories": [s.id for s in stories],
               "article": articles[0].id}
    return app, ids


def _client(app, user_id):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
    return client


def test_marking_read_hides_the_story_from_headlines(world):
    app, ids = world
    client = _client(app, ids["reader"])
    first = ids["stories"][0]
    page = client.get("/headlines").get_data(as_text=True)
    assert "Headline 0" in page
    assert 'data-story-id="%d"' % first in page

    response = client.post(f"/read/story/{first}")
    assert response.status_code == 200
    assert response.get_json()["is_read"] is True
    page = client.get("/headlines").get_data(as_text=True)
    assert "Headline 0" not in page
    assert "Headline 1" in page
    assert "1 story you've read is hidden" in page

    # Undo brings it back.
    assert client.delete(f"/read/story/{first}").get_json()["is_read"] is False
    assert "Headline 0" in client.get("/headlines").get_data(as_text=True)


def test_read_state_is_per_user(world):
    app, ids = world
    _client(app, ids["reader"]).post(f"/read/story/{ids['stories'][0]}")
    other = _client(app, ids["other"])
    assert "Headline 0" in other.get("/headlines").get_data(as_text=True)
    assert "Headline 0" not in other.get("/read").get_data(as_text=True)


def test_marking_twice_keeps_one_row_and_moves_it_to_the_top(world):
    app, ids = world
    client = _client(app, ids["reader"])
    first, second, _ = ids["stories"]
    client.post(f"/read/story/{first}")
    client.post(f"/read/story/{second}")
    client.post(f"/read/story/{first}")
    from aggregator.models import ReadItem
    with app.app_context():
        assert ReadItem.query.count() == 2
    page = client.get("/read").get_data(as_text=True)
    assert page.index("Headline 0") < page.index("Headline 1")


def test_recently_read_lists_newest_first_with_articles(world):
    app, ids = world
    client = _client(app, ids["reader"])
    first, second, _ = ids["stories"]
    from aggregator import db, reads
    with app.app_context():
        base = datetime.utcnow()
        reads.mark(ids["reader"], "story", first, when=base - timedelta(minutes=3))
        reads.mark(ids["reader"], "article", ids["article"], when=base - timedelta(minutes=2))
        reads.mark(ids["reader"], "story", second, when=base - timedelta(minutes=1))
        db.session.commit()
    page = client.get("/read").get_data(as_text=True)
    assert page.index("Headline 1") < page.index("Article 0") < page.index("Headline 0")
    assert "data-mark-unread" in page


def test_recently_read_search(world):
    app, ids = world
    client = _client(app, ids["reader"])
    first, second, _ = ids["stories"]
    client.post(f"/read/story/{first}")
    client.post(f"/read/story/{second}")
    client.post(f"/read/article/{ids['article']}")
    page = client.get("/read?q=headline 1").get_data(as_text=True)
    assert "Headline 1" in page
    assert ">Headline 0<" not in page
    assert "Article 0" not in page
    # Outlet names match articles.
    page = client.get("/read?q=daily").get_data(as_text=True)
    assert "Article 0" in page
    assert ">Headline 1<" not in page
    # LIKE wildcards in the search are literal.
    assert "Nothing you've read matches" in client.get("/read?q=100%25").get_data(as_text=True)


def test_story_and_article_pages_show_the_toggle(world):
    app, ids = world
    client = _client(app, ids["reader"])
    first = ids["stories"][0]
    page = client.get(f"/story/{first}").get_data(as_text=True)
    assert 'class="read-toggle"' in page
    assert 'aria-pressed="false"' in page
    client.post(f"/read/story/{first}")
    page = client.get(f"/story/{first}").get_data(as_text=True)
    assert 'class="read-toggle is-read"' in page
    assert 'aria-pressed="true"' in page
    assert 'data-kind="article"' in client.get(f"/article/{ids['article']}").get_data(as_text=True)


def test_signed_out_pages_have_no_read_buttons(world):
    app, ids = world
    app.config["PUBLIC_READ_ACCESS"] = True
    client = app.test_client()
    assert "data-mark-read" not in client.get("/headlines").get_data(as_text=True)
    assert "read-toggle" not in client.get(f"/story/{ids['stories'][0]}").get_data(as_text=True)


def test_bad_targets(world):
    app, ids = world
    client = _client(app, ids["reader"])
    assert client.post("/read/story/999999").status_code == 404
    assert client.post("/read/topic/1").status_code == 404
    signed_out = app.test_client()
    assert signed_out.post(f"/read/story/{ids['stories'][0]}").status_code != 200

