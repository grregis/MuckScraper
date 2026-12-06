"""Pages apply the saved theme and sidebar state before first paint."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "aggregator"
TEMPLATES = ROOT / "templates"
PAGES = ["headlines_feed", "articles", "article", "story", "login", "oped", "oped_piece",
         "editions", "edition_opinion"]


def _source(name):
    return (TEMPLATES / f"{name}.html").read_text()


class FirstPaintTests(unittest.TestCase):
    def test_theme_script_loads_in_head_not_at_the_end(self):
        for name in PAGES:
            text = _source(name)
            head = text.split("</head>")[0]
            self.assertIn("js/theme_toggle.js", head, name)
            self.assertLess(head.index("css/theme.css"), head.index("js/theme_toggle.js"), name)

    def test_pages_no_longer_carry_their_own_copy(self):
        for name in PAGES:
            text = _source(name)
            self.assertNotIn("function applyTheme", text, name)
            self.assertNotIn("const savedTheme", text, name)

    def test_script_sets_theme_and_sidebar_state(self):
        js = (ROOT / "static" / "js" / "theme_toggle.js").read_text()
        self.assertIn("setAttribute('data-theme'", js)
        self.assertRegex(js, r"setAttribute\('data-sidebar',\s*localStorage\.getItem\('muckscraper-sidebar'\) === 'collapsed' \? 'collapsed' : 'expanded'")
        self.assertIn("function toggleTheme", js)

    def test_sidebar_script_hands_over_to_the_class(self):
        text = _source("sidebar_script")
        self.assertIn("removeAttribute('data-sidebar')", text)

    def test_collapsed_state_has_css_before_the_class_exists(self):
        css = _source("sidebar_styles")
        self.assertRegex(css, r'html\[data-sidebar="collapsed"\] \.sidebar\s*\{[^}]*width: 0')
        # The top bar's offset already keys off the same attribute.
        header = (ROOT / "static" / "css" / "feed_header.css").read_text()
        self.assertIn(':root[data-sidebar="collapsed"]', header)

    def test_a_full_page_that_calls_toggle_theme_defines_or_loads_it(self):
        """toggleTheme() now comes from theme_toggle.js on the pages above, so
        no full page may call it without that script or a copy of its own."""
        for path in TEMPLATES.glob("*.html"):
            text = path.read_text()
            if "<html" not in text or "toggleTheme()" not in text:
                continue
            self.assertTrue(
                "theme_toggle.js" in text or "function toggleTheme" in text, path.name)


if __name__ == "__main__":
    unittest.main()
