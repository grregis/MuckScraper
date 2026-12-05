"""The page navigation bar (aggregator/templates/pagination.html)."""
import re
import unittest
from pathlib import Path

from flask import Flask, render_template_string

TEMPLATES = Path(__file__).resolve().parent.parent / "aggregator" / "templates"


def _render(page, total, query=""):
    app = Flask(__name__, template_folder=str(TEMPLATES))
    app.add_url_rule("/headlines", "public.headlines_feed", lambda: "")
    with app.test_request_context("/headlines" + query):
        return render_template_string(
            "{% from 'pagination.html' import pager %}{{ pager(page, total) }}",
            page=page, total=total)


def _labels(html):
    """The bar's page numbers and gaps, in order."""
    items = re.findall(r'<li(?: class="pg-gap")?>(.*?)</li>', html, re.S)
    out = []
    for item in items:
        if 'class="pg-gap"' in item or "pg-jump" in item:
            out.append("…")
        else:
            out.append(re.sub(r"<[^>]+>", "", item).strip())
    return out


class PagerTests(unittest.TestCase):
    def test_nothing_for_a_single_page(self):
        self.assertEqual(_render(1, 1).strip(), "")

    def test_short_run_lists_every_page(self):
        self.assertEqual(_labels(_render(2, 5)), ["1", "2", "3", "4", "5"])

    def test_gaps_open_a_jump_box_and_keep_first_and_last(self):
        html = _render(60, 120)
        self.assertEqual(_labels(html), ["1", "…", "59", "60", "61", "…", "120"])
        self.assertIn('class="pg-num is-current"', html)
        self.assertEqual(html.count("<form"), 2)

    def test_a_one_page_gap_shows_the_page_instead_of_an_ellipsis(self):
        self.assertEqual(_labels(_render(4, 10)), ["1", "2", "3", "4", "5", "…", "10"])

    def test_first_and_last_page_disable_their_step(self):
        first, last = _render(1, 9), _render(9, 9)
        self.assertIn('class="pg-step" aria-disabled="true"', first.split("pg-pages")[0])
        self.assertNotIn('rel="prev"', first)
        self.assertIn('rel="next"', first)
        self.assertNotIn('rel="next"', last)
        self.assertIn('rel="prev"', last)

    def test_links_and_the_jump_box_keep_the_other_filters(self):
        html = _render(60, 120, "?topic=US+Politics&range=7d&page=60")
        self.assertIn("topic=US+Politics", html)
        self.assertIn("range=7d", html)
        self.assertIn('name="topic" value="US Politics"', html)
        self.assertEqual(len(re.findall(r'href="[^"]*page=61', html)), 2)  # number + Next

    def test_phone_summary_text(self):
        self.assertIn("<strong>1,234</strong> of 5,678", _render(1234, 5678))


if __name__ == "__main__":
    unittest.main()
