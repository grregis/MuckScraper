import unittest

from aggregator.article_signals import is_roundup_article, low_value_article_reason


class NewsOfTheDayDigestTests(unittest.TestCase):
    # Real Toronto Sun titles (2026-10).
    DIGESTS = [
        "News of the day: Missing Whitby girl found safe in Mississauga, and more",
        "News of the day: Race for Mississauga mayor could go down to wire, and more",
        "News of the day: Should Canadians have to pay to watch Stanley Cup playoffs? And more",
    ]
    KEEP = [
        "Missing Whitby girl found safe in Mississauga after search",
        "The biggest news of the day: Fed cuts rates again",
        "HPE, IBD Stock Of The Day, Breaks Out On Hiked Guidance",
        "Wall Street's merger frenzy takes a breather: Chart of the Day",
    ]

    def test_digests_are_roundups(self):
        for title in self.DIGESTS:
            self.assertTrue(is_roundup_article(title, "https://torontosun.com/news/x"), title)
            self.assertEqual(low_value_article_reason(title, "https://torontosun.com/news/x"), "roundup")

    def test_news_titles_kept(self):
        for title in self.KEEP:
            self.assertFalse(is_roundup_article(title, "https://example.com/news/x"), title)


class NprUpFirstNewsletterTests(unittest.TestCase):
    # Real URLs from the database (2026-12-20), typos included.
    NEWSLETTERS = [
        ("Trump vetoes Epstein bill. And, SCOTUS to hear E. Jean Carroll's case",
         "https://www.npr.org/2026/12/17/g-s1-160001/up-first-newsletter-trump-veto-epstein-scotus-carroll"),
        ("SCOTUS weighs voter registration case. And, Trump to use TikTok settlement",
         "https://www.npr.org/2026/12/08/g-s1-158048/up-first-newsltter-tiktok-trump-arch-scotus-nvra-kennedy-center-honors"),
        ("5 states hold primaries today. And, Spokane police arrest man",
         "https://www.npr.org/2026/08/04/g-s1-137277/up-first-newsetter-michigan-primaries-todd-blanche-spokane-wildfires-chuck-edwards"),
        # No "up-first" in the slug: caught by its headline.
        ("GOP-led Congress tackles its last priorities. And, Israel's protests turn violent",
         "https://www.npr.org/2026/12/21/g-s1-160662/gop-led-congress-tackles-its-last-priorities-and-israels-protests-turn-violent"),
    ]
    KEEP = [
        "https://www.reuters.com/world/china/openai-sets-up-first-mainland-china-subsidiary-2026-12-11/",
        "https://nypost.com/2026/05/28/sports/mets-jonah-tong-picks-up-first-win-of-season-in-hard-fought-outing/",
        "https://www.pbs.org/newshour/world/russia-wraps-up-first-wartime-parliamentary-election-with-kremlin-dominance-all-but-assured",
        "https://www.npr.org/2026/12/17/nx-s1-5600001/epstein-files-veto-override-house-vote",
        "https://www.npr.org/2026/12/10/nx-s1-5600002/ukraine-picks-up-first-aid-shipment",
    ]

    def test_newsletters_are_roundups(self):
        for title, url in self.NEWSLETTERS:
            self.assertTrue(is_roundup_article(title, url), url)
            self.assertEqual(low_value_article_reason(title, url), "roundup")

    def test_news_kept(self):
        for url in self.KEEP:
            self.assertFalse(is_roundup_article("A news headline", url), url)

    def test_newsletter_headline_needs_the_comma_and_npr(self):
        self.assertFalse(is_roundup_article(
            "The war with Iran is making oil changes pricier. And a deal won't solve it",
            "https://www.npr.org/2026/05/01/nx-s1-5700001/iran-war-oil-changes"))
        self.assertFalse(is_roundup_article(
            "Congress tackles its last priorities. And, protests turn violent",
            "https://example.com/news/x"))


if __name__ == "__main__":
    unittest.main()
