# muckscraperHeadlinesGoogleNEW/news_fetcher/scraper.py
# news_fetcher/scraper.py

import requests
from bs4 import BeautifulSoup
import os
import logging
from difflib import SequenceMatcher
import re
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlparse, urlunparse, parse_qsl, urlencode
logger = logging.getLogger(__name__)

HEADERS_DEFAULT = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

# The allowlist lives in aggregator/html_safety.py so the templates filter
# with exactly the same rules at render time.
from aggregator.html_safety import ALLOWED_ATTRIBUTES, ALLOWED_TAGS, clean_inline, sanitize_html  # noqa: E402,F401
from news_fetcher.bylines import author_from_html, jsonld_items  # noqa: E402

# No crawler user agent and no headless browser for paywalled sites (Regis,
# 2026-10-21). Posing as Googlebot is how 12ft.io got past paywalls before
# publishers had it taken down; MuckScraper reads what an ordinary browser can
# read, and a paywalled article stays headline-only. The Playwright path for
# NYT/WSJ/WaPo/FT/Bloomberg hadn't succeeded once in 30 days anyway.

VARIANT_RETRY_403_DOMAINS = [
    "thehill.com",
]

# Sites to skip entirely
SKIP_DOMAINS = [
    "youtube.com",
    "twitter.com",
    "x.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
]

STRONG_BAD_SCRAPE_INDICATORS = [
    "unusual activity detected",
    "verify you are human",
    "enable javascript to continue",
    "you have been blocked",
    "access to this page has been denied",
    "please sign in to continue",
    "subscribe to continue reading",
    "please verify you're not a robot",
    "complete the security check",
    "captcha",
    "403 forbidden",
    "this content is for subscribers",
    "create a free account to read",
    "sign up to read",
    "your access to this article",
    "to continue reading, please",
    "this article is for paying subscribers",
]

WEAK_BAD_SCRAPE_INDICATORS = [
    "sign in",
    "log in",
    "subscribe",
    "premium content",
]

SCRAPE_STATUS_SUCCESS = "success"
SCRAPE_STATUS_FALLBACK = "fallback"
SCRAPE_STATUS_BLOCKED = "blocked"
SCRAPE_STATUS_SKIPPED = "skipped"
SCRAPE_STATUS_FAILED = "failed"
RETRY_CACHE_SETTING_KEY = "scrape_retry_cache_v1"
RETRY_CACHE_MAX_ENTRIES = 500

# fableaudit.md 1.1: a domain used to get auto-blocked on the strength of one
# bad scrape, with no expiry. BLOCKLIST_MIN_HIT_THRESHOLD requires this many
# distinct bad-scrape hits before a domain is actually treated as blocked
# (see is_domain_blocked()); BLOCKLIST_WINDOW_HOURS is both how far apart two
# hits can be and still count toward the same streak, and how long a block
# lasts (from its most recent qualifying hit) once the threshold is reached --
# see add_to_blocklist() and the ScrapeBlocklist model docstring.
BLOCKLIST_MIN_HIT_THRESHOLD = 3
BLOCKLIST_WINDOW_HOURS = 48


@dataclass
class ScrapeResult:
    content: str | None
    status: str
    method: str | None = None
    failure_reason: str | None = None
    http_status: int | None = None
    # The byline the publisher's page declares (raw; clean with
    # news_fetcher.bylines.clean_byline). Only set when the page was fetched.
    author: str | None = None
    # Lead image (og:image / twitter:image) from the publisher page, when present.
    image: str | None = None

    @property
    def succeeded(self):
        return bool(self.content)


def get_domain(url):
    """Extract bare domain from a URL, stripping www."""
    try:
        from urllib.parse import urlparse
        netloc = urlparse(url).netloc.lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        return netloc
    except Exception:
        return None


def normalize_retry_cache_url(url):
    """Normalize a URL for retry-cache lookups by stripping the query string."""
    try:
        parsed = urlparse(url)
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    except Exception:
        return url


def _utcnow():
    return datetime.utcnow()


def _empty_retry_cache():
    return {"domains": {}, "urls": {}}


def _load_retry_cache():
    try:
        from flask import has_app_context
        if not has_app_context():
            return _empty_retry_cache()

        from aggregator.models import AppSetting
        setting = AppSetting.query.filter_by(key=RETRY_CACHE_SETTING_KEY).first()
        if not setting or not setting.value:
            return _empty_retry_cache()

        payload = json.loads(setting.value)
        if not isinstance(payload, dict):
            return _empty_retry_cache()
        payload.setdefault("domains", {})
        payload.setdefault("urls", {})
        return payload
    except Exception as exc:
        logger.info(f"  [Scraper] Retry cache load skipped: {exc}")
        return _empty_retry_cache()


def _save_retry_cache(cache):
    try:
        from flask import has_app_context
        if not has_app_context():
            return

        from aggregator import db
        from aggregator.models import AppSetting

        payload = json.dumps(cache, sort_keys=True)
        setting = AppSetting.query.filter_by(key=RETRY_CACHE_SETTING_KEY).first()
        if setting:
            setting.value = payload
        else:
            db.session.add(AppSetting(key=RETRY_CACHE_SETTING_KEY, value=payload))
        db.session.commit()
    except Exception as exc:
        logger.info(f"  [Scraper] Retry cache save skipped: {exc}")


def _prune_retry_cache(cache, now=None):
    now = now or _utcnow()
    now_iso = now.isoformat()

    for scope in ("domains", "urls"):
        scope_cache = cache.get(scope, {})
        expired = [
            key for key, entry in scope_cache.items()
            if not isinstance(entry, dict) or entry.get("defer_until", "") <= now_iso
        ]
        for key in expired:
            scope_cache.pop(key, None)

        if len(scope_cache) > RETRY_CACHE_MAX_ENTRIES:
            ranked = sorted(
                scope_cache.items(),
                key=lambda item: item[1].get("updated_at", ""),
                reverse=True,
            )
            cache[scope] = dict(ranked[:RETRY_CACHE_MAX_ENTRIES])

    return cache


def _build_retry_cache_entry(status, failure_reason, backoff_seconds, failure_count, now):
    return {
        "status": status,
        "failure_reason": failure_reason,
        "failure_count": failure_count,
        "updated_at": now.isoformat(),
        "defer_until": (now + timedelta(seconds=backoff_seconds)).isoformat(),
    }


def _backoff_seconds_for_result(result, failure_count, scope):
    failure_reason = (result.failure_reason or "").lower()
    http_status = result.http_status

    if result.status == SCRAPE_STATUS_BLOCKED or "domain_blocked" in failure_reason:
        return 24 * 3600 if scope == "domains" else 12 * 3600

    if http_status == 429:
        return (45 * 60 * failure_count) if scope == "urls" else (20 * 60 * max(1, failure_count - 1))

    if http_status in (401, 403):
        return (8 * 3600 * failure_count) if scope == "urls" else (6 * 3600 * max(1, failure_count - 1))

    if http_status in (404, 410):
        return 12 * 3600 if scope == "urls" else 0

    if http_status and http_status >= 500:
        return (20 * 60 * failure_count) if scope == "urls" else (10 * 60 * max(1, failure_count - 1))

    if "timeout" in failure_reason or "timed out" in failure_reason:
        return (15 * 60 * failure_count) if scope == "urls" else (10 * 60 * max(1, failure_count - 1))

    if "extraction_failed" in failure_reason:
        return (2 * 3600 * failure_count) if scope == "urls" else (60 * 60 * max(1, failure_count - 2))

    return (60 * 60 * failure_count) if scope == "urls" else (30 * 60 * max(1, failure_count - 2))


def _should_cache_retry_result(result):
    if result.status in (SCRAPE_STATUS_SUCCESS, SCRAPE_STATUS_FALLBACK, SCRAPE_STATUS_SKIPPED):
        return False
    return True


def update_retry_cache(url, result, now=None):
    """Persist retry cooldowns based on scrape telemetry."""
    now = now or _utcnow()
    cache = _prune_retry_cache(_load_retry_cache(), now=now)
    domain = get_domain(url)
    normalized_url = normalize_retry_cache_url(url)

    if result.status == SCRAPE_STATUS_SUCCESS:
        if domain:
            cache["domains"].pop(domain, None)
        cache["urls"].pop(normalized_url, None)
        _save_retry_cache(cache)
        return

    if result.status == SCRAPE_STATUS_FALLBACK:
        cache["urls"].pop(normalized_url, None)
        _save_retry_cache(cache)
        return

    if not _should_cache_retry_result(result):
        return

    url_entry = cache["urls"].get(normalized_url, {})
    url_failure_count = int(url_entry.get("failure_count", 0)) + 1
    url_backoff = _backoff_seconds_for_result(result, url_failure_count, "urls")
    if url_backoff > 0:
        cache["urls"][normalized_url] = _build_retry_cache_entry(
            result.status,
            result.failure_reason,
            url_backoff,
            url_failure_count,
            now,
        )

    if domain:
        domain_entry = cache["domains"].get(domain, {})
        domain_failure_count = max(
            int(domain_entry.get("failure_count", 0)) + 1,
            sum(
                max(1, int(entry.get("failure_count", 1)))
                for cached_url, entry in cache["urls"].items()
                if get_domain(cached_url) == domain
            ),
        )
        domain_backoff = _backoff_seconds_for_result(result, domain_failure_count, "domains")
        if domain_backoff > 0 and (
            result.status == SCRAPE_STATUS_BLOCKED or domain_failure_count >= 3 or result.http_status in (401, 403, 429)
        ):
            cache["domains"][domain] = _build_retry_cache_entry(
                result.status,
                result.failure_reason,
                domain_backoff,
                domain_failure_count,
                now,
            )

    _save_retry_cache(_prune_retry_cache(cache, now=now))


def get_retry_deferral(url, now=None):
    """Return an active retry deferral for this URL or domain, if any."""
    now = now or _utcnow()
    cache = _prune_retry_cache(_load_retry_cache(), now=now)
    domain = get_domain(url)
    normalized_url = normalize_retry_cache_url(url)
    now_iso = now.isoformat()

    url_entry = cache.get("urls", {}).get(normalized_url)
    if isinstance(url_entry, dict) and url_entry.get("defer_until", "") > now_iso:
        return "url", url_entry

    if domain:
        domain_entry = cache.get("domains", {}).get(domain)
        if isinstance(domain_entry, dict) and domain_entry.get("defer_until", "") > now_iso:
            return "domain", domain_entry

    return None, None


def should_try_variant_urls(url=None, http_status=None, failure_reason=None):
    """Return False when the base failure is stable enough that variants are low-value."""
    domain = get_domain(url) if url else None
    if domain in VARIANT_RETRY_403_DOMAINS and http_status in (403,):
        return True

    if http_status in (401, 403, 404, 410):
        return False

    failure_reason = (failure_reason or "").lower()
    if failure_reason in {"http_401", "http_403", "http_404", "http_410"}:
        return False

    return True


def should_auto_rescrape_article(article, minimum_content_length=500):
    """Return True when this article is a good candidate for bulk auto-rescrape."""
    from news_fetcher.pasted_text import is_pasted
    if is_pasted(article):
        return False
    status = (getattr(article, "scrape_status", None) or "pending").lower()
    content = getattr(article, "content", None) or ""
    content_length = len(_clean_text(re.sub(r"<[^<>]+>", " ", content)))

    if status in (SCRAPE_STATUS_BLOCKED, SCRAPE_STATUS_SKIPPED):
        return False
    if status in ("pending", SCRAPE_STATUS_FAILED):
        return True
    if status in (SCRAPE_STATUS_SUCCESS, SCRAPE_STATUS_FALLBACK):
        return content_length < minimum_content_length
    return not content or content_length < minimum_content_length


def is_domain_blocked(url):
    """
    Return True if this URL's domain is actually blocked.

    Permanent entries always block. Auto-blocked (non-permanent) entries only
    block once they've accumulated BLOCKLIST_MIN_HIT_THRESHOLD hits, and stop
    blocking once expires_at has passed -- see add_to_blocklist() and the
    ScrapeBlocklist model docstring for how those get set.
    """
    try:
        from aggregator.models import ScrapeBlocklist
        domain = get_domain(url)
        if not domain:
            return False
        entry = ScrapeBlocklist.query.filter_by(domain=domain).first()
        if not entry:
            return False
        if entry.is_permanent:
            return True
        if (entry.hit_count or 0) < BLOCKLIST_MIN_HIT_THRESHOLD:
            return False
        if entry.expires_at and entry.expires_at <= datetime.utcnow():
            return False
        return True
    except Exception:
        return False


def add_to_blocklist(url, reason, is_permanent=False):
    """
    Record a bad-scrape hit against this URL's domain.

    Non-permanent hits accumulate on a `ScrapeBlocklist` row rather than
    blocking immediately: the domain only actually blocks (per
    is_domain_blocked()) once hit_count reaches BLOCKLIST_MIN_HIT_THRESHOLD,
    at which point expires_at is set (and slid forward on each further hit)
    to BLOCKLIST_WINDOW_HOURS out. A hit that arrives more than
    BLOCKLIST_WINDOW_HOURS after the previous one restarts the streak from
    scratch, so a stale one-off from months back can't combine with a fresh
    hit to trip the threshold, and a domain that goes quiet after a block
    expires gets a genuinely clean slate rather than re-blocking on its next
    single hit.

    is_permanent=True (used by hand-flagged/seeded entries, not by the
    scraper's own bad-scrape detection) bypasses all of this and blocks
    immediately, same as before. An existing permanent entry is never
    downgraded by a later non-permanent call.
    """
    try:
        from aggregator import db
        from aggregator.models import ScrapeBlocklist
        domain = get_domain(url)
        if not domain:
            return
        now = datetime.utcnow()
        existing = ScrapeBlocklist.query.filter_by(domain=domain).first()

        if existing and existing.is_permanent:
            return

        if is_permanent:
            if existing:
                existing.reason = reason
                existing.is_permanent = True
                existing.hit_count = 1
                existing.last_hit_at = now
                existing.expires_at = None
            else:
                db.session.add(ScrapeBlocklist(
                    domain=domain,
                    reason=reason,
                    is_permanent=True,
                    added_at=now,
                    last_hit_at=now,
                    hit_count=1,
                    expires_at=None,
                ))
            db.session.commit()
            logger.info(f"[Blocklist] Added {domain} (permanent): {reason}")
            return

        window_cutoff = now - timedelta(hours=BLOCKLIST_WINDOW_HOURS)

        if existing and existing.last_hit_at and existing.last_hit_at >= window_cutoff:
            existing.hit_count = (existing.hit_count or 1) + 1
        elif existing:
            # Streak went cold -- restart it rather than compounding a stale hit.
            existing.hit_count = 1
            existing.added_at = now
            existing.expires_at = None
        else:
            existing = ScrapeBlocklist(
                domain=domain,
                reason=reason,
                is_permanent=False,
                added_at=now,
                hit_count=1,
                expires_at=None,
            )
            db.session.add(existing)

        existing.reason = reason
        existing.last_hit_at = now

        if existing.hit_count >= BLOCKLIST_MIN_HIT_THRESHOLD:
            existing.expires_at = now + timedelta(hours=BLOCKLIST_WINDOW_HOURS)
            db.session.commit()
            logger.info(
                f"[Blocklist] {domain} reached {existing.hit_count} bad-scrape hits "
                f"-- blocked until {existing.expires_at.isoformat()}: {reason}"
            )
        else:
            db.session.commit()
            logger.info(
                f"[Blocklist] {domain} bad-scrape hit {existing.hit_count}/"
                f"{BLOCKLIST_MIN_HIT_THRESHOLD} (not yet blocked): {reason}"
            )
    except Exception as e:
        logger.warning(f"[Blocklist] Failed to record hit: {e}")


def detect_bad_scrape(content):
    """
    Check scraped content for signs of a login wall, captcha, or bot-detection page.
    Returns (is_bad: bool, reason: str or None).
    """
    if not content:
        return False, None

    # Strip HTML and collapse whitespace for clean comparison
    clean = re.sub(r'<[^<>]+>', ' ', content)
    clean = re.sub(r'\s+', ' ', clean).strip().lower()

    for indicator in STRONG_BAD_SCRAPE_INDICATORS:
        if indicator in clean:
            return True, f"Bad scrape: strong indicator '{indicator}'"

    if len(clean) < 300:
        for indicator in WEAK_BAD_SCRAPE_INDICATORS:
            if indicator in clean:
                return True, f"Bad scrape: weak indicator '{indicator}' in short content ({len(clean)} chars)"

    return False, None


def should_skip(url):
    return any(domain in url.lower() for domain in SKIP_DOMAINS)


def _fetch_html(url, headers=None, timeout=10):
    if headers is None:
        headers = HEADERS_DEFAULT
    response = requests.get(url, headers=headers, timeout=timeout)
    response.raise_for_status()
    return response


def _clean_text(text):
    return re.sub(r'\s+', ' ', (text or '')).strip()


def extract_with_readability(html, url):
    """
    Use Mozilla's readability algorithm to extract main article content.
    Returns sanitized HTML or None.
    """
    try:
        from readability import Document
        doc = Document(html)
        content = doc.summary()
        if content and len(content) > 200:
            sanitized = sanitize_html(content)
            if len(sanitized) > 200:
                logger.info(f"  [Readability] Extracted {len(sanitized)} chars from {url[:60]}")
                return sanitized
    except Exception as e:
        logger.info(f"  [Readability] Error: {e}")
    return None


_ARTICLE_TYPES = {
    "article",
    "newsarticle",
    "analysisnewsarticle",
    "askpublicnewsarticle",
    "backgroundnewsarticle",
    "opinionnewsarticle",
    "reportagenewsarticle",
    "reviewnewsarticle",
    "blogposting",
    "liveblogposting",
    "report",
    "webpage",
}


_parsed = threading.local()


def _soup_of(html):
    """The parsed page, read-only, parsed once per page. A scrape used to parse
    the same HTML several times (metadata, variant links, byline), each with
    the pure-Python parser, which is about twice as slow as lxml's. The last
    page parsed on this thread is kept; callers must not modify what they get."""
    cached = getattr(_parsed, "entry", None)
    if cached is not None and cached[0] is html:
        return cached[1]
    soup = BeautifulSoup(html, "lxml")
    _parsed.entry = (html, soup)
    return soup


def _is_article_type(item):
    if not isinstance(item, dict):
        return False
    raw_type = item.get("@type")
    if not raw_type:
        return False
    types = raw_type if isinstance(raw_type, list) else [raw_type]
    for t in types:
        if not isinstance(t, str):
            continue
        clean = t.rsplit("/", 1)[-1].rsplit("#", 1)[-1].split(":")[-1].strip().lower()
        if clean in _ARTICLE_TYPES or clean.endswith("article"):
            return True
    return False


def extract_og_image(html, base_url=None):
    """Best-effort lead image URL from OpenGraph/Twitter meta tags."""
    try:
        soup = _soup_of(html)
    except Exception:
        return None
    for attrs in (
        {"property": "og:image:secure_url"},
        {"property": "og:image:url"},
        {"property": "og:image"},
        {"name": "twitter:image"},
        {"name": "twitter:image:src"},
    ):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            url = tag["content"].strip()
            if url:
                return urljoin(base_url, url) if base_url else url
    return None


def extract_structured_metadata(html, url):
    """
    Extract article-ish text from JSON-LD, OpenGraph, Twitter cards, and
    schema.org/article meta tags. Returns sanitized HTML or None.
    """
    try:
        soup = _soup_of(html)
    except Exception as e:
        logger.info(f"  [Metadata] Parse error for {url[:60]}: {e}")
        return None

    candidates = []

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        top_items = payload if isinstance(payload, list) else [payload]
        for item in jsonld_items(payload):
            if not isinstance(item, dict):
                continue
            is_top = any(item is t for t in top_items)
            entity = item.get("mainEntity")
            entity_items = []
            if is_top:
                entity_items.append(item)
            elif _is_article_type(item):
                entity_items.append(item)

            if isinstance(entity, dict) and _is_article_type(entity):
                entity_items.append(entity)

            for target_item in entity_items:
                body = target_item.get("articleBody") or target_item.get("description")
                headline = target_item.get("headline") or item.get("headline")
                if body:
                    candidates.append((headline, body))

    meta_fields = [
        ("meta", {"property": "og:description"}),
        ("meta", {"name": "twitter:description"}),
        ("meta", {"name": "description"}),
        ("meta", {"itemprop": "description"}),
        ("meta", {"itemprop": "articleBody"}),
    ]
    for tag_name, attrs in meta_fields:
        tag = soup.find(tag_name, attrs=attrs)
        if not tag:
            continue
        value = tag.get("content") or tag.get_text()
        if value:
            candidates.append((None, value))

    best_html = None
    best_len = 0
    for headline, body in candidates:
        if isinstance(body, list):
            raw_body = "\n\n".join(str(p) for p in body if p)
        else:
            raw_body = str(body or "")

        paragraphs = [_clean_text(p) for p in re.split(r'\n\s*\n', raw_body)]
        paragraphs = [p for p in paragraphs if p]

        total_len = sum(len(p) for p in paragraphs)
        if total_len < 140:
            continue

        parts = []
        if headline:
            clean_hl = _clean_text(headline)
            if clean_hl:
                parts.append(f"<h2>{clean_inline(clean_hl)}</h2>")
        for p in paragraphs:
            cleaned_p = clean_inline(p)
            if cleaned_p:
                parts.append(f"<p>{cleaned_p}</p>")

        candidate_html = sanitize_html("<div>" + "".join(parts) + "</div>")
        if len(candidate_html) > best_len:
            best_html = candidate_html
            best_len = len(candidate_html)

    if best_html:
        logger.info(f"  [Metadata] Extracted {best_len} chars from {url[:60]}")
    return best_html


def build_variant_urls(url, html=None):
    """
    Generate likely article variants without crossing origin boundaries.
    """
    variants = []
    seen = set()

    def add(candidate):
        if not candidate or candidate == url or candidate in seen:
            return
        seen.add(candidate)
        variants.append(candidate)

    if html:
        try:
            soup = _soup_of(html)
            canonical = soup.find("link", rel=lambda value: value and "canonical" in value.lower())
            if canonical and canonical.get("href"):
                add(urljoin(url, canonical["href"]))

            amp = soup.find("link", rel=lambda value: value and "amphtml" in value.lower())
            if amp and amp.get("href"):
                add(urljoin(url, amp["href"]))
        except Exception:
            pass

    parsed = urlparse(url)
    query_pairs = dict(parse_qsl(parsed.query, keep_blank_values=True))
    domain = get_domain(url)

    if domain == "thehill.com" and not parsed.path.rstrip("/").endswith("/amp"):
        add(urlunparse(parsed._replace(path=parsed.path.rstrip("/") + "/amp/")))

    if "output" not in query_pairs:
        q = dict(query_pairs)
        q["output"] = "amp"
        add(urlunparse(parsed._replace(query=urlencode(q, doseq=True))))

    if "amp" not in query_pairs:
        q = dict(query_pairs)
        q["amp"] = "1"
        add(urlunparse(parsed._replace(query=urlencode(q, doseq=True))))

    if "mobile" not in query_pairs:
        q = dict(query_pairs)
        q["mobile"] = "1"
        add(urlunparse(parsed._replace(query=urlencode(q, doseq=True))))

    if not parsed.path.endswith("/amp"):
        add(urlunparse(parsed._replace(path=parsed.path.rstrip("/") + "/amp")))
    if not parsed.path.endswith("/print"):
        add(urlunparse(parsed._replace(path=parsed.path.rstrip("/") + "/print")))

    host = parsed.netloc
    if host.startswith("www."):
        add(urlunparse(parsed._replace(netloc="m." + host[4:])))

    return variants


def extract_article_html_bs4(url, headers=None, html=None):
    """
    Scrape article using BS4 and return sanitized HTML string.
    Falls back to readability if direct extraction fails.

    `html` is the page the caller already fetched and has already run
    readability on: it is then neither downloaded again nor sent through
    readability again (a page that failed once fails the same way; that was a
    second download and a second parse for every article readability could
    not read).
    """
    if headers is None:
        headers = HEADERS_DEFAULT
    try:
        if html is None:
            response = requests.get(url, headers=headers, timeout=10)
            response.raise_for_status()
            html = response.text

            # Try readability first — it's smarter than manual selectors
            content = extract_with_readability(html, url)
            if content:
                return content

        # Fall back to manual BS4 extraction
        soup = BeautifulSoup(html, "html.parser")

        for tag in soup(["script", "style", "nav", "header", "footer",
                         "aside", "advertisement", "figure", "figcaption",
                         "iframe", "noscript", "button", "form"]):
            tag.decompose()

        content_html = None

        article = soup.find("article")
        if article:
            content_html = str(article)

        if not content_html or len(content_html) < 200:
            for selector in [
                {"class": "article-body"},
                {"class": "article-content"},
                {"class": "story-body"},
                {"class": "story-content"},
                {"class": "post-content"},
                {"class": "entry-content"},
                {"class": "content-body"},
                {"id": "article-body"},
                {"id": "story-body"},
                {"itemprop": "articleBody"},
                {"class": "body-text"},
            ]:
                found = soup.find(["div", "section"], selector)
                if found and len(found.get_text(strip=True)) > 200:
                    content_html = str(found)
                    break

        if not content_html or len(content_html) < 200:
            paragraphs = soup.find_all("p")
            if paragraphs:
                combined = "".join(str(p) for p in paragraphs)
                if len(combined) > 200:
                    content_html = f"<div>{combined}</div>"

        if content_html and len(content_html) > 200:
            sanitized = sanitize_html(content_html)
            logger.info(f"  [BS4] Scraped {len(sanitized)} chars from {url[:60]}")
            return sanitized

        logger.info(f"  [BS4] Could not extract sufficient content from {url[:60]}")
        return None

    except Exception as e:
        logger.info(f"  [BS4] Error scraping {url[:60]}: {e}")
        return None


def scrape_article(url, fallback_content=None, force=False):
    """Main scraping entry point (see _scrape_publisher)."""
    try:
        return _scrape_publisher(url, fallback_content=fallback_content, force=force)
    finally:
        _parsed.entry = None  # a parsed page is tens of MB; don't hold the last one per thread


def _scrape_publisher(url, fallback_content=None, force=False):
    """
    Scrape one article.
    The fallback order stays within the publisher's own surface area:
    direct HTML extraction, content variants, structured metadata, then
    caller-provided RSS/API descriptions.
    Returns a ScrapeResult with content and telemetry.
    """
    if is_domain_blocked(url):
        logger.info(f"  [Scraper] Domain blocked, skipping: {url[:60]}")
        return ScrapeResult(
            content=None,
            status=SCRAPE_STATUS_BLOCKED,
            method="blocklist",
            failure_reason="domain_blocked",
        )

    if should_skip(url):
        logger.info(f"  [Scraper] Skipping {url[:60]}")
        return ScrapeResult(
            content=None,
            status=SCRAPE_STATUS_SKIPPED,
            method="skiplist",
            failure_reason="unsupported_domain",
        )

    if not force:
        scope, deferral = get_retry_deferral(url)
        if deferral:
            logger.info(
                "  [Scraper] Deferring retry for %s (%s until %s)",
                url[:60],
                scope,
                deferral.get("defer_until"),
            )
            return ScrapeResult(
                content=None,
                status=SCRAPE_STATUS_FAILED,
                method="retry_cache",
                failure_reason=f"retry_deferred_{scope}:{deferral.get('failure_reason') or 'cooldown'}",
            )

    attempted_methods = []
    last_failure = None
    http_status = None
    initial_html = None
    # One article is one blocklist hit, however many URL variants it is
    # fetched under. finalize_content() runs for the base URL and again for
    # every variant (?output=amp, ?amp=1, ?mobile=1, /amp, /print, m.), and
    # a wall page that renders the same on each would otherwise count as
    # 4-6 "distinct" hits and clear BLOCKLIST_MIN_HIT_THRESHOLD on its own.
    # Seen live 2026-09-13: a single Fox article about CAPTCHA malware
    # recorded hits 1-4 within 334 ms and blocked foxnews.com for 48h.
    blocklist_hit_recorded = False

    def finalize_content(content, method, status=SCRAPE_STATUS_SUCCESS, http_status_override=None):
        nonlocal blocklist_hit_recorded
        if content:
            is_bad, reason = detect_bad_scrape(content)
            if is_bad:
                if blocklist_hit_recorded:
                    logger.info(f"  [Scraper] {reason} on a variant of {url[:60]} -- already counted for this article")
                else:
                    logger.warning(f"  [Scraper] {reason} — clearing content and recording a blocklist hit for {url[:60]}")
                    add_to_blocklist(url, reason)
                    blocklist_hit_recorded = True
                return ScrapeResult(
                    content=None,
                    status=SCRAPE_STATUS_BLOCKED,
                    method=method,
                    failure_reason=reason,
                    http_status=http_status_override if http_status_override is not None else http_status,
                )
        result = ScrapeResult(
            content=content,
            status=status,
            method=method,
            http_status=http_status_override if http_status_override is not None else http_status,
        )
        update_retry_cache(url, result)
        return result

    def try_bs4(candidate_url, headers=None, method="bs4"):
        nonlocal last_failure, http_status, initial_html
        attempted_methods.append(method)
        try:
            response = _fetch_html(candidate_url, headers=headers)
            http_status = response.status_code
            # response.text decodes the body on every access; once.
            page_html = response.text
            # try_bs4(url) passes headers=None, which _fetch_html turns into
            # HEADERS_DEFAULT; comparing to HEADERS_DEFAULT alone never matched.
            if candidate_url == url and headers in (None, HEADERS_DEFAULT):
                initial_html = page_html
            content = extract_with_readability(page_html, candidate_url)
            if content:
                return finalize_content(content, method)

            content = extract_structured_metadata(page_html, candidate_url)
            if content:
                return finalize_content(content, f"{method}_metadata", SCRAPE_STATUS_FALLBACK)

            content = extract_article_html_bs4(candidate_url, headers=headers, html=page_html)
            if content:
                return finalize_content(content, method)
        except requests.HTTPError as exc:
            http_status = exc.response.status_code if exc.response is not None else http_status
            last_failure = f"http_{http_status}" if http_status else "http_error"
            logger.info(f"  [Scraper] HTTP error for {candidate_url[:60]}: {last_failure}")
        except Exception as exc:
            last_failure = str(exc)
            logger.info(f"  [Scraper] Error for {candidate_url[:60]}: {exc}")
        return None

    def with_author(result):
        if initial_html and result is not None:
            result.author = author_from_html(initial_html, soup=_soup_of(initial_html))
            if getattr(result, "succeeded", False) and not getattr(result, "image", None):
                result.image = extract_og_image(initial_html, url)
        return result

    result = try_bs4(url, method="bs4")
    if result and result.succeeded:
        return with_author(result)

    if should_try_variant_urls(url=url, http_status=http_status, failure_reason=last_failure):
        for variant_url in build_variant_urls(url, html=initial_html):
            logger.info(f"  [Scraper] Trying variant {variant_url[:80]}")
            variant_result = try_bs4(variant_url, method="variant_bs4")
            if variant_result and variant_result.succeeded:
                return with_author(ScrapeResult(
                    content=variant_result.content,
                    status=SCRAPE_STATUS_FALLBACK,
                    method="variant_bs4",
                    http_status=variant_result.http_status,
                ))

    if initial_html:
        attempted_methods.append("metadata")
        content = extract_structured_metadata(initial_html, url)
        if content:
            return with_author(finalize_content(content, "metadata", SCRAPE_STATUS_FALLBACK))

    if fallback_content:
        logger.info(f"  [Scraper] Falling back to feed/API description for {url[:60]}")
        content = sanitize_html(f"<div><p>{clean_inline(_clean_text(fallback_content))}</p></div>")
        if len(_clean_text(fallback_content)) >= 80:
            return with_author(finalize_content(content, "feed_description", SCRAPE_STATUS_FALLBACK))

    result = ScrapeResult(
        content=None,
        status=SCRAPE_STATUS_FAILED,
        method=" > ".join(attempted_methods) if attempted_methods else None,
        failure_reason=last_failure or "extraction_failed",
        http_status=http_status,
    )
    update_retry_cache(url, result)
    return with_author(result)
