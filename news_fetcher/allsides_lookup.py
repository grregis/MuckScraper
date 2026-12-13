# news_fetcher/allsides_lookup.py
# AllSides Media Bias Ratings mapped to MuckScraper's 1-5 scale.
# 1=Left, 2=Lean Left, 3=Center, 4=Lean Right, 5=Right
# Source: allsides.com/media-bias/media-bias-ratings
# AllSides Media Bias Ratings(TM) by AllSides.com are licensed under a Creative
# Commons Attribution-NonCommercial 4.0 International License
# (https://creativecommons.org/licenses/by-nc/4.0/). The ratings below are
# theirs, mapped to this 1-5 scale; credit AllSides wherever you show them.
# Last updated: 2026-12-11, from the AllSides ratings list (BUILTIN_RATINGS_DATE).
# Keep it current: after a paste on Settings › AllSides ratings, copy the
# changes into this list so new installs start from them (Regis, 2026-12-13).
#
# This list is the starting point. An admin can update the ratings from
# AllSides itself on Settings › AllSides ratings (2026-12-11, Regis): copy the
# ratings list from allsides.com in a browser and paste it there. AllSides
# refuses scripts, so the update is a paste, never a fetch. Pasted ratings
# are stored in the AppSetting `allsides_ratings_v1` and win over this list.

from datetime import date

# When the list below was last checked against allsides.com. Shown to readers
# ("as of") and used for the 30-day reminder until an admin pastes a newer list.
BUILTIN_RATINGS_DATE = date(2026, 12, 11)

ALLSIDES_BIAS = {
    # Wire Services
    "Associated Press": 2,
    "AP": 2,
    "Reuters": 3,
    "United Press International": 3,
    "UPI": 3,

    # Public Broadcasting
    "NPR": 2,
    "PBS": 3,
    "PBS NewsHour": 3,
    "PBS News": 3,
    "BBC": 2,
    "BBC News": 3,

    # Center-Left Networks
    "ABC News": 2,
    "CBS News": 2,
    "NBC News": 2,
    "MSNBC": 1,
    "CNN": 2,

    # Print / Digital Center-Left
    "The Washington Post": 2,
    "Washington Post": 2,
    "The New York Times": 2,
    "New York Times": 2,
    "The Guardian": 1,
    "Guardian": 1,
    "The Atlantic": 1,
    "Atlantic": 1,
    "Politico": 2,
    "Business Insider": 2,
    "Fast Company": 2,
    "Vox": 1,
    "HuffPost": 1,
    "The Independent": 2,
    "Time": 2,
    "Newsweek": 3,

    # Center
    "Axios": 2,
    "The Hill": 3,
    "Hill": 3,
    "RealClearPolitics": 4,
    "Real Clear Politics": 4,
    "USA Today": 2,
    "Bloomberg": 3,
    "Forbes": 3,
    "Al Jazeera": 2,
    "Al Jazeera English": 2,
    "Christian Science Monitor": 3,
    "The Christian Science Monitor": 3,
    "The Economist": 2,

    # Center-Right
    "Wall Street Journal": 3,
    "The Wall Street Journal": 3,
    "National Post": 4,
    "The Telegraph": 4,
    "Telegraph": 4,
    "New York Post": 5,
    "NY Post": 5,
    "Daily Mail": 4,
    "The Daily Mail": 4,
    "Washington Examiner": 4,
    "Washington Times": 4,
    "The Washington Times": 4,
    "National Review": 4,
    "Fox Business": 4,
    "Reason": 3,
    "The Dispatch": 4,  # Lean Right (AllSides blind survey, 2024); added 2026-10-16

    # Right
    "Washington Free Beacon": 5,  # added 2026-10-16 with its feed
    "Fox News": 5,
    "Breitbart": 5,
    "Breitbart News": 5,
    "Breitbart News Network": 5,
    "The Daily Wire": 5,
    "Daily Wire": 5,
    "Newsmax": 4,
    "Toronto Sun": 5,
    "The Federalist": 5,
    "Daily Caller": 4,
    "The Daily Caller": 4,
    "New York Sun": 4,

    # Added from the AllSides ratings list, 2026-12-11 (Featured tab, pasted
    # on Settings › AllSides ratings).
    "AlterNet": 1,
    "Alternet": 1,
    "Associated Press Fact Check": 2,
    "Blaze Media": 5,
    "BuzzFeed News": 1,
    "CBN": 5,
    "CNBC": 2,
    "Daily Beast": 1,
    "Democracy Now!": 1,
    "Forgotten Fact Checks (National Review)": 5,
    "Independent Journal Review": 5,
    "Jacobin": 1,
    "Just The News": 4,
    "MS NOW": 1,
    "MS Now": 1,
    "MarketWatch": 3,
    "Mother Jones": 1,
    "NewsNation": 3,
    "One America News Network (OAN)": 5,
    "ProPublica": 2,
    "Semafor": 2,
    "Slate": 1,
    "The American Conservative": 4,
    "The American Spectator": 5,
    "The Daily Beast": 1,
    "The Epoch Times": 4,
    "The Free Press": 4,
    "The Intercept": 1,
    "The Nation": 1,
    "The New Yorker": 1,
    "The Post Millennial": 5,
    "Time Magazine": 2,
    "Upward News": 4,
    "WSJ": 3,
    "ZeroHedge": 4,
}


import json
import re
import time
import unicodedata
from datetime import datetime

RATINGS_SETTING = "allsides_ratings_v1"
SYNC_SETTING = "last_allsides_sync"   # the scheduler's 30-day sync timer
RATINGS_PAGE_URL = "https://www.allsides.com/media-bias/ratings"
DUE_AFTER_DAYS = 30

RATING_WORDS = {"left": 1, "lean left": 2, "center": 3, "lean right": 4, "right": 5}
RATING_LABELS = {1: "Left", 2: "Lean Left", 3: "Center", 4: "Lean Right", 5: "Right"}

_cache = {"at": 0.0, "value": None}
_CACHE_SECONDS = 60


def _load_setting():
    """The stored update: {"ratings": {name: 1-5}, "updated_at": iso, ...}, or {}."""
    from aggregator.models import AppSetting
    row = AppSetting.query.filter_by(key=RATINGS_SETTING).first()
    if not row or not row.value:
        return {}
    try:
        value = json.loads(row.value)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def stored_update():
    """The last pasted update, cached for a minute (the sync looks up every
    outlet). Outside an app context it is empty: the built-in list only."""
    now = time.monotonic()
    if _cache["value"] is not None and now - _cache["at"] < _CACHE_SECONDS:
        return _cache["value"]
    try:
        value = _load_setting()
    except Exception:
        value = {}
    _cache.update(at=now, value=value)
    return value


def invalidate_cache():
    _cache.update(at=0.0, value=None)


def current_ratings():
    """The built-in list with the pasted ratings on top."""
    ratings = dict(ALLSIDES_BIAS)
    for name, score in (stored_update().get("ratings") or {}).items():
        if isinstance(score, int) and 1 <= score <= 5:
            ratings[name] = score
    return ratings


def get_allsides_score(outlet_name):
    """
    Look up an outlet's AllSides bias score by name.
    Returns float score (1-5) or None if not found.
    Tries exact match first, then case-insensitive match.
    """
    if not outlet_name:
        return None
    ratings = current_ratings()

    # Exact match
    if outlet_name in ratings:
        return float(ratings[outlet_name])

    # Case-insensitive match
    outlet_lower = outlet_name.lower().strip()
    for key, score in ratings.items():
        if key.lower() == outlet_lower:
            return float(score)

    return None


# Pasting the AllSides list ------------------------------------------------

_PREFIX = re.compile(r"^(?:allsides\s+)?(?:media\s+bias\s+)?rating\s*:\s*", re.I)
_WORDS = "lean left|lean right|left|right|center|mixed"
_SAME_LINE = re.compile(r"^(?P<name>.*?\S)(?:\t+|\s{2,}|\s+[-\u2013\u2014|:]\s+)(?:(?:allsides\s+)?(?:media\s+bias\s+)?rating\s*:\s*)?(?P<rating>" + _WORDS + r")\s*$", re.I)
_NOISE = re.compile(
    r"^(?:\d[\d,.%\s]*|agree|disagree|community\b.*|confidence\b.*|see\s+(?:all|more)\b.*|"
    r"news\s+source|media\s+bias(?:\s+rating)?s?|ratings?|bias|type|source|rated|"
    r"show\s+more|load\s+more|read\s+more|.*\bagree\b.*|.*\bvotes?\b.*)$", re.I)
# The ratings table's Type column, when it ends up on the name's line.
_TYPES = r"News Media|Author|Think Tank\s*/\s*Policy Group|Think Tank|Organization|Advocacy Group|Government|Political Party|Other"
_TYPE_SUFFIX = re.compile(r"\s+(" + _TYPES + r")$", re.I)
_NEWS_TYPE = re.compile(r"^news\s+media$", re.I)
# The table's "Do you agree?" buttons, at the end of a copied row.
_VOTES = re.compile(r"(?:[\s\u2713\u2714\u2717\u2718\u00d7]*\b(?:agree|disagree)\b)+\s*$", re.I)
_OPINION = re.compile(r"\((?:[^)]*\b)?(?:opinion|editorial)s?\b[^)]*\)", re.I)


def name_key(name):
    """Fold an outlet name for matching: AllSides writes "CNN Digital",
    "ABC News (Online)", "New York Times (News)", "The Guardian"."""
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"\b(?:digital|online news|online)\s*$", " ", text.strip())
    text = re.sub(r"^the\s+", "", text.strip())
    key = re.sub(r"[^a-z0-9]+", "", text)
    return KEY_ALIASES.get(key, key)


# Our short outlet names whose AllSides name is spelled out.
KEY_ALIASES = {"wsj": "wallstreetjournal", "ap": "associatedpress", "upi": "unitedpressinternational",
               "nypost": "newyorkpost", "pbsnewshour": "pbsnews"}


def parse_paste(text):
    """Read outlet ratings out of text copied from the AllSides ratings page.

    Copying a web page gives either "Outlet<tab>Lean Left" on one line or
    the name on one line and the rating on a following one, with counts and
    labels in between; both are read. Returns entries [(name, score)] in
    order (first rating wins for a repeated name), plus the names rated
    Mixed, opinion/editorial sections (left out: we rate news), and how many
    rating lines had no name before them."""
    entries, seen = [], {}
    mixed, opinion, conflicts, other = [], [], [], []
    orphans = 0
    pending = None

    def add(name, rating):
        # The ratings table copies as "Name<tab>Type<tab>...": keep the name,
        # and leave out authors and think tanks (we rate news outlets).
        fields = [f.strip() for f in re.split(r"\t+|\s{2,}", name) if f.strip()]
        name = fields[0] if fields else ""
        kind = fields[1] if len(fields) > 1 else None
        name = re.sub(r"\s+", " ", name).strip(" \t-|:")
        suffix = _TYPE_SUFFIX.search(name)
        if suffix:
            kind = kind or suffix.group(1)
            name = name[:suffix.start()].strip()
        if kind and not _NEWS_TYPE.match(kind):
            other.append(name)
            return
        word = rating.lower()
        if _OPINION.search(name):
            opinion.append(name)
            return
        if word == "mixed":
            mixed.append(name)
            return
        key = name_key(name)
        if not key:
            return
        score = RATING_WORDS[word]
        if key in seen:
            if seen[key][1] != score:
                conflicts.append(name)
            return
        seen[key] = (name, score)
        entries.append((name, score))

    for raw in (text or "").splitlines():
        line = _VOTES.sub("", raw.strip()).strip()
        if not line:
            continue
        same = _SAME_LINE.match(line)
        if same and not _NOISE.match(same.group("name")):
            add(same.group("name"), same.group("rating"))
            pending = None
            continue
        bare = _PREFIX.sub("", line).strip().lower()
        if bare in RATING_WORDS or bare == "mixed":
            if pending:
                add(pending, bare)
                pending = None
            elif not _PREFIX.match(line):
                orphans += 1
            continue
        if _NOISE.match(line) or not re.search(r"[A-Za-z]", line) or len(line) > 90:
            continue
        pending = line
    return {"entries": entries, "mixed": mixed, "opinion": opinion,
            "conflicts": conflicts, "orphans": orphans, "not_news": other}


def plan_update(entries, outlets):
    """Compare pasted ratings with what we use. `outlets` maps each outlet
    in the database to its current score. Each pasted outlet is filed under
    our own name when one matches (so the lookup finds it), else under
    AllSides' name. Returns rows {allsides, ours, old, new, in_db} for every
    pasted outlet; `old` is the list's rating, else the outlet's own score."""
    ratings = current_ratings()
    ours = {}
    for name in list(ratings) + list(outlets):
        ours.setdefault(name_key(name), []).append(name)
    rows = []
    for name, score in entries:
        matches = ours.get(name_key(name), [])
        if matches:
            for our in dict.fromkeys(matches):
                old = ratings.get(our)
                if old is None and outlets.get(our) is not None:
                    old = int(round(outlets[our]))
                rows.append({"allsides": name, "ours": our, "old": old,
                             "new": score, "in_db": our in outlets})
        else:
            rows.append({"allsides": name, "ours": name, "old": None, "new": score, "in_db": False})
    return rows


def save_update(rows, now=None):
    """Store the pasted ratings (on top of any earlier update) and reset the
    30-day timer. The caller commits and then runs sync_allsides_ratings()
    to copy them onto outlets and their articles."""
    from aggregator import db
    from aggregator.models import AppSetting
    now = now or datetime.utcnow()
    previous = _load_setting().get("ratings") or {}
    ratings = dict(previous)
    for row in rows:
        ratings[row["ours"]] = row["new"]
    value = {"ratings": ratings, "updated_at": now.isoformat(timespec="seconds"),
             "pasted": len({r["allsides"] for r in rows}),
             "changed": sum(1 for r in rows if r["old"] != r["new"])}
    for key, text in ((RATINGS_SETTING, json.dumps(value, sort_keys=True)), (SYNC_SETTING, now.isoformat())):
        row = AppSetting.query.filter_by(key=key).first()
        if row:
            row.value = text
        else:
            db.session.add(AppSetting(key=key, value=text))
    invalidate_cache()
    return value


def note_outlets_updated(count):
    """Record how many outlets the sync after a pasted update changed."""
    from aggregator import db
    from aggregator.models import AppSetting
    row = AppSetting.query.filter_by(key=RATINGS_SETTING).first()
    if not row:
        return
    value = _load_setting()
    value["outlets_updated"] = count
    row.value = json.dumps(value, sort_keys=True)
    db.session.commit()
    invalidate_cache()


def ratings_as_of():
    """The date the ratings in use were last checked against allsides.com:
    the newer of the built-in list's date and the last pasted update."""
    stamp = stored_update().get("updated_at")
    try:
        pasted = datetime.fromisoformat(stamp).date() if stamp else None
    except ValueError:
        pasted = None
    return max(d for d in (BUILTIN_RATINGS_DATE, pasted) if d)


def update_status(now=None):
    """When the ratings were last checked against AllSides and whether a check
    is due (30 days after the newer of the built-in list and the last paste)."""
    now = now or datetime.utcnow()
    value = stored_update()
    stamp = value.get("updated_at")
    try:
        when = datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        when = None
    as_of = ratings_as_of()
    age = (now.date() - as_of).days
    return {"updated_at": when, "days": (now - when).days if when else None,
            "as_of": as_of, "age_days": age, "due": age >= DUE_AFTER_DAYS,
            "next_in": max(0, DUE_AFTER_DAYS - age),
            "builtin_as_of": BUILTIN_RATINGS_DATE,
            "pasted": value.get("pasted"), "changed": value.get("changed"),
            "outlets_updated": value.get("outlets_updated"),
            "stored": len(value.get("ratings") or {}), "builtin": len(ALLSIDES_BIAS)}
