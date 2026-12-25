"""Container Restart refuses while a backfill is running (admin/tools.py)."""
import json
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from news_fetcher.backfill import BACKFILL_STATUS_KEY
from news_fetcher.byline_backfill import STATUS_KEY as BYLINE_STATUS_KEY


@pytest.fixture
def client():
    from aggregator import create_app, db
    from aggregator.models import User
    with patch.dict("os.environ", DATABASE_URL="sqlite://", SECRET_KEY="fixture-key"):
        app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app.app_context():
        db.create_all()
        user = User(username="admin", email="admin@example.com", role="admin")
        user.set_password("password123")
        db.session.add(user)
        db.session.commit()
        client = app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(user.id)
            session["_fresh"] = True
        yield client
        db.session.remove()
        db.drop_all()


def _status(key, status, started_hours_ago, updated_hours_ago):
    from aggregator import db
    from aggregator.models import AppSetting
    now = datetime.utcnow()
    db.session.add(AppSetting(key=key, value=json.dumps({
        "status": status, "started_at": (now - timedelta(hours=started_hours_ago)).isoformat(),
        "updated_at": (now - timedelta(hours=updated_hours_ago)).isoformat()})))
    db.session.commit()


def _restarted(client, container, **data):
    with patch("aggregator.blueprints.admin.tools.requests.post") as post:
        client.post(f"/admin/containers/{container}/restart", data=data)
    return post.called


@pytest.mark.parametrize("key", [BACKFILL_STATUS_KEY, BYLINE_STATUS_KEY])
@pytest.mark.parametrize("status", ["starting", "running"])
def test_running_backfill_blocks_the_scheduler_but_not_the_app(client, key, status):
    _status(key, status, started_hours_ago=9, updated_hours_ago=0)
    assert not _restarted(client, "scheduler")
    assert not _restarted(client, "postgres")
    assert _restarted(client, "app")
    assert _restarted(client, "scheduler", force="true")


@pytest.mark.parametrize("status, updated_hours_ago", [("stopped", 0), ("done", 0), ("running", 9)])
def test_finished_or_dead_backfill_does_not_block(client, status, updated_hours_ago):
    _status(BACKFILL_STATUS_KEY, status, started_hours_ago=10, updated_hours_ago=updated_hours_ago)
    assert _restarted(client, "scheduler")
