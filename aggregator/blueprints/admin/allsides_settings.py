"""Settings › AllSides ratings (Regis, 2026-12-11): update the outlet bias
ratings from AllSides by pasting its ratings list.

AllSides refuses scripts, so nothing here fetches from it. The admin opens
the ratings page in a browser, copies the list and pastes it into the box;
Preview shows what would change, Apply stores the ratings
(news_fetcher/allsides_lookup.py), resets the 30-day timer and copies the
ratings onto the matching outlets and their articles."""
import logging

from flask import flash, redirect, render_template, request, url_for

from aggregator import db
from aggregator.models import Outlet
from aggregator.permissions import ROLE_ADMIN, role_required
from news_fetcher import allsides_lookup as allsides

from . import admin

logger = logging.getLogger(__name__)

MAX_PASTE = 400_000   # characters; the whole ratings page is well under this


def _outlet_scores():
    return {name: score for name, score in db.session.query(Outlet.name, Outlet.bias_score)}


def _parsed(text):
    parsed = allsides.parse_paste(text)
    rows = allsides.plan_update(parsed["entries"], _outlet_scores())
    return parsed, rows


@admin.route("/settings/allsides")
@role_required(ROLE_ADMIN)
def allsides_settings_page():
    return render_template("settings_allsides.html", status=allsides.update_status(),
                           page_url=allsides.RATINGS_PAGE_URL, labels=allsides.RATING_LABELS,
                           due_days=allsides.DUE_AFTER_DAYS, text="", parsed=None, rows=None)


@admin.route("/settings/allsides", methods=["POST"])
@role_required(ROLE_ADMIN)
def allsides_settings_update():
    text = (request.form.get("paste") or "")[:MAX_PASTE]
    parsed, rows = _parsed(text)
    if request.form.get("action") != "apply":
        if not parsed["entries"]:
            flash("No ratings found in that text. Copy the list from the AllSides ratings page, "
                  "with each outlet's rating (Left, Lean Left, Center, Lean Right, Right), and paste it again.", "error")
        return render_template("settings_allsides.html", status=allsides.update_status(),
                               page_url=allsides.RATINGS_PAGE_URL, labels=allsides.RATING_LABELS,
                               due_days=allsides.DUE_AFTER_DAYS, text=text, parsed=parsed, rows=rows)
    if not parsed["entries"]:
        flash("Nothing to apply: no ratings found in the pasted text.", "error")
        return redirect(url_for("admin.allsides_settings_page"))
    value = allsides.save_update(rows)
    db.session.commit()
    from news_fetcher.fetch_and_store_articles import sync_allsides_ratings
    try:
        updated = sync_allsides_ratings()
    except Exception:
        db.session.rollback()
        logger.exception("[AllSides] Applying the pasted ratings to outlets failed")
        flash("The ratings were saved, but updating the outlets stopped partway. "
              "The next full run finishes it; or apply the same paste again.", "error")
        return redirect(url_for("admin.allsides_settings_page"))
    allsides.note_outlets_updated(updated)
    flash(f"AllSides ratings updated: {value['pasted']} outlets read, {updated} outlet"
          f"{'' if updated == 1 else 's'} and their articles changed. "
          f"The next check is due in {allsides.DUE_AFTER_DAYS} days.", "success")
    return redirect(url_for("admin.allsides_settings_page"))
