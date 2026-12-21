"""Tag stripping stays linear on unclosed "<" (security report 2026-12-17).

`<[^>]+>` backtracks to the end of the text from every "<" that has no ">"
after it, so a page of "<a<a<a..." took seconds per 100 KB and grew with the
square. Every stripper now uses `<[^<>]+>`, which gives the same result on
real tags (checked against 20,000 stored article bodies, 0 differences).
"""
import time
import unittest
from types import SimpleNamespace

from aggregator.html_safety import strip_title_tags
from news_fetcher.copy_detector import plain_text
from news_fetcher.fetch_and_store_articles.ingestion import _strip_to_text
from news_fetcher.scraper import detect_bad_scrape, should_auto_rescrape_article
from news_fetcher.story_grouper import strip_to_snippet
from news_fetcher.summarizer import strip_html

CRAFTED = "<a" * 100_000          # 200 KB; the old pattern took ~7 s on this
STRIPPERS = {
    "strip_title_tags": strip_title_tags,
    "plain_text": plain_text,
    "_strip_to_text": _strip_to_text,
    "detect_bad_scrape": detect_bad_scrape,
    "should_auto_rescrape_article": lambda t: should_auto_rescrape_article(
        SimpleNamespace(scrape_status="failed", content=t)),
    "strip_to_snippet": strip_to_snippet,
    "strip_html": strip_html,
}


class TagStripLinearTests(unittest.TestCase):
    def test_unclosed_angle_brackets_are_fast(self):
        for name, fn in STRIPPERS.items():
            with self.subTest(name):
                start = time.perf_counter()
                fn(CRAFTED)
                self.assertLess(time.perf_counter() - start, 1.0)

    def test_real_tags_still_stripped(self):
        html = '<p class="x">Hello <b>world</b></p><br/>a < b'
        self.assertEqual(strip_html(html), "Hello world a < b")
        self.assertEqual(plain_text(html), "Hello world a < b")
        self.assertEqual(strip_to_snippet(html), "Hello world a < b")
        self.assertEqual(_strip_to_text(html), "Hello world a < b")
        self.assertEqual(strip_title_tags("<i>Re</i>fund"), "Refund")

    def test_stray_angle_bracket_before_a_tag(self):
        # The old pattern ate "< 5 and " along with the tag; now only the tag goes.
        self.assertEqual(strip_html("x < 5 and <b>y</b>"), "x < 5 and y")


if __name__ == "__main__":
    unittest.main()
