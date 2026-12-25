# news_fetcher/paste_cleanup.py
"""
Page clutter and bylines in article text copied from a browser.

Copying a page also picks up its ad labels, newsletter boxes, share buttons
and photo captions. tidy_paste() leaves those lines out and reads who wrote
the article, from its "By ..." line or from the credits wire services put at
the end ("Reporting by ...; Writing by ...; Editing by ..."). Rules only, on
whole short lines, so a sentence of the article is not cut because it mentions
an advertisement. Pure functions: nothing here fetches or writes.
"""

import re

from news_fetcher.bylines import _TRAILING_OUTLETS, _join_names, clean_byline

MAX_CLUTTER_CHARS = 300

# Whole lines, compared without surrounding punctuation.
_CLUTTER_LINE = re.compile(r"""
    (?:skip\s+)?advert(?:isement|ising)s?(?:\W+scroll\ to\ continue)?
  | (?:story|article)\s+continues\s+(?:below|after)(?:\s+(?:this\s+)?advertisement)?
  | scroll\ (?:down\ )?to\ continue | sponsored(?:\ content)?
  | (?:sign\ up|subscribe|register)(?:\ (?:here|now|today|for\ free))? | log\ in | sign\ in
  | (?:share|save|print|e-?mail|gift)(?:\ (?:this|full))?(?:\ (?:article|story|page))?
  | copy\ link | facebook | twitter | whatsapp | linkedin | reddit | (?:\d+\ )?comments? | add\ a\ comment
  | listen(?:\ to\ (?:this\ )?(?:article|story))?(?:\W+\d+\ min(?:ute)?s?)?
  | \d+\W?min(?:ute)?s?\ (?:read|listen)
  | (?:read\ (?:more|next)|also\ read|related(?:\ (?:articles?|stories|topics|content))?)(?::.*)?
  | recommended(?:\ (?:stories|for\ you))? | more\ on\ this\ story
  | purchase\ licensing\ rights.* | our\ standards:.* | suggested\ topics:.*
  | item\ \d+\ of\ \d+.*
""", re.I | re.X)
# A bare date stays: timelines use them as headings.
_DATE_LINE = re.compile(
    r"(?:(?:published|updated|last\ updated)\b.*\d.*"
    r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s\d{1,2},?\s\d{4}\b.*\d:\d\d.*)", re.I)
_NEWSLETTER = re.compile(r"\bnewsletters?\b", re.I)
_NEWSLETTER_PITCH = re.compile(
    r"\bsign up\b|\bsubscribe\b|\bnews you need\b|\binbox\b|\bstart your day\b|\bdelivered to you\b", re.I)
_PHOTO_CREDIT = re.compile(r"REUTERS/[A-Z]|\bAP Photo/|\bGetty Images\W*$|/Getty Images|/AFP\W*$")
_LINK_NOTE = re.compile(r"\s*,?\s*\(?\bopens (?:in (?:a )?)?new (?:tab|window)\)?", re.I)

_SENTENCE_END = (".", "!", "?", '."', '.”', '?"', '?”', '!"', '!”', '"', "”")

_CREDIT_LINE = re.compile(r"\(?(?:additional\s+)?report[a-z]{2,4}(?:\s+and\s+writing)?\s+by\s", re.I)
# "Reporting" loosely, for the typo in a real one ("Reportibg by").
_CREDIT_ROLE = re.compile(
    r"\b(additional\s+|further\s+)?(report[a-z]{2,4}|writing|written|editing|compiled|polling|graphics)"
    r"(?:\s+and\s+[a-z]+)?\s+by\s+", re.I)
# "... in LondonAdditional reporting by": the break between them got lost.
_LOST_BREAK = re.compile(r"(?<=[a-z])(?=(?:Additional|Further|Reporting|Writing|Editing)\b)")
_BY_LINE = re.compile(r"by(?:\s*:|\s)\s*(\S.*)", re.I)
_NAME_SPLIT = re.compile(r"\s*[,;|·]\s*(?:and\s+)?|\s+and\s+|\s+&\s+")
_PARTICLES = {"de", "da", "del", "della", "der", "di", "du", "la", "le", "van", "von", "bin", "al", "el", "ten"}
_NOT_NAMES = {"newsroom", "newsrooms", "bureau", "bureaus", "desk", "staff", "team", "teams", "agencies", "agency",
              "editors", "reporters", "correspondents", "news", "the", "press"}
_ROLE_END = re.compile(r"\b(?:contributor|correspondent|reporter|writer|editor|columnist|producer|analyst)s?$", re.I)
BYLINE_WITHIN_LINES = 15


def _is_clutter(line):
    if len(line) > MAX_CLUTTER_CHARS:
        return False
    bare = line.strip(" .,:;|·•*-–—>›→[]()")
    if not bare:
        return False
    if _CLUTTER_LINE.fullmatch(bare) or _PHOTO_CREDIT.search(line):
        return True
    if len(line) <= 90 and not line.endswith(".") and _DATE_LINE.fullmatch(bare):
        return True
    return bool(_NEWSLETTER.search(line) and _NEWSLETTER_PITCH.search(line))


def _is_stuck_caption(lines):
    """A photo's caption copied right under a finished paragraph, with no blank
    line between: one line, no full stop. Two or more could be a list."""
    if len(lines) != 2:
        return False
    paragraph, caption = lines
    return (len(paragraph) >= 80 and paragraph.endswith(_SENTENCE_END) and len(caption) <= MAX_CLUTTER_CHARS
            and len(caption.split()) >= 6 and not caption.isupper()
            and caption[-1].isalnum() and not _CREDIT_LINE.match(caption))


def _is_person(name):
    words = name.split()
    if not 2 <= len(words) <= 5 or any(w.lower().strip(".") in _NOT_NAMES for w in words):
        return False
    return (words[0][0].isupper() and words[-1][0].isupper()
            and all(w[0].isupper() or w.lower() in _PARTICLES for w in words)
            and not any(ch.isdigit() for ch in name))


def _names(text):
    """Names in "Jane Doe in New York, John Roe and Ann Poe", places dropped."""
    parts = [re.sub(r"\s+in\s+\S.*$", "", part).strip(" .()") for part in _NAME_SPLIT.split(text)]
    return [part for part in parts if part and _is_person(part)]


def _byline_from_credits(line):
    """The reporters, else whoever wrote it up. Not editors or helpers."""
    line = _LOST_BREAK.sub("; ", line)
    roles = list(_CREDIT_ROLE.finditer(line))
    reporters, writers = [], []
    for role, following in zip(roles, roles[1:] + [None]):
        names = _names(line[role.end():following.start() if following else len(line)])
        if role.group(1):
            continue
        kind = role.group(2).lower()
        if kind.startswith("report"):
            reporters += names
        elif kind.startswith("writ"):
            writers += names
    return reporters or writers


def _byline_from_top(text):
    """Names in a "By ..." line, or [] unless all of it reads as names."""
    parts = [re.sub(r"\s+in\s+[A-Z].*$", "", p).strip(" .") for p in _NAME_SPLIT.split(text)]
    parts = [p for p in parts if p and p.lower() not in _TRAILING_OUTLETS and not _ROLE_END.search(p)]
    return parts if parts and all(_is_person(p) for p in parts) else []


def _take_top_byline(lines):
    """(names, positions of the lines that held them)."""
    filled = [i for i, line in enumerate(lines) if line][:BYLINE_WITHIN_LINES]
    for n, i in enumerate(filled):
        line = lines[i]
        if len(line) > 150:
            continue
        match = _BY_LINE.fullmatch(line)
        if match:
            names = _byline_from_top(match.group(1))
            if names:
                return names, {i}
        elif line.lower().rstrip(":") == "by":
            # Each name is a link on many pages and lands on its own line.
            names, used = [], {i}
            for j in filled[n + 1:]:
                if lines[j].lower() in ("and", ",", "&"):
                    used.add(j)
                    continue
                found = _byline_from_top(re.sub(r"^and\s+", "", lines[j])) if len(lines[j]) <= 150 else []
                if not found or (names and lines[j - 1].lower() not in ("and", ",", "&")
                                 and not lines[j].lower().startswith("and ")):
                    break
                names += found
                used.add(j)
            if names:
                return names, used
    return [], set()


def _byline(names, source_name):
    names = list(dict.fromkeys(names))
    if not names:
        return None
    # clean_byline shortens a long list to "A, B and others".
    return clean_byline(_join_names(names) if len(names) <= 3 else ", ".join(names), source_name)


def tidy_paste(text, source_name=None):
    """(text without the clutter, byline or None, the lines left out).
    `text` has been through pasted_text.clean_paste()."""
    removed = []
    lines = []
    for line in text.split("\n"):
        line = _LINK_NOTE.sub("", line)
        if _is_clutter(line):
            removed.append(line)
        else:
            lines.append(line)

    names, used = _take_top_byline(lines)
    lines = [line for i, line in enumerate(lines) if i not in used]

    # The credits close a wire article; what follows is the page's footer.
    size = sum(map(len, lines))
    before = 0
    for i, line in enumerate(lines):
        if before >= size * 0.5 and _CREDIT_LINE.match(line):
            names = names or _byline_from_credits(line)
            if re.search(r"\bediting\s+by\s", line, re.I):
                removed += [rest for rest in lines[i + 1:] if rest]
                lines = lines[:i + 1]
            break
        before += len(line)

    blocks = "\n".join(lines).split("\n\n")
    if len(blocks) > 1:
        for n, block in enumerate(blocks):
            block_lines = [line for line in block.split("\n") if line]
            if _is_stuck_caption(block_lines):
                removed.append(block_lines[1])
                blocks[n] = block_lines[0]
    tidy = re.sub(r"\n{3,}", "\n\n", "\n\n".join(blocks)).strip()
    return tidy, _byline(names, source_name), removed
