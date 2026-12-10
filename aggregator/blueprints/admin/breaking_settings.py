"""Settings › Breaking News: whether the scheduler polls the general RSS
feeds for headlines (off by default, so an upgrade starts no polling), how
often, and how many outlets within how many minutes make an event breaking.
The values are saved as one setting (aggregator/breaking.py) and override the
BREAKING_* variables in .env until reset."""
from flask import flash, redirect, render_template, request, url_for

from aggregator import breaking
from aggregator.permissions import ROLE_ADMIN, role_required

from . import admin

# name: (label, what it does, unit)
NUMBERS = {
    "poll_minutes": ("Check every", "How often the general feeds are read. Some publishers ignore conditional requests, so a shorter interval costs them (and you) more traffic.", "minutes"),
    "min_outlets": ("Outlets needed", "How many different outlets must carry an event for it to count as breaking. A headline a feed marks BREAKING or LIVE still needs two.", "outlets"),
    "span_minutes": ("Within", "How close together in time those outlets' headlines must be.", "minutes"),
}


@admin.route("/settings/breaking")
@role_required(ROLE_ADMIN)
def breaking_settings_page():
    from aggregator.models import FeedEntry
    values = breaking.settings()
    return render_template(
        "settings_breaking.html",
        values=values,
        numbers=NUMBERS,
        limits={name: (FIELD[2], FIELD[3]) for name, FIELD in breaking.FIELDS.items() if name in NUMBERS},
        env_names={name: FIELD[0] for name, FIELD in breaking.FIELDS.items()},
        saved=any(entry["source"] == "admin" for entry in values.values()),
        stored=FeedEntry.query.count(),
        flagged=FeedEntry.query.filter_by(is_breaking=True).count(),
        ingested=FeedEntry.query.filter(FeedEntry.ingested_at.isnot(None)).count(),
    )


@admin.route("/settings/breaking", methods=["POST"])
@role_required(ROLE_ADMIN)
def save_breaking_settings():
    if request.form.get("reset") == "true":
        breaking.reset()
        flash("Breaking News settings reset to .env.", "success")
        return redirect(url_for("admin.breaking_settings_page"))
    try:
        values = {"enabled": request.form.get("enabled") == "true",
                  "catch_up": request.form.get("catch_up") == "true"}
        for name in NUMBERS:
            if name in request.form:
                values[name] = request.form.get(name, "").strip()
        breaking.save(values)
    except ValueError as e:
        label = NUMBERS.get(str(e), (str(e),))[0].lower()
        low, high = breaking.FIELDS.get(str(e), (None, None, None, None))[2:]
        flash(f"“{label}” needs a whole number from {low} to {high}.", "error")
    else:
        flash("Breaking News settings saved.", "success")
    return redirect(url_for("admin.breaking_settings_page"))
