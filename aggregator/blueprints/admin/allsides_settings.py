"""Settings › AllSides ratings (Regis, 2026-12-11): update the outlet bias
ratings from AllSides by pasting its ratings list.

AllSides refuses scripts, so nothing here fetches from it. The admin opens
the ratings page in a browser, copies the list and pastes it into the box;
Preview shows what would change, Apply stores the ratings
(news_fetcher/allsides_lookup.py), resets the 30-day timer and queues the
update of the matching outlets and their articles, which the scheduler runs
within seconds (news_fetcher/allsides_apply.py): an outlet's every article
takes its new rating, too slow for a web request as the database grows."""
from flask import flash, redirect, render_template, request, url_for

from aggregator import db
from aggregator.models import Outlet
from aggregator.permissions import ROLE_ADMIN, role_required
from news_fetcher import allsides_lookup as allsides

from . import admin

MAX_PASTE = 400_000   # characters; the whole ratings page is well under this


def _outlet_scores():
    return {name: score for name, score in db.session.query(Outlet.name, Outlet.bias_score)}


def _apply_status():
    from datetime import datetime
    from news_fetcher import allsides_apply
    value = dict(allsides_apply.status())
    for key in ("requested_at", "started_at", "finished_at"):
        try:
            value[key] = datetime.fromisoformat(value[key]) if value.get(key) else None
        except (TypeError, ValueError):
            value[key] = None
    return value


def _page(**extra):
    values = dict(status=allsides.update_status(), apply=_apply_status(),
                  page_url=allsides.RATINGS_PAGE_URL, labels=allsides.RATING_LABELS,
                  due_days=allsides.DUE_AFTER_DAYS, text="", parsed=None, rows=None)
    values.update(extra)
    return render_template("settings_allsides.html", **values)


def _parsed(text):
    parsed = allsides.parse_paste(text)
    rows = allsides.plan_update(parsed["entries"], _outlet_scores())
    return parsed, rows


@admin.route("/settings/allsides")
@role_required(ROLE_ADMIN)
def allsides_settings_page():
    return _page()


@admin.route("/settings/allsides", methods=["POST"])
@role_required(ROLE_ADMIN)
def allsides_settings_update():
    text = (request.form.get("paste") or "")[:MAX_PASTE]
    parsed, rows = _parsed(text)
    if request.form.get("action") != "apply":
        if not parsed["entries"]:
            flash("No ratings found in that text. Copy the list from the AllSides ratings page, "
                  "with each outlet's rating (Left, Lean Left, Center, Lean Right, Right), and paste it again.", "error")
        return _page(text=text, parsed=parsed, rows=rows)
    if not parsed["entries"]:
        flash("Nothing to apply: no ratings found in the pasted text.", "error")
        return redirect(url_for("admin.allsides_settings_page"))
    value = allsides.save_update(rows)
    db.session.commit()
    from news_fetcher import allsides_apply
    allsides_apply.request_apply()
    flash(f"AllSides ratings saved: {value['pasted']} outlets read. The outlets and their articles "
          "are being updated in the background; this page shows when it's done.", "success")
    return redirect(url_for("admin.allsides_settings_page"))
