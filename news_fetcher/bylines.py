# news_fetcher/bylines.py
#
# Article bylines (Regis, 2026-10-24). The author comes from the feed or API
# entry at ingestion; when that has none, from the publisher's own page
# (JSON-LD, then author meta tags) if the scraper fetched it. Pure functions:
# nothing here fetches or writes.

import json
import re

from bs4 import BeautifulSoup

MAX_BYLINE_CHARS = 200
# Input bounds, checked before any regex runs (security report 2026-12-17:
# several patterns below are superlinear on long crafted input). A real
# byline, markup included, is far shorter than either.
MAX_RAW_BYLINE_CHARS = 2000
MAX_BYLINE_TEXT_CHARS = 4 * MAX_BYLINE_CHARS
_OUTLET_SEPARATOR_RE = re.compile(r"\s*[,|]\s*|\s+[-–—]\s+")

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_BY_PREFIX_RE = re.compile(r"^\s*(?:written\s+)?by[:\s]+", re.I)
_SPACE_RE = re.compile(r"\s+")
_ROLE_SUFFIX_RE = re.compile(
    r",\s*(?:[\w-]+\s+){0,3}(?:contributor|correspondent|reporter|writer|editor|columnist)s?$", re.I)

# Wire services and desks that follow a reporter's name ("Jane Doe, CNN",
# "Jane Doe | Reuters"), compared lowercase. The article's own outlet name is
# dropped the same way.
_TRAILING_OUTLETS = {
    "ap", "associated press", "the associated press", "reuters", "afp",
    "agence france-presse", "bloomberg", "cnn", "bbc", "bbc news", "upi",
    "australian associated press", "aap", "pa", "press association", "pa media",
}

# Bylines that name no person.
_NOT_A_PERSON = {
    "staff", "staff writer", "staff report", "staff reports", "admin", "editor",
    "editors", "the editors", "news desk", "newsroom", "web staff", "wire",
    "wire service", "wire reports", "unknown", "none", "null", "author",
}


# A job title after a name with no comma ("Sam Jones Madrid correspondent",
# "MATTHEW LEE AP diplomatic writer", the Guardian and AP wire forms).
_ROLE_WORDS = r"(?:contributor|correspondent|reporter|writer|editor|columnist|producer|analyst|critic)s?"
_TRAILING_ROLE_RE = re.compile(r"\s+(?:\S+\s+){0,4}?" + _ROLE_WORDS + r"$", re.I)
_TRAILING_WIRE_RE = re.compile(r"\s+(?:the\s+)?(?:associated\s+press|ap)(?:\s+[\w-]+){0,3}$", re.I)
_NAME_PARTICLES = {"de", "da", "del", "della", "der", "di", "du", "la", "le", "van", "von", "bin", "al", "el", "st."}
_LIST_SPLIT_RE = re.compile(r"\s*,\s*(?:and\s+)?|\s+and\s+")
MAX_NAMES = 3


def _person_name(segment):
    """One name from a byline segment, without a trailing wire credit or job
    title, in normal case; None when nothing person-like is left."""
    seg = segment.strip(" ,")
    if seg.lower() in _TRAILING_OUTLETS | {"the associated press"}:
        return None
    if re.fullmatch(r"[^a-z\s]{2,}", seg):          # TODAY, CFP®, KTLA: a credit, not a name
        return None
    seg = _TRAILING_WIRE_RE.sub("", seg)
    if re.search(_ROLE_WORDS + r"$", seg, re.I):
        words = seg.split()
        if re.fullmatch(r"(?:staff|guardian staff|our)\s+" + _ROLE_WORDS, seg, re.I) or len(words) <= 1:
            return None
        if any(w.lower() in _NAME_PARTICLES or re.fullmatch(r"[A-Z]\.", w) for w in words):
            # "Mary Ann de la Cruz political reporter": drop the lowercase tail only.
            while len(words) > 2 and words[-1].islower():
                words.pop()
            seg = " ".join(words)
        else:
            # The Guardian's "Sam Jones Madrid correspondent": a first and last name.
            seg = " ".join(words[:2])
    if seg.isupper() and len(seg) > 3:
        seg = " ".join(_title_word(w) for w in seg.split())
    return seg.strip(" ,") or None


def _title_word(word):
    """JOE -> Joe, O'CARROLL -> O'Carroll, MCDONALD -> McDonald, JEAN-PAUL -> Jean-Paul."""
    out = "-".join(part[:1] + part[1:].lower() for part in word.split("-"))
    out = re.sub(r"(['’])([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    return re.sub(r"^Mc([a-z])", lambda m: "Mc" + m.group(1).upper(), out)


def _tidy_names(text):
    """Apply _person_name to each name in a list and keep up to MAX_NAMES.
    A byline that needs neither is returned as it was, so "Jane Doe, CFP"
    or "Kurt Knutsson, CyberGuy Report" keep their own punctuation."""
    if re.fullmatch(r"[A-Z]{2,6}", text):          # IANS, SWNS, KTLA: agencies
        return None
    parts = [p for p in _LIST_SPLIT_RE.split(text) if p.strip()]
    names = [_person_name(p) for p in parts]
    if names == [p.strip(" ,") for p in parts] and len(parts) <= MAX_NAMES:
        return text
    names = list(dict.fromkeys(n for n in names if n))
    if not names:
        return None
    if len(names) > MAX_NAMES:
        return ", ".join(names[:MAX_NAMES - 1]) + " and others"
    return _join_names(names)


def _strip_trailing_outlets(text, outlets):
    """Drop trailing outlet credits ("Jane Doe, CNN | Reuters" -> "Jane Doe")
    in one right-to-left pass over the separators, found once. The first
    segment is always kept. Same result as the old loop, which re-split the
    whole byline once per credit removed (quadratic)."""
    separators = list(_OUTLET_SEPARATOR_RE.finditer(text))
    end = len(text)
    for sep in reversed(separators):
        segment = text[sep.end():end].strip().lower()
        if segment and segment not in outlets:   # empty: two separators in a row
            break
        end = sep.start()
    if end == len(text):
        return text
    return text[:end].rstrip(" ,|-–—")


def clean_byline(raw, source_name=None, outlet_names=()):
    """A display byline from whatever a feed, API or page gave, or None.

    "By Jane Doe" -> "Jane Doe"; "jdoe@x.com (Jane Doe)" -> "Jane Doe";
    "Jane Doe, CNN" -> "Jane Doe"; "Jane Doe and John Roe" stays as it is.
    URLs, e-mail addresses alone, outlet names and "Staff" give None.
    `outlet_names` (lowercase) are other outlets' names: a syndicated piece
    credited "Washington Post" names no person either.
    """
    if not raw or not isinstance(raw, str) or len(raw) > MAX_RAW_BYLINE_CHARS:
        return None
    text = BeautifulSoup(raw, "html.parser").get_text(" ") if "<" in raw else raw
    text = _SPACE_RE.sub(" ", text).strip()
    if len(text) > MAX_BYLINE_TEXT_CHARS:
        return None

    # RSS 2.0 <author> is "email (Name)".
    match = re.fullmatch(r"\S+@\S+\s*\((.+)\)", text)
    if match:
        text = match.group(1).strip()
    text = _EMAIL_RE.sub("", text)
    text = re.sub(r"\(\s*\)", "", text)
    text = _BY_PREFIX_RE.sub("", text)
    text = text.strip(" ,|;-–—")

    # The Guardian's "Jane Doe in Nairobi and agencies"; The Hill's
    # "Jane Doe, opinion contributor".
    text = re.sub(r"\s+and\s+agencies$", "", text, flags=re.I)
    text = re.sub(r"\s+in\s+[A-Z][\w.'-]*(?:\s+(?:(?:de|da|do|dos|das|del|la|le|el|al)\s+)?[A-Z][\w.'-]*)*(?=\s+and\s|$)", "", text)
    text = _ROLE_SUFFIX_RE.sub("", text)

    own_outlet = (source_name or "").strip().lower()
    text = _strip_trailing_outlets(text, _TRAILING_OUTLETS | {own_outlet})

    text = _SPACE_RE.sub(" ", text).strip(" ,|;-–—")
    lowered = text.lower()
    if (not text or lowered in _NOT_A_PERSON or lowered in _TRAILING_OUTLETS
            or lowered == own_outlet or lowered in outlet_names or "://" in text or lowered.startswith("www.")
            or not re.search(r"[A-Za-z]", text) or re.search(r"\d", text)
            or re.search(r"\bstaff(?:\s+(?:writers?|reports?))?$", lowered)):
        return None
    if len(text) > MAX_BYLINE_CHARS:
        return None
    # A bare user name ("rrobinson") is not a byline.
    if " " not in text and text.islower():
        return None
    text = _tidy_names(text)
    if not text or text.lower() in _NOT_A_PERSON or text.lower() in outlet_names:
        return None
    return text


def feed_entry_author(entry):
    """The author of a feedparser entry (dc:creator, <author>, or authors[])."""
    author = entry.get("author")
    if author:
        return author
    names = [a.get("name") for a in (entry.get("authors") or []) if isinstance(a, dict) and a.get("name")]
    return " and ".join(names) if names else None


def _jsonld_author_names(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [value["name"]] if isinstance(value.get("name"), str) else []
    if isinstance(value, list):
        names = []
        for item in value:
            names.extend(_jsonld_author_names(item))
        return names
    return []


def jsonld_items(payload):
    stack = payload if isinstance(payload, list) else [payload]
    for item in stack:
        if not isinstance(item, dict):
            continue
        yield item
        graph = item.get("@graph")
        if isinstance(graph, list):
            yield from (g for g in graph if isinstance(g, dict))


def _join_names(names):
    names = [n for n in dict.fromkeys(n.strip() for n in names) if n]
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def author_from_html(html, source_name=None, soup=None):
    """The byline a publisher's page declares: JSON-LD article author, then
    the author meta tags. None when the page names no person. `soup` is the
    page already parsed (news_fetcher/scraper.py parses each page once)."""
    if not html:
        return None
    if soup is None:
        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            return None

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            payload = json.loads(script.string or script.get_text() or "")
        except Exception:
            continue
        for item in jsonld_items(payload):
            if "author" not in item:
                continue
            names = [clean_byline(n, source_name) for n in _jsonld_author_names(item["author"])]
            byline = _join_names([n for n in names if n])
            if byline:
                return byline

    for attrs in ({"name": "author"}, {"property": "article:author"},
                  {"name": "byl"}, {"name": "parsely-author"}):
        tag = soup.find("meta", attrs=attrs)
        byline = clean_byline(tag.get("content"), source_name) if tag else None
        if byline:
            return byline
    return None
