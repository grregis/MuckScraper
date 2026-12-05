"""A reader's read marks follow a story that is merged into another (the grouping
review and the re-group pass), instead of being deleted with it."""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest


@pytest.fixture
def world():
    from aggregator import create_app, db
    from aggregator.models import Story, User
    with patch.dict("os.environ", DATABASE_URL="sqlite://", SECRET_KEY="fixture-key"):
        app = create_app()
    with app.app_context():
        db.create_all()
        users = [User(username=n, email=f"{n}@example.com", role="reader") for n in ("ann", "bob", "cy")]
        for user in users:
            user.set_password("password123")
        old, survivor = Story(title="Merged away"), Story(title="Survivor")
        db.session.add_all([*users, old, survivor])
        db.session.commit()
        yield app, [u.id for u in users], old.id, survivor.id


def test_a_mark_moves_to_the_surviving_story(world):
    from aggregator import db, reads
    from aggregator.models import ReadItem
    _, (ann, bob, cy), old, survivor = world
    reads.mark(ann, "story", old)
    reads.mark(bob, "story", survivor)   # unrelated mark stays where it is
    db.session.commit()

    reads.move_story_marks(old, survivor)
    db.session.commit()

    assert reads.read_ids(ann, "story") == {survivor}
    assert reads.read_ids(bob, "story") == {survivor}
    assert reads.read_ids(cy, "story") == set()
    assert ReadItem.query.filter_by(story_id=old).count() == 0


def test_a_reader_who_read_both_keeps_the_later_time(world):
    from aggregator import db, reads
    _, (ann, *_), old, survivor = world
    now = datetime.utcnow().replace(microsecond=0)
    reads.mark(ann, "story", old, when=now)
    reads.mark(ann, "story", survivor, when=now - timedelta(days=2))
    db.session.commit()

    reads.move_story_marks(old, survivor)
    db.session.commit()

    assert reads.get(ann, "story", survivor).read_at == now
    assert reads.get(ann, "story", old) is None
    assert reads.read_ids(ann, "story") == {survivor}


def test_the_mark_survives_deleting_the_merged_story(world):
    from aggregator import db
    from aggregator import reads
    from aggregator.models import Story
    from news_fetcher.fetch_and_store_articles.grouping_review import _reassign_story_rows
    _, (ann, *_), old, survivor = world
    reads.mark(ann, "story", old)
    db.session.commit()

    _reassign_story_rows(db.session.get(Story, old), db.session.get(Story, survivor))
    db.session.flush()
    db.session.delete(db.session.get(Story, old))
    db.session.commit()

    assert reads.read_ids(ann, "story") == {survivor}
