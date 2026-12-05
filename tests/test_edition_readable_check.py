"""Edition selection asks whether the articles the story summary would be
written from include readable text, not whether any article does (story
103110, 2026-12-02: seven blocked market wraps and one misgrouped Google
article; the summary's outlier filter dropped the Google piece, so the story
was published with no summary or report)."""
from datetime import datetime, timedelta
from types import SimpleNamespace

from news_fetcher.summarizer import story_has_readable_prompt_text

WRAPS = [
    "Wall Street recovers most early losses as pullback in AI stocks eases",
    "Stocks rise and keep Wall Street on track to close out an erratic week",
    "S&P 500 stalls as AI rebound loses steam, Fed in focus",
    "U.S. Stocks Rise as Tech Stocks Keep Regaining Ground",
    "Stock Market News: Stocks Pare Losses as Tech Selloff Eases",
    "US tech stocks set to rise at end of bruising month",
    "Nvidia and other AI stocks rise and help Wall Street recover more of its losses",
]
GOOGLE = "Google stock jumps amid plan to make Search a 'personal knowledge agent'"
TEXT = ("Google unveiled a plan to turn its search engine into a personal knowledge agent "
        "that remembers a user's documents, mail and calendar, and answers questions about them. ") * 5


def _article(i, title, content):
    return SimpleNamespace(id=i, title=title, content=content, summary=None, copy_of_id=None,
                           date=datetime(2026, 11, 30) - timedelta(hours=i), source="Outlet")


def _story(articles, headline):
    return SimpleNamespace(articles=articles, headline=headline, title=headline)


def test_only_readable_article_is_an_outlier():
    # What the summary's outlier filter did with 103110 (checked on the live
    # story): the wraps kept, the Google piece excluded.
    from unittest import mock
    wraps = [_article(i, t, "") for i, t in enumerate(WRAPS)]
    google = _article(99, GOOGLE, TEXT)
    story = _story(wraps + [google], "S&P 500 stalls as AI rebound loses steam")
    with mock.patch("news_fetcher.summarizer.split_full_and_brief", return_value=(wraps[:5], [], [google])):
        assert not story_has_readable_prompt_text(story)
    with mock.patch("news_fetcher.summarizer.split_full_and_brief", return_value=(wraps[:5] + [google], [], [])):
        assert story_has_readable_prompt_text(story)


def test_on_topic_readable_article_passes():
    wraps = [_article(i, t, "") for i, t in enumerate(WRAPS)]
    wraps[2].content = ("The S&P 500 stalled as the AI rebound lost steam and stocks drifted ahead of "
                        "the Fed meeting, with Nvidia and other AI stocks giving back early gains. ") * 4
    assert story_has_readable_prompt_text(_story(wraps, "S&P 500 stalls as AI rebound loses steam"))


def test_single_article_story_uses_its_own_text():
    assert story_has_readable_prompt_text(_story([_article(1, GOOGLE, TEXT)], GOOGLE))
    assert not story_has_readable_prompt_text(_story([_article(1, GOOGLE, "short")], GOOGLE))
