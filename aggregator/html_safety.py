"""HTML allowlist shared by the scraper (when content is stored) and the
templates (when it is shown).

Scraped article HTML and LLM-written text both come from outside, so they
are filtered on the way in AND on the way out: the stored copy is cleaned by
news_fetcher/scraper.py, and templates clean it again at render time in case
anything was stored by another path (an older scrape, a fallback, a manual
edit). Formatting survives; anything that can run code does not.
"""
import re

import bleach
from markupsafe import Markup, escape

try:
    import nh3
except ImportError:  # falls back to bleach, slower and the same rules
    nh3 = None

ALLOWED_TAGS = [
    "p", "br", "h1", "h2", "h3", "h4", "h5", "h6",
    "strong", "em", "b", "i", "u",
    "ul", "ol", "li",
    "blockquote", "pre", "code",
    "a", "img",
    "table", "thead", "tbody", "tr", "th", "td",
]

ALLOWED_ATTRIBUTES = {
    "a":   ["href", "title"],
    "img": ["src", "alt", "title"],
    "td":  ["colspan", "rowspan"],
    "th":  ["colspan", "rowspan"],
}

# Applies to href/src: blocks javascript:, data: and similar URLs.
ALLOWED_PROTOCOLS = ["http", "https", "mailto"]


# What bleach.clean() allows when given no `tags` or `attributes`: for text
# that may carry a little inline markup (a JSON-LD article body, a feed teaser).
INLINE_TAGS = ["a", "abbr", "acronym", "b", "blockquote", "code", "em", "i", "li", "ol", "strong", "ul"]
INLINE_ATTRIBUTES = {"a": ["href", "title"], "abbr": ["title"], "acronym": ["title"]}

if nh3 is not None:
    _ARTICLE_RULES = dict(
        tags=set(ALLOWED_TAGS),
        attributes={tag: set(attrs) for tag, attrs in ALLOWED_ATTRIBUTES.items()},
        url_schemes=set(ALLOWED_PROTOCOLS),
        # bleach adds no rel to links, and drops a disallowed tag but keeps
        # its text (a stray <script>'s code included), so the same here.
        link_rel=None,
        clean_content_tags=set(),
    )
    _INLINE_RULES = dict(
        tags=set(INLINE_TAGS),
        attributes={tag: set(attrs) for tag, attrs in INLINE_ATTRIBUTES.items()},
        url_schemes={"http", "https", "mailto"},
        link_rel=None,
        clean_content_tags=set(),
    )


# Block-level tags that are not allowed above. bleach, stripping one, leaves a
# newline where its start tag was (so "<div>One</div><div>Two</div>" is not
# "OneTwo" to anything reading the text); ammonia leaves nothing, so the
# newline is put in first.
_STRIPPED_BLOCK_START = re.compile(
    r"(?<!^)<(?:address|article|aside|details|dialog|dd|div|dl|dt|fieldset|figcaption|figure|footer|form"
    r"|header|hgroup|hr|main|nav|section)(?=[\s/>])", re.IGNORECASE)


def sanitize_html(raw_html):
    """Keep formatting tags; drop scripts, event handlers, iframes, forms and
    unsafe URLs. Disallowed tags are stripped, keeping their text.

    nh3 (the Rust ammonia library) does this several times faster than
    bleach, which matters twice: every scrape, and every article page the web
    app renders (clean_html below)."""
    if nh3 is not None:
        return nh3.clean(_STRIPPED_BLOCK_START.sub("\n\\g<0>", raw_html or ""), **_ARTICLE_RULES)
    return bleach.clean(
        raw_html or "",
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        protocols=ALLOWED_PROTOCOLS,
        strip=True,
    )


def clean_inline(text):
    """bleach.clean(text, strip=True): plain text, or text with a few inline
    tags, made safe for putting inside a <p>."""
    if nh3 is not None:
        return nh3.clean(text or "", **_INLINE_RULES)
    return bleach.clean(text or "", strip=True)


def clean_html(raw_html):
    """Template-ready sanitized HTML."""
    return Markup(sanitize_html(raw_html))


def plain_text_br(text):
    """Escape ALL markup in plain text (LLM summaries) and keep line breaks.
    No stored summary or report contains HTML (checked 2026-10-04), so this
    changes nothing visible while making injected markup inert."""
    if not text:
        return Markup("")
    return Markup("<br>").join(escape(text).split("\n"))


_TAG_RE = re.compile(r"<[^<>]+>")


def strip_title_tags(text):
    """Remove embedded markup from a title/headline (some outlets, e.g.
    National Review's culture pieces, put <i>/<em>/<font> tags straight in
    their RSS <title>). Titles are always rendered as plain text (story
    cards, "In Brief", <title>/OG tags), never through clean_html, so a
    literal tag leaks onto the page as text instead of rendering.

    Tags are deleted outright, not replaced with a space -- titles has them
    sitting flush against a word with no whitespace of their own
    ("<i>Re</i>fund"), so inserting a space produces "Re fund". Any
    whitespace the title actually needs survives around the tags in the
    source text; this only removes the tags.
    """
    if not text:
        return text
    text = _TAG_RE.sub("", text)
    text = (text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                .replace("&nbsp;", " ").replace("&quot;", '"').replace("&#39;", "'"))
    return re.sub(r"\s+", " ", text).strip()
