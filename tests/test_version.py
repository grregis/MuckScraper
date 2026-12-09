"""Version number, new-release check and pending-migration check
(aggregator/version.py; the Version section of Admin Tools)."""
import re
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import text

from aggregator import version

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def app():
    from aggregator import create_app, db
    with patch.dict("os.environ", SECRET_KEY="version-fixture", DATABASE_URL="sqlite://"):
        app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


def _client(app, role=None):
    from flask.sessions import SecureCookieSessionInterface
    from werkzeug.test import Client
    from werkzeug.wrappers import Response
    from aggregator import db
    from aggregator.models import User
    client = Client(app, Response)
    if role:
        user = User(username=role, email=f"{role}@example.test", role=role)
        user.set_password("x" * 12)
        db.session.add(user)
        db.session.commit()
        cookie = SecureCookieSessionInterface().get_signing_serializer(app).dumps(
            {"_user_id": str(user.id), "_fresh": True})
        client.set_cookie("session", cookie)
    return client


def _release(tag="v9.0.0"):
    return lambda: {"version": tag.lstrip("v"), "url": "https://example.test/r", "published_at": None}


# The number itself ---------------------------------------------------------

def test_version_matches_the_newest_changelog_release():
    """Bump __version__ with each release: it must equal the newest released
    heading in CHANGELOG.md ("## [1.3.0] - ..."), Unreleased aside."""
    changelog = (ROOT / "CHANGELOG.md").read_text()
    newest = re.search(r"^## \[(\d+\.\d+\.\d+)\]", changelog, re.M).group(1)
    assert version.__version__ == newest


def test_parse_and_compare():
    assert version.parse_version("v1.3.0") == (1, 3, 0)
    assert version.parse_version("1.4") == (1, 4, 0)
    assert version.parse_version("1.4.0-rc1") == (1, 4, 0)
    assert version.parse_version("latest") is None
    assert version.is_newer("1.10.0", "1.9.2")
    assert version.is_newer("v2.0.0", "1.3.0")
    assert not version.is_newer("1.3.0", "1.3.0")
    assert not version.is_newer("1.2.9", "1.3.0")
    assert not version.is_newer("garbage", "1.3.0")


# The switch -----------------------------------------------------------------

def test_on_by_default_env_can_turn_off_and_saved_switch_wins(app, monkeypatch):
    monkeypatch.delenv("VERSION_CHECK", raising=False)
    assert version.check_setting() == {"enabled": True, "source": "default"}
    monkeypatch.setenv("VERSION_CHECK", "false")
    assert version.check_setting() == {"enabled": False, "source": "env"}
    version.set_enabled(True)
    assert version.check_setting() == {"enabled": True, "source": "admin"}


# The check ------------------------------------------------------------------

def test_check_stores_the_latest_release_and_flags_an_update(app, monkeypatch):
    monkeypatch.delenv("VERSION_CHECK", raising=False)
    stored = version.run_check(now=datetime(2026, 12, 9, 12, 0), fetch=_release("v9.0.0"))
    assert stored["version"] == "9.0.0" and stored["error"] is None
    status = version.status()
    assert status["latest"] == "9.0.0"
    assert status["update_available"] is True
    assert status["release_url"] == "https://example.test/r"
    assert status["checked_at"] == datetime(2026, 12, 9, 12, 0)


def test_same_version_is_not_an_update(app, monkeypatch):
    monkeypatch.delenv("VERSION_CHECK", raising=False)
    version.run_check(fetch=_release("v" + version.__version__))
    assert version.status()["update_available"] is False


def test_switched_off_makes_no_request_and_shows_no_update(app, monkeypatch):
    monkeypatch.delenv("VERSION_CHECK", raising=False)
    version.run_check(fetch=_release("v9.0.0"))
    version.set_enabled(False)

    def must_not_run():
        raise AssertionError("the check ran while switched off")
    assert version.run_check(fetch=must_not_run) is None
    assert version.status()["update_available"] is False


def test_a_failed_check_keeps_the_last_answer(app, monkeypatch):
    monkeypatch.delenv("VERSION_CHECK", raising=False)
    version.run_check(fetch=_release("v9.0.0"))

    def offline():
        raise ConnectionError("no network")
    stored = version.run_check(fetch=offline)
    assert stored["version"] == "9.0.0"
    assert "no network" in stored["error"]
    assert version.status()["update_available"] is True


def test_fetch_reads_githubs_answer_and_sends_nothing_about_the_install():
    class Answer:
        def raise_for_status(self):
            pass

        def json(self):
            return {"tag_name": "v1.4.0", "html_url": "https://github.com/x/r", "published_at": "2027-01-01T00:00:00Z"}

    with patch.object(version.requests, "get", return_value=Answer()) as get:
        release = version.fetch_latest_release()
    assert release == {"version": "1.4.0", "url": "https://github.com/x/r", "published_at": "2027-01-01T00:00:00Z"}
    args, kwargs = get.call_args
    assert args == (version.LATEST_RELEASE_URL,)
    assert set(kwargs) == {"headers", "timeout"}
    assert set(kwargs["headers"]) == {"Accept", "User-Agent"}


def test_fetch_refuses_an_answer_that_is_not_a_release():
    class Answer:
        def raise_for_status(self):
            pass

        def json(self):
            return {"message": "Not Found"}

    with patch.object(version.requests, "get", return_value=Answer()):
        with pytest.raises(ValueError):
            version.fetch_latest_release()


# Pending migrations ---------------------------------------------------------

def _set_db_revision(revision):
    from aggregator import db
    db.session.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32) NOT NULL)"))
    db.session.execute(text("DELETE FROM alembic_version"))
    if revision:
        db.session.execute(text("INSERT INTO alembic_version (version_num) VALUES (:r)"), {"r": revision})
    db.session.commit()


def test_migration_state(app):
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    config = Config()
    config.set_main_option("script_location", str(version.MIGRATIONS_DIR))
    script = ScriptDirectory.from_config(config)
    head = script.get_current_head()
    older = script.get_revision(head).down_revision
    older = older[0] if isinstance(older, tuple) else older

    assert version.migration_state()["state"] == "unknown"   # no alembic_version table
    _set_db_revision(head)
    assert version.migration_state()["state"] == "current"
    _set_db_revision(older)
    state = version.migration_state()
    assert state["state"] == "behind" and state["database"] == [older] and state["code"] == [head]
    _set_db_revision("ffffffffffff")
    assert version.migration_state()["state"] == "ahead"


# Admin Tools ----------------------------------------------------------------

def test_admin_tools_shows_version_update_and_waiting_migrations(app, monkeypatch):
    monkeypatch.delenv("VERSION_CHECK", raising=False)
    version.run_check(fetch=_release("v9.0.0"))
    _set_db_revision("0000aaaa0000")   # unknown to the code: "ahead"
    with patch.object(version, "migration_state", return_value={"state": "behind", "database": ["a1"], "code": ["b2"]}):
        page = _client(app, "admin").get("/admin/tools", base_url="http://localhost")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert f"MuckScraper {version.__version__}" in html
    assert "9.0.0 is available" in html
    assert "Updates are waiting for the database" in html


# One signed-in user per test: the fixture's app context outlives each request,
# so Flask-Login's cached user would carry over to a second client.

def test_toggle_is_admin_only(app, monkeypatch):
    monkeypatch.delenv("VERSION_CHECK", raising=False)
    scraper = _client(app, "scraper")
    assert scraper.post("/admin/version-check", data={"enabled": "false"},
                        base_url="http://localhost").status_code in (302, 403)
    assert version.check_setting()["source"] == "default"


def test_switching_off_saves_and_switching_on_checks_at_once(app, monkeypatch):
    monkeypatch.delenv("VERSION_CHECK", raising=False)
    admin = _client(app, "admin")
    admin.post("/admin/version-check", data={"enabled": "false"}, base_url="http://localhost")
    assert version.check_setting() == {"enabled": False, "source": "admin"}
    with patch.object(version, "fetch_latest_release", side_effect=_release("v9.1.0")) as fetch:
        admin.post("/admin/version-check", data={"enabled": "true"}, base_url="http://localhost")
    assert fetch.called
    assert version.status()["latest"] == "9.1.0"
