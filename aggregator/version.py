"""MuckScraper's version, the new-release check, and the pending-migration check.

`__version__` is bumped with every release, alongside CHANGELOG.md's heading
(tests/test_version.py fails when the two disagree).

The release check is the only call this app makes about itself: once a day the
scheduler asks GitHub's public API for the latest release of the project
(one anonymous GET, nothing sent about the install) and stores the answer as
an AppSetting. Admin Tools shows it. It is on by default and can be switched
off on Admin Tools or with VERSION_CHECK=false in .env; the saved switch wins.

The migration check needs no network: it compares the database's Alembic
revision with the newest migration in this checkout, so an install that ran
`git pull` without `./install.sh` is told to run it.
"""
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path

import requests
from sqlalchemy import text

from aggregator.models import AppSetting, db

logger = logging.getLogger(__name__)

__version__ = "1.3.0"

GITHUB_REPO = "grregis/MuckScraper"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"

STATUS_KEY = "version_check_v1"
ENABLED_KEY = "version_check_enabled"
ENV_NAME = "VERSION_CHECK"
TIMEOUT_SECONDS = 10

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_TRUE_WORDS = ("1", "true", "yes", "on")


# Versions ---------------------------------------------------------------

def parse_version(text):
    """(major, minor, patch) from "1.3.0" or "v1.3.0"; None if it isn't one.
    A suffix ("1.4.0-rc1") is ignored: the check only reads full releases."""
    match = re.match(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def is_newer(candidate, current=__version__):
    """True when `candidate` is a later version than `current`."""
    new, now = parse_version(candidate), parse_version(current)
    return bool(new and now and new > now)


# The switch -------------------------------------------------------------

def _load(key):
    row = AppSetting.query.filter_by(key=key).first()
    if row is None or not row.value:
        return None
    try:
        return json.loads(row.value)
    except (TypeError, ValueError):
        return None


def _save(key, value):
    row = AppSetting.query.filter_by(key=key).first()
    if row is None:
        db.session.add(AppSetting(key=key, value=json.dumps(value)))
    else:
        row.value = json.dumps(value)
    db.session.commit()


def check_setting():
    """{"enabled": bool, "source": "admin" | "env" | "default"}."""
    saved = _load(ENABLED_KEY)
    if isinstance(saved, bool):
        return {"enabled": saved, "source": "admin"}
    raw = os.environ.get(ENV_NAME, "").strip().lower()
    if raw:
        return {"enabled": raw in _TRUE_WORDS, "source": "env"}
    return {"enabled": True, "source": "default"}


def set_enabled(enabled):
    _save(ENABLED_KEY, bool(enabled))


# The release check ------------------------------------------------------

def fetch_latest_release(timeout=TIMEOUT_SECONDS):
    """{"version", "url", "published_at"} of the project's latest release.
    Raises on a network error or an answer that isn't a release."""
    response = requests.get(
        LATEST_RELEASE_URL,
        headers={"Accept": "application/vnd.github+json",
                 "User-Agent": f"MuckScraper/{__version__}"},
        timeout=timeout,
    )
    response.raise_for_status()
    data = response.json()
    tag = data.get("tag_name") or ""
    if parse_version(tag) is None:
        raise ValueError(f"unexpected release tag {tag!r}")
    return {
        "version": tag.lstrip("v"),
        "url": data.get("html_url") or RELEASES_PAGE,
        "published_at": data.get("published_at"),
    }


def run_check(now=None, fetch=None):
    """Ask GitHub for the latest release and store the answer. Does nothing
    while the check is switched off. Never raises; returns the stored dict
    (None when skipped)."""
    if not check_setting()["enabled"]:
        return None
    now = now or datetime.utcnow()
    fetch = fetch or fetch_latest_release
    previous = _load(STATUS_KEY) or {}
    try:
        release = fetch()
        stored = {"checked_at": now.isoformat(timespec="seconds"), "error": None, **release}
    except Exception as exc:  # network, HTTP or format: keep the last good answer
        logger.warning("[Version] Release check failed: %s", exc)
        stored = {**previous, "checked_at": now.isoformat(timespec="seconds"),
                  "error": str(exc)[:200]}
    _save(STATUS_KEY, stored)
    return stored


# Pending migrations -----------------------------------------------------

def migration_state():
    """How the database's schema compares with this checkout's migrations:
    {"state": "current" | "behind" | "ahead" | "unknown", "database": [...],
     "code": [...]}. "behind" means `./install.sh` (Alembic upgrade) hasn't
    been run since the code was updated; "ahead" means the database was
    upgraded by newer code than is running."""
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        config = Config()
        config.set_main_option("script_location", str(MIGRATIONS_DIR))
        script = ScriptDirectory.from_config(config)
        code_heads = sorted(script.get_heads())
    except Exception as exc:
        logger.warning("[Version] Could not read the migrations: %s", exc)
        return {"state": "unknown", "database": [], "code": []}
    try:
        rows = db.session.execute(text("SELECT version_num FROM alembic_version")).fetchall()
        db_revisions = sorted(row[0] for row in rows)
    except Exception:
        db.session.rollback()
        return {"state": "unknown", "database": [], "code": code_heads}
    result = {"database": db_revisions, "code": code_heads}
    if not db_revisions:
        return {**result, "state": "unknown"}
    if db_revisions == code_heads:
        return {**result, "state": "current"}
    for revision in db_revisions:
        try:
            known = script.get_revision(revision)
        except Exception:
            known = None
        if known is None:
            return {**result, "state": "ahead"}
    return {**result, "state": "behind"}


# For the page -----------------------------------------------------------

def status():
    """Everything Admin Tools shows about the version."""
    setting = check_setting()
    stored = _load(STATUS_KEY) or {}
    latest = stored.get("version")
    try:
        checked_at = datetime.fromisoformat(stored["checked_at"]) if stored.get("checked_at") else None
    except (TypeError, ValueError):
        checked_at = None
    return {
        "current": __version__,
        "enabled": setting["enabled"],
        "source": setting["source"],
        "latest": latest,
        "release_url": stored.get("url") or RELEASES_PAGE,
        "update_available": bool(setting["enabled"] and latest and is_newer(latest)),
        "checked_at": checked_at,
        "error": stored.get("error"),
        "migrations": migration_state(),
    }
