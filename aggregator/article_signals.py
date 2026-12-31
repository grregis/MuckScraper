import re
from urllib.parse import urlparse


ROUNDUP_TITLE_PATTERNS = (
    re.compile(r"^\d{1,2}/\d{1,2}(?:/\d{2,4})?:"),
    re.compile(r"\b(?:morning|afternoon|evening|night)\s+(?:rundown|roundup|briefing)\b", re.IGNORECASE),
    re.compile(r"\b(?:daily|news)\s+(?:rundown|roundup|briefing)\b", re.IGNORECASE),
    re.compile(r"\btop stories\b", re.IGNORECASE),
    re.compile(r"\bwhat to know\b", re.IGNORECASE),
    # TV-listings pieces ("Sunday shows preview: X; Y; Z"). They arrive as
    # ~350-char stubs that name several unrelated stories at once, so the
    # grouper attaches them to whichever one they lead with and the headline
    # generator then writes the story up from the listing rather than from the
    # reporting. Cost a rank-7 headline in the 2026-08-09 morning edition.
    re.compile(r"\b(?:sunday|weekend)\s+shows?\s+preview\b", re.IGNORECASE),
    # Toronto Sun's daily digest ("News of the day: X, and more"). It names
    # several unrelated stories and was grouped into a one-outlet pair that
    # reached the 2026-10-06 evening edition (78604).
    re.compile(r"^\s*news of the day\s*:", re.IGNORECASE),
)

ROUNDUP_URL_HINTS = (
    "morning-rundown",
    "evening-rundown",
    "nightly-rundown",
    "roundup",
    "briefing",
    "top-stories",
)

# NPR's daily "Up First" newsletter ("Trump vetoes Epstein bill. And, SCOTUS
# to hear ... Carroll's case"): two or three unrelated stories per item, so it
# joins one and then links others to it (2026-12-20 review: Carroll matched
# the Epstein override, Mangione landed in it; 165 in the database by then).
# Matched on the slug's start, on npr.org only: NPR misspells "newsletter" in
# some slugs ("up-first-newsltter-"), and other outlets' "picks-up-first-win"
# slugs are news.
NPR_UP_FIRST_SLUG = re.compile(r"/up-first-[a-z0-9-]*$")
# NPR sometimes leaves "up-first" out of the slug (2026-12-21), so the
# newsletter's headline form counts too, on npr.org only: a sentence, then
# "And, <second story>". The comma is needed: "... oil changes pricier. And a
# deal won't solve it" is a news story. Checked against all 158 newsletters
# removed on 2026-12-20 (all match) and 3,452 other NPR articles (none do).
NPR_UP_FIRST_TITLE = re.compile(r"[.?!]['\u2019\u201d\"]? And, ")

LOW_VALUE_URL_HINTS = (
    "/video/",
    "/videos/",
    "/watch/",
    "/live/",
    "/live-updates/",
    "/liveblog/",
    "/podcast/",
    "/podcasts/",
    "/audio/",
    "/listen/",
    "/photos/",
    "/photo/",
    "/gallery/",
    "/galleries/",
    "/sounds/",
    "/iplayer/",
    "/newsletters/",
    "/newsletter/",
    "/briefings/",
    "/opinion/letters/",
    # Dedicated betting sections. Unlike the tipster sites this path is a
    # reliable signal: all 142 articles under it in the database are odds,
    # picks, or sportsbook promo-code spam ("bet365 bonus code: Bet $10, get
    # $200"), which BETTING_TITLE_PATTERNS does not match. 129 of the 142 are
    # New York Post, which files them consistently under /betting/.
    "/betting/",
    # Fox News files the same sportsbook promo-code spam under
    # /outkick-betting/, which "/betting/" does not match. All 124 in the DB
    # (2026-10-03) are promos, sportsbook guides or betting previews; five had
    # reached published editions, one at rank 4.
    "/outkick-betting/",
)

# Sports-betting tipster content: odds, picks, parlays, prop bets. It is not
# news, but it arrives through ordinary sports feeds and has reached published
# editions (2026-08-08 evening, rank 8).
#
# Deliberately multi-word phrases only. Single words are unusable here --
# the title_keyword ingestion blocks do bare substring matching, so "picks" would kill
# "Trump picks Supreme Court nominee" and "odds" would kill "odds of a
# recession". These patterns were checked against every matching article in the
# database (203 across 20 outlets) with no false positives.
#
# URL paths are no help for this: dedicated tipster sites file under generic
# /mlb/ and /nba/ paths, and mainstream outlets scatter betting content across
# /sports/, /story/ and section paths rather than a consistent /betting/ prefix.
BETTING_TITLE_PATTERNS = (
    re.compile(r"\bbest bets\b", re.IGNORECASE),
    re.compile(r"\bpicks and predictions\b", re.IGNORECASE),
    re.compile(r"\bpredictions?,?\s+odds\b", re.IGNORECASE),
    re.compile(r"\bodds,?\s+picks\b", re.IGNORECASE),
    re.compile(r"\bparlay\b", re.IGNORECASE),
    re.compile(r"\bmoneyline\b", re.IGNORECASE),
    # NB: "against the spread" is deliberately NOT here. It is a real betting
    # term, but it matched 0 of 70,555 articles (so adds no recall) while
    # "against the spread of a virus / of misinformation" is ordinary news
    # phrasing -- pure downside.
    re.compile(r"\bbetting (?:odds|preview|splits|guide|lines)\b", re.IGNORECASE),
    re.compile(r"\bexpert picks\b", re.IGNORECASE),
    re.compile(r"\bdfs lineup\b", re.IGNORECASE),
    re.compile(r"\bprop bets?\b", re.IGNORECASE),
    # Sportsbook affiliate promos ("Promo Code FOXNEWS350: Bet $20, Get $350",
    # "bet365 bonus code: ..."). All 181 titles in the DB matching this were
    # promos (2026-10-03); a backstop for outlets that move the URL section.
    re.compile(r"\b(?:promo|bonus) code\b", re.IGNORECASE),
    # "College football odds, predictions: ..." (CBS Sports' weekly picks
    # column; reached the 10-08 morning fetch). The "predictions, odds" order
    # above missed it. All 9 stored titles were picks columns (2026-10-08).
    re.compile(r"\bodds,?\s+(?:and\s+)?predictions?\b", re.IGNORECASE),
    # Fantasy sports advice (waiver pickups, start/sit, rankings). Same family
    # as the tipster content, and a four-outlet waiver-wire story reached rank
    # 15 of the 10-08 morning edition. Matched on the title phrase, NOT on a
    # /fantasy/ URL: NBC Sports files ordinary player news ("Colts and Taylor
    # agree on two-year extension") under /fantasy/. Bare "waiver wire" is out
    # too: team blogs run "practice squad and waiver wire tracker" news. The
    # 295 stored "fantasy <sport>" titles were all fantasy content (a few
    # features about fantasy football itself, no hard news).
    re.compile(r"\bfantasy (?:football|baseball|basketball|hockey|golf|nascar|waiver wire)\b", re.IGNORECASE),
    re.compile(r"\bstart ['\u2019]?em,? sit ['\u2019]?em\b", re.IGNORECASE),
    re.compile(r"\bfaab\b", re.IGNORECASE),
)

# Prediction-market and gambling filler: "Kalshi odds" and "Polymarket traders
# say" pieces that restate a market's prices as news, sportsbook and casino
# affiliate promos, and sweepstakes-casino roundups. Same rule as the tipster
# patterns above: phrases, never a bare brand, so reporting *about* the
# companies ("Kalshi sues Nevada regulators", "CFTC approves Polymarket's
# return") still passes. Not checked against a stored corpus; the ingestion
# blocks page can add a bare "kalshi" title block if this is too narrow.
PREDICTION_MARKETS = r"(?:kalshi|polymarket|prizepicks|predictit)"
SPORTSBOOKS = (r"(?:draftkings|fanduel|betmgm|bet365|caesars sportsbook|fanatics sportsbook"
               r"|espn bet|hard rock bet|underdog fantasy|betrivers|bally bet)")
GAMBLING_TITLE_PATTERNS = (
    # "Kalshi odds for the Fed", "Kalshi bettors...", "Kalshi forecasts...",
    # "Kalshi market shows...". The brand followed by users, traders, predict(s)
    # or prediction is left out on purpose: news uses those too ("Kalshi Users
    # Under 21 Lost $8.9 Million", "How well did Kalshi predict the midterms?").
    re.compile(
        rf"\b{PREDICTION_MARKETS}(?:['\u2019]s)?\s+(?:odds|bettors?|forecasts?"
        r"|markets?\s+(?:says?|shows?|gives?|puts?|sees?|predicts?))\b",
        re.IGNORECASE,
    ),
    # "Kalshi traders see high odds that...", "Polymarket users put the chance
    # at 60%": traders or users only count when the title goes on to quote odds.
    re.compile(
        rf"\b{PREDICTION_MARKETS}(?:['\u2019]s)?\s+(?:traders?|users?|bettors?)\s+"
        r"(?:see|give|put|expect|price|bet on)\b[^.?!]{0,40}\b(?:odds|chances?|probability)\b",
        re.IGNORECASE,
    ),
    # "...odds on Kalshi", "...according to Polymarket", "bettors on Kalshi"
    re.compile(
        rf"\b(?:odds|bettors|traders|bets|chances?)\s+(?:on|from|at|via|per)\s+{PREDICTION_MARKETS}\b"
        rf"|\baccording to {PREDICTION_MARKETS}\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bprediction markets?\s+(?:odds|bettors|traders|says?|shows?|gives?|puts?|predicts?|favou?rs?)\b",
               re.IGNORECASE),
    # Affiliate promos that skip the words "promo code": "DraftKings promo:
    # bet $5, get $200", "Kalshi referral bonus".
    re.compile(rf"\b(?:{PREDICTION_MARKETS}|{SPORTSBOOKS})\s+(?:promo(?:tion)?s?|bonus|referral|offer|sign[- ]?up)\b",
               re.IGNORECASE),
    re.compile(r"\breferral code\b", re.IGNORECASE),
    re.compile(r"\bsign[- ]?up bonus\b", re.IGNORECASE),
    # Casino affiliate pages. "Online casino" alone is news phrasing
    # (legalization bills), so only the shopping forms are here.
    re.compile(r"\bsweepstakes casinos?\b", re.IGNORECASE),
    re.compile(r"\b(?:best|top)\s+(?:\d+\s+)?(?:online |real[- ]money |crypto |bitcoin |new )?"
               r"(?:casinos|sportsbooks|betting (?:sites|apps))\b", re.IGNORECASE),
    re.compile(r"\bno[- ]deposit bonus\b", re.IGNORECASE),
    re.compile(r"\bfree spins\b", re.IGNORECASE),
    re.compile(r"\b(?:casino|sportsbook) (?:bonus|promos?|review)\b", re.IGNORECASE),
)

# Syndicated personal-advice columns. Not news, but they arrive through ordinary
# outlet feeds and have reached published editions (2026-08-09 morning, rank 18,
# a Dear Abby about a houseguest's hygiene).
#
# Matching is anchored to the column's name followed by a colon, because that
# colon is what separates the column from *coverage of* the column. Every one of
# the 82 in the database opens that way -- 78 as "Dear Abby:", the rest as
# "Miss Manners:" / "Asking Eric:" -- except one, and that one is why the anchor
# matters: Toronto Sun's "Dear Abby, you will be missed" is a news story about
# the columnist, and a looser pattern would drop it.
#
# The optional "Column | " prefix is The Washington Post's, which files advice
# under "Column | Asking Eric: ...".
#
# Every name here is a distinctive column brand. "Ask a Manager" was considered
# and deliberately left out: it matches nothing in the corpus (so adds no
# recall) while "Ask a manager: ..." is a phrasing ordinary business or sports
# copy could use. Same reasoning that kept "against the spread" out of
# BETTING_TITLE_PATTERNS -- no upside, real downside.
ADVICE_COLUMN_TITLE_PATTERNS = (
    re.compile(
        r"^\s*(?:column\s*\|\s*)?"
        r"(?:dear abby|dear annie|dear prudence|dear heloise|dear eric|dear therapist"
        r"|asking eric|ask amy|ask ellie|miss manners|carolyn hax"
        r"|annie's mailbox)\s*:",
        re.IGNORECASE,
    ),
)

LOW_VALUE_TITLE_PATTERNS = (
    re.compile(r"^\s*(?:watch|video|listen)\s*:", re.IGNORECASE),
    re.compile(r"\bletters?\s+to\s+the\s+editor\b", re.IGNORECASE),
    re.compile(r"\blive updates?\b", re.IGNORECASE),
    re.compile(r"\bphoto(?:s| gallery)?\b", re.IGNORECASE),
    re.compile(r"\bgallery\b", re.IGNORECASE),
    re.compile(r"\bnewsletter\b", re.IGNORECASE),
    # Show/interview transcripts (2026-10-06). CBS posts a transcript next to
    # its write-up of every 60 Minutes / Face the Nation segment, so one
    # interview became a two-article "multi-source" story (77726, 77725 and
    # 77727 took three slots of the 10-05 morning edition). The write-up is
    # kept; only the raw transcript is dropped. Anchored to the start of the
    # title on purpose: "Transcript shows campus police's interview..." and
    # "...releases transcript of Bondi interview" are news and must pass.
    # Checked against all 136 stored titles containing "transcript".
    re.compile(r"^\s*(?:60 minutes\s+|video\s*\+\s*)?(?:full\s+)?transcripts?\s*:", re.IGNORECASE),
    re.compile(r"^\s*(?:read\s+(?:the\s+)?|a\s+)?(?:full\s+)?(?:episode\s+)?transcripts?\s+(?:of|from)\b", re.IGNORECASE),
    re.compile(r"^\s*read\s+the\s+(?:full\s+)?transcript\s*:", re.IGNORECASE),
    re.compile(r"\b(?:earnings call|show)\s+transcripts?\b", re.IGNORECASE),
)

# Opinion/editorial content: op-eds, columns, editorial-board pieces. Not
# reporting, but it arrives through ordinary outlet feeds and reaches grouping
# (2026-09-10: two Fox News opinion pieces on the same Iran story got pulled
# into unrelated "news" stories by grouping review, and a reader flagged
# opinion/promo content showing up generally).
#
# URL paths verified against the full corpus (2,902 + 194 + 74 + 2 = 3,172
# articles) before adding: /opinion/ is 99%+ five outlets (The Hill, NY Post,
# Fox News, National Post, Toronto Sun), /opinions/ is 100% Al Jazeera,
# /editorials/ is 100% Toronto Sun, /commentisfree/ is The Guardian's opinion
# section. No false positives found across any of these -- every sampled
# title was a genuine column/op-ed/editorial. /op-eds/ is the Washington
# Examiner's opinion section (2026-11-02): 84 columns had been stored as news
# since June and one ran as an edition story; it is the only outlet in the
# corpus with that path.
OPINION_URL_HINTS = (
    "/opinion/",
    "/opinions/",
    "/editorials/",
    "/commentisfree/",
    "/op-eds/",
    # Reuters "COMMENTARY:" columns (Reuters Open Interest, Morning Bid,
    # Trading Day) and CNA's: every /commentary/ URL stored up to 2026-12-17
    # was a column or a year-end round-up. One became an edition's #3
    # headline (111689, ed. 855).
    "/commentary/",
)

# Host + path prefixes refused outright: not news and not Op/Ed either.
# Seeking Alpha: /article/ is contributor stock-pick commentary ("Why I Am
# Buying REITs Hand Over Fist", "Micron: The Market Is In Disbelief"); its
# reporting is under /news/ and is kept. Kept as Op/Ed for a day, then dropped
# from it too (Regis, 2026-10-09): stock tips, not op-eds.
LOW_VALUE_URL_PREFIXES = (
    "seekingalpha.com/article/",
    # AP section index pages ("MLB | Latest News, Stats, and Scores"), which its
    # Google News feed lists alongside articles (2026-10-16).
    "apnews.com/hub/",
    # CNN Underscored: shopping reviews with affiliate links, not news (Regis,
    # 2026-10-21). Its pages also answer 403, and one 403 put all of cnn.com
    # on a 6-hour scrape hold.
    "cnn.com/cnn-underscored/",
    "edition.cnn.com/cnn-underscored/",
)

# Host + path prefixes for outlets that are opinion throughout. National
# Review is an opinion magazine and its URLs carry no /opinion/ (all 799 stored
# rows were /2026/...): 243 pieces and 42 edition slots in 30 days as news
# before this (Regis, 2026-10-09).
OPINION_URL_PREFIXES = (
    "nationalreview.com/",
)

# Op/Ed feeds whose outlet keeps every column under one path. The NYT Opinion
# feed also carries some news reports (/us/elections/..., /us/...-takeaways),
# and the op_ed bucket stores every entry as opinion, so one reached a
# published Opinion page as a "column" (2026-10-17, Regis). An entry from
# these hosts outside the path is not stored. WaPo's /opinions/ is here for
# its Google News fallback feed.
OPED_FEED_SECTION_PATHS = {
    "nytimes.com": "/opinion/",
    "washingtonpost.com": "/opinions/",
}

# Editorial cartoons (2026-10-09). Checked against every stored title/URL
# containing "cartoon": 73 opinion rows (Toronto Sun /opinion/cartoons/, WaPo
# "matt-davies-cartoon-...") and ~30 news rows (Economist "Cartoon: ...",
# Politico /cartoons/, Daily Kos /cartoon/, Fox "Sports cartoons of the day").
# Deliberately NOT a bare "cartoon" substring: news about cartoons stays
# ("Toronto Sun political cartoonist Andy Donato passes away", "Hastie accepts
# apology over 'traitor' cartoon", "...freckle-faced-cartoon-character").
CARTOON_TITLE_PATTERNS = (
    re.compile(r"^\s*cartoons?\s*(?::|by\b)", re.IGNORECASE),
    re.compile(r"\b(?:editorial|political|sports) cartoons?\b", re.IGNORECASE),
    re.compile(r"\bcartoons? of the (?:day|week)\b", re.IGNORECASE),
    re.compile(r"^\s*the weekly cartoon\s*$", re.IGNORECASE),
    # "Steve Nease cartoon, Sept. 10, 2026"
    re.compile(r"\bcartoons?,\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d", re.IGNORECASE),
)
CARTOON_URL_SEGMENTS = ("/cartoons/", "/cartoon/")
# "<first>-<last>-cartoon-..." slugs, only under an opinion path (WaPo).
CARTOONIST_SLUG = re.compile(r"^[a-z]+-[a-z]+-cartoons?(?:-|$)")

# Title-prefix signal, verified separately against 39 "Opinion:" and 75
# "Editorial:" matches with zero false positives. Needed alongside the URL
# check because some outlets (NPR) don't use a dedicated opinion URL path at
# all, and others (Fox News' Outkick vertical) fold "opinion-" into a slug
# rather than a path segment.
OPINION_TITLE_PATTERNS = (
    # "Commentary:" added 2026-12-17: Reuters files some of its columns under
    # /legal/ ("COMMENTARY: Weil collapse shows the fragility...").
    re.compile(r"^\s*(?:opinion|editorial|commentary)\s*[:|]", re.IGNORECASE),
)

# Columnists whose outlet marks a column only by putting the writer's name in
# front of the title, under an ordinary news URL. Breitbart files John Nolte's
# columns under /politics/, /the-media/... as "Nolte: ..." (25 stored as news by
# 2026-10-30; two were in an edition story). Matched per host because most
# "Name:" title prefixes are quote attributions ("Vance: ...", "Maher: ..."),
# which are news, and another outlet's "Nolte:" may be a quote from Nick Nolte.
OPINION_COLUMNIST_TITLE_PREFIXES = {
    "breitbart.com": ("nolte",),
}

# Shopping/affiliate content: product roundups, deal roundups, "shop this
# sale" pieces. Not news, and it is explicitly promotional (affiliate-linked
# product recommendations), which is what a reader flagged 2026-09-10.
#
# Deliberately excludes wsj.com: WSJ files real M&A reporting under
# /business/deals/ ("EverBank to Combine With WaFd to Create $75 Billion
# Bank"), a completely different sense of "deals" than the shopping one.
# Verified every other outlet under /deals/ (Fox News, CNN Underscored,
# Yahoo, CNET, etc.) is genuinely affiliate/shopping content with no similar
# collision.
PROMOTIONAL_URL_HINTS = (
    "/shopping/",
    "/deals/",
)
PROMOTIONAL_URL_HINT_EXCLUDED_DOMAINS = ("wsj.com",)


def is_roundup_article(title=None, url=None):
    normalized_title = (title or "").strip()
    if any(pattern.search(normalized_title) for pattern in ROUNDUP_TITLE_PATTERNS):
        return True

    parsed = urlparse(url or "")
    parsed_path = parsed.path.lower()
    host = (parsed.hostname or "").lower()
    if host == "npr.org" or host.endswith(".npr.org"):
        if NPR_UP_FIRST_SLUG.search(parsed_path.rstrip("/")) or NPR_UP_FIRST_TITLE.search(normalized_title):
            return True
    return any(hint in parsed_path for hint in ROUNDUP_URL_HINTS)


# Minimum characters of scraped body text for an article to count as its
# outlet's independent corroboration of a story.
#
# Below this an article is almost always a blocked paywall (stored with 0
# chars) or an RSS snippet -- it carries the outlet's name but none of its
# reporting, so counting it inflates "N outlets reported this". In one sampled
# edition, 8 of 18 stories advertised multiple outlets while having only a
# single source above the floor; one showed three outlets for a story only one
# outlet had actually written up (17,114 chars vs 279 vs 138).
#
# This gates *corroboration counting only*. Articles below the floor are still
# stored, still displayed, and still link out to their source.
INDEPENDENT_CONTENT_FLOOR = 300


def is_independent_source(article):
    """Whether an article carries enough scraped content to count as its
    outlet's independent corroboration of a story."""
    return len(article.content or "") >= INDEPENDENT_CONTENT_FLOOR


def bias_bucket_for_score(score):
    if score is None:
        return "unrated"
    if score <= 1.5:
        return "left"
    if score <= 2.5:
        return "lean_left"
    if score <= 3.5:
        return "center"
    if score <= 4.5:
        return "lean_right"
    return "right"


def is_betting_article(title=None):
    """Sports-betting tipster content (odds/picks/parlays) and prediction-market
    or gambling filler, which is not news."""
    normalized_title = (title or "").strip()
    return any(pattern.search(normalized_title)
               for pattern in BETTING_TITLE_PATTERNS + GAMBLING_TITLE_PATTERNS)


def is_advice_column(title=None):
    """Syndicated personal-advice columns (Dear Abby, Miss Manners), not news."""
    normalized_title = (title or "").strip()
    return any(pattern.search(normalized_title) for pattern in ADVICE_COLUMN_TITLE_PATTERNS)


def is_cartoon(title=None, url=None):
    """Editorial/political cartoons: an image with a title, not reporting, and
    not something to republish (Regis, 2026-10-09)."""
    normalized_title = (title or "").strip()
    if any(pattern.search(normalized_title) for pattern in CARTOON_TITLE_PATTERNS):
        return True
    path = urlparse(url or "").path.lower()
    if any(segment in path for segment in CARTOON_URL_SEGMENTS):
        return True
    slug = path.rstrip("/").rsplit("/", 1)[-1]
    if slug.startswith(("cartoon-", "cartoons-")):
        return True
    return any(hint in path for hint in OPINION_URL_HINTS) and bool(CARTOONIST_SLUG.match(slug))


def _has_columnist_prefix(title, host):
    prefix, colon, _ = title.partition(":")
    if not colon:
        return False
    prefix = prefix.strip().lower()
    for domain, names in OPINION_COLUMNIST_TITLE_PREFIXES.items():
        if (host == domain or host.endswith("." + domain)) and prefix in names:
            return True
    return False


def is_opinion_article(title=None, url=None):
    """Op-eds, columns, and editorial-board pieces -- not reporting."""
    normalized_title = (title or "").strip()
    if any(pattern.search(normalized_title) for pattern in OPINION_TITLE_PATTERNS):
        return True

    parsed = urlparse(url or "")
    host = parsed.netloc.lower().removeprefix("www.")
    if _has_columnist_prefix(normalized_title, host):
        return True
    parsed_path = parsed.path.lower()
    if any(hint in parsed_path for hint in OPINION_URL_HINTS):
        return True
    host_path = host + parsed_path
    return any(host_path.startswith(prefix) for prefix in OPINION_URL_PREFIXES)


# Video/audio versions of a column. Op/Ed feeds skip the news low-value checks
# (an opinion URL returns "opinion" before they run), so the NYT Opinion feed's
# /video/opinion/... copy of a column was stored as a second column (31 rows,
# one story listing the same column twice; 2026-10-18). Narrower than
# LOW_VALUE_URL_HINTS on purpose: letters pages are kept as Op/Ed.
OPED_MEDIA_URL_HINTS = ("/video/", "/videos/", "/watch/", "/audio/", "/podcast/", "/podcasts/", "/listen/")


def is_media_oped(url=None):
    """True for an Op/Ed feed entry that is a video, audio or podcast page."""
    path = urlparse(url or "").path.lower()
    return any(hint in path for hint in OPED_MEDIA_URL_HINTS)


def is_off_section_oped(url=None):
    """True for an Op/Ed feed entry outside its outlet's opinion path."""
    parsed = urlparse(url or "")
    host = parsed.netloc.lower().removeprefix("www.")
    for domain, section in OPED_FEED_SECTION_PATHS.items():
        if host == domain or host.endswith("." + domain):
            return section not in parsed.path.lower()
    return False


def is_promotional_article(title=None, url=None):
    """Shopping/affiliate content (deal roundups, product picks), not news."""
    parsed = urlparse(url or "")
    netloc = parsed.netloc.lower()
    if any(domain in netloc for domain in PROMOTIONAL_URL_HINT_EXCLUDED_DOMAINS):
        return False

    parsed_path = parsed.path.lower()
    return any(hint in parsed_path for hint in PROMOTIONAL_URL_HINTS)


def low_value_article_reason(title=None, url=None):
    if is_roundup_article(title, url):
        return "roundup"

    if is_betting_article(title):
        return "betting"

    if is_advice_column(title):
        return "advice_column"

    if is_cartoon(title, url):
        return "cartoon"

    parsed = urlparse(url or "")
    host_path = parsed.netloc.lower().removeprefix("www.") + parsed.path.lower()
    if any(host_path.startswith(prefix) for prefix in LOW_VALUE_URL_PREFIXES):
        return "low_value_url"

    if is_opinion_article(title, url):
        return "opinion"

    if is_promotional_article(title, url):
        return "promotional"

    normalized_title = (title or "").strip()
    if any(pattern.search(normalized_title) for pattern in LOW_VALUE_TITLE_PATTERNS):
        return "low_value_title"

    parsed = urlparse(url or "")
    parsed_path = parsed.path.lower()

    # A bare site root (e.g. a Google News proxy feed emitting the publisher's
    # homepage as an item) is not an article.
    if parsed.netloc and parsed_path in ("", "/"):
        return "low_value_url"

    if any(hint in parsed_path for hint in LOW_VALUE_URL_HINTS):
        return "low_value_url"

    if parsed_path.endswith((".m3u8", ".mp4", ".m4v", ".mov", ".webm")):
        return "video_asset"

    return None
