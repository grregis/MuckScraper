"""publish_edition() counts each same-event skip once (2026-12-20).

The selection makes up to four passes over the candidates, and the old
counter added one every time a pass turned the same duplicate down, while the
log named it once: ed. 861 reported 12 skips and logged 4.
"""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest


@pytest.fixture()
def app():
    from aggregator import create_app, db
    with patch.dict("os.environ", SECRET_KEY="skip-count-fixture", DATABASE_URL="sqlite://"):
        app = create_app()
    app.config.update(TESTING=True)
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


def _story(db, models, story_id, title, outlets, score):
    now = datetime.utcnow()
    story = models.Story(id=story_id, title=title, headline=title, summary="Summary text.",
                         headline_score=score, created_at=now - timedelta(hours=2))
    db.session.add(story)
    for n, (outlet, bias) in enumerate(outlets):
        db.session.add(models.Article(
            title=title, url=f"https://example.com/{story_id}/{n}", source=outlet.name,
            outlet_id=outlet.id, bias_score=bias, content="Reporting. " * 40,
            fetched_at=now - timedelta(hours=1), date=now - timedelta(hours=1),
            story_id=story_id))
    return story


def test_each_duplicate_is_counted_once(app, caplog):
    from aggregator import db
    from aggregator import models
    from news_fetcher.fetch_and_store_articles import edition_publish as ep

    left = models.Outlet(name="Left Daily", bias_score=1)
    right = models.Outlet(name="Right Daily", bias_score=5)
    db.session.add_all([left, right])
    db.session.flush()
    both = [(left, 1), (right, 5)]

    _story(db, models, 1, "Senate confirms Jane Roe as Treasury secretary", both, 90)
    # Same event, ranked lower: skipped in every pass that reaches it.
    _story(db, models, 2, "Senate confirms Jane Roe as Treasury secretary", both, 80)
    others = [
        "Wildfire forces evacuations near Boulder",
        "Apple unveils foldable iPhone at Cupertino event",
        "Floods close schools across Bangladesh",
        "Lakers beat Celtics in overtime thriller",
        "Volcano erupts on Iceland's Reykjanes peninsula",
        "Measles outbreak spreads in Texas panhandle",
    ]
    for i, title in enumerate(others, 3):
        _story(db, models, i, title, both, 70 - i)
    db.session.commit()

    caplog.set_level("INFO")
    result = ep.publish_edition()

    assert result["status"] == "published"
    logged = [r for r in caplog.messages if "Skipping same-event duplicate candidate 2 " in r]
    assert len(logged) == 1
    assert result["dedupe_skip_count"] == 1
    assert 2 not in {es.story_id for es in models.Edition.query.one().edition_stories}
