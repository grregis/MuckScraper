"""Applying pasted AllSides ratings in the background (Regis, 2026-12-11).

Settings › AllSides ratings saves a paste and queues it here instead of
updating outlets inside the web request: every article of a changed outlet
takes its new rating, which already meant 11,000 rows for BBC News, and the
web worker stops a request after 30 seconds. The scheduler polls every 15
seconds (`poll()`), runs `sync_allsides_ratings()` in its own process, and
records the outcome for the settings page.

State lives in the AppSetting `allsides_apply_v1`:
  {"state": "pending" | "running" | "done" | "error",
   "requested_at", "started_at", "finished_at", "outlets_updated", "error"}
"""
import json
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

STATE_KEY = "allsides_apply_v1"


def _now():
    return datetime.utcnow().isoformat(timespec="seconds")


def status():
    from aggregator.models import AppSetting
    row = AppSetting.query.filter_by(key=STATE_KEY).first()
    if not row or not row.value:
        return {}
    try:
        value = json.loads(row.value)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _save(value):
    from aggregator import db
    from aggregator.models import AppSetting
    row = AppSetting.query.filter_by(key=STATE_KEY).first()
    text = json.dumps(value, sort_keys=True)
    if row:
        row.value = text
    else:
        db.session.add(AppSetting(key=STATE_KEY, value=text))
    db.session.commit()


def request_apply():
    """Queue an update of outlets from the saved ratings. A request made while
    one is running queues another run after it, so the newest paste wins."""
    current = status()
    value = {"state": "pending", "requested_at": _now()}
    if current.get("state") == "running":
        value.update(started_at=current.get("started_at"), rerun=True)
    _save(value)
    return value


def run_pending(sync=None):
    """Run a queued update if there is one. Returns the outlets updated, or
    None when nothing was queued. `sync` is sync_allsides_ratings (a
    parameter for tests)."""
    current = status()
    if current.get("state") != "pending":
        return None
    if sync is None:
        from news_fetcher.fetch_and_store_articles import sync_allsides_ratings as sync
    from aggregator import db
    from news_fetcher import allsides_lookup
    _save({"state": "running", "requested_at": current.get("requested_at"), "started_at": _now()})
    allsides_lookup.invalidate_cache()   # read the paste just saved by the web app
    try:
        updated = sync()
    except Exception as exc:
        db.session.rollback()
        logger.exception("[AllSides] Applying the saved ratings failed")
        _save({"state": "error", "requested_at": current.get("requested_at"), "finished_at": _now(),
               "error": str(exc)[:300]})
        return None
    allsides_lookup.note_outlets_updated(updated)
    after = status()
    if after.get("rerun"):
        # Another paste was applied while this ran: go again with it.
        _save({"state": "pending", "requested_at": after.get("requested_at")})
    else:
        _save({"state": "done", "requested_at": current.get("requested_at"),
               "finished_at": _now(), "outlets_updated": updated})
    logger.info(f"[AllSides] Saved ratings applied: {updated} outlet(s) updated")
    return updated


def poll(app):
    """The scheduler's 15-second check."""
    with app.app_context():
        try:
            run_pending()
        except Exception:
            logger.exception("[AllSides] Apply check failed")


def mark_interrupted_at_startup():
    """An update left running died with the previous scheduler process; queue
    it again (the sync skips outlets already updated)."""
    current = status()
    if current.get("state") == "running":
        _save({"state": "pending", "requested_at": current.get("requested_at"), "restarted": True})
