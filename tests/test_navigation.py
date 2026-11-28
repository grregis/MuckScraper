"""Back-link helpers (2026-10-06): `back` must only ever be a same-site path."""
import pytest

from aggregator.navigation import safe_back


@pytest.mark.parametrize("value", [
    "/headlines",
    "/admin/multi-stories?range=30d&page=3",
    "/admin/search?q=senate&tab=articles&sort=date&dir=desc",
    "/admin/articles?topic=US+Politics&range=7d",
])
def test_same_site_paths_are_kept(value):
    assert safe_back(value) == value


@pytest.mark.parametrize("value", [
    None, "", "headlines", "https://evil.example/", "//evil.example/x",
    "/\\evil.example", "javascript:alert(1)", "/ok\r\nSet-Cookie: x=1", "/" + "a" * 2001,
])
def test_anything_else_is_refused(value):
    assert safe_back(value) is None


def _anchor_cases():
    from types import SimpleNamespace
    from flask import Flask
    from aggregator.navigation import article_back_anchor, feed_back_url
    app = Flask(__name__)
    app.add_url_rule("/headlines", "public.headlines_feed", lambda: "")
    out = {}
    with app.test_request_context("/stories/5?back=/admin/articles%3Frange%3D7d"):
        out["story"] = feed_back_url("story-5")
        out["article"] = article_back_anchor(SimpleNamespace(id=9, story_id=5))
    with app.test_request_context("/stories/5"):
        out["default"] = feed_back_url("story-5")
        out["none"] = feed_back_url()
    with app.test_request_context("/articles/9?back=/admin/search%3Fq%3Dx%26tab%3Darticles"):
        out["search_article"] = article_back_anchor(SimpleNamespace(id=9, story_id=5))
    with app.test_request_context("/stories/5?back=/admin/articles%23story-1"):
        out["has_fragment"] = feed_back_url("story-5")
    return out


def test_back_to_feed_lands_on_the_card():
    # 2026-10-13: "Back to Feed" opens the list at the card the reader left.
    c = _anchor_cases()
    assert c["story"] == "/admin/articles?range=7d#story-5"
    assert c["default"] == "/headlines#story-5"
    assert c["none"] == "/headlines"
    assert c["article"] == "story-5"
    assert c["search_article"] == "article-9"
    assert c["has_fragment"] == "/admin/articles#story-1"


def _current_back(url):
    from flask import Flask
    from aggregator.navigation import current_back
    app = Flask(__name__)
    with app.test_request_context(url):
        return current_back()


def test_current_back_keeps_one_level_only():
    # 2026-11-23: nesting every hop made endless URLs that a crawler walked.
    assert _current_back("/story/5") == "/story/5"
    assert _current_back("/admin/articles?range=7d&page=2") == "/admin/articles?range=7d&page=2"
    once = _current_back("/story/5?back=/admin/articles%3Frange%3D7d")
    assert once == "/story/5?back=%2Fadmin%2Farticles%3Frange%3D7d"
    nested = "/story/84070?back=" + "/admin/oped/5398?back=/story/84070?back=/admin/oped/".replace("?", "%3F").replace("=", "%3D")
    assert _current_back(nested) == "/story/84070?back=%2Fadmin%2Foped%2F5398"


def test_bouncing_between_two_pages_stops_growing():
    url = "/story/1"
    for _ in range(6):
        oped = "/admin/oped/2?back=" + __import__("urllib.parse").parse.quote(_current_back(url), safe="")
        url = "/story/1?back=" + __import__("urllib.parse").parse.quote(_current_back(oped), safe="")
    assert len(url) < 80


def _redirect_for(url):
    from flask import Flask
    from aggregator.navigation import nested_back_redirect
    app = Flask(__name__)
    with app.test_request_context(url):
        return nested_back_redirect()


def test_nested_back_addresses_redirect_to_one_level():
    old = "/admin/oped/5371?back=/story/84070?back=/admin/oped/5371?back=/story/84070%3Fback%3D/admin/oped/5371"
    target = _redirect_for(old)
    assert target == "/admin/oped/5371?back=%2Fstory%2F84070"
    assert _redirect_for(target) is None            # one hop, no loop
    assert _redirect_for("/story/5?back=/admin/articles%3Frange%3D7d") is None
    assert _redirect_for("/story/5") is None
