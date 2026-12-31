"""A publisher homepage is not an article (2026-12-31).

A Google News proxy feed occasionally emits a publisher's homepage as an item
(title = the site name, URL = the bare domain), which then became a junk
story. `low_value_article_reason` treats a URL whose path is empty or "/" as
low value; a real article address on the same host must still pass.
"""
from aggregator.article_signals import low_value_article_reason as reason


def test_bare_domain_is_skipped():
    assert reason("Homepage", "https://apnews.com/") == "low_value_url"
    assert reason("Homepage", "https://apnews.com") == "low_value_url"
    assert reason("Homepage", "https://www.wsj.com/") == "low_value_url"


def test_normal_article_url_is_kept():
    assert reason("Trump signs the Cuba bill", "https://apnews.com/article/cuba-bill-123") is None
    assert reason("Markets slide on trade worries",
                  "https://www.wsj.com/markets/stocks/markets-slide-4f2b1") is None
