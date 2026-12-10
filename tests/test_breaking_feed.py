"""Breaking News polling (aggregator/breaking.py, news_fetcher/breaking_feed.py,
Settings › Breaking News). Runs on the in-memory SQLite the suite uses."""
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

QUAKE = ("Magnitude 6.8 earthquake strikes off coast of Japan",
         "Japan earthquake: magnitude 6.8 quake strikes off the coast",
         "Strong earthquake strikes off Japan's coast, magnitude 6.8")
NOW = datetime(2026, 12, 6, 12, 0)


def _entry(i, title, source, minutes=0, link=None):
    return SimpleNamespace(id=i, title=title, source_name=source, link=link or f"https://{source}.example/{i}",
                           published_at=NOW - timedelta(hours=1) + timedelta(minutes=minutes))


class DetectionTests(unittest.TestCase):
    def test_markers(self):
        from news_fetcher.breaking_feed import is_marked
        for title in ("BREAKING: Plane lands on river", "Live: votes are counted", "Developing - storm nears coast",
                      "Election night live updates", "Just in: rates cut"):
            self.assertTrue(is_marked(title), title)
        for title in ("Breaking the cycle of debt", "Live music returns to downtown", "Developing nations meet"):
            self.assertFalse(is_marked(title), title)

    def test_outlets_wording_one_event_differently_cluster(self):
        from news_fetcher.breaking_feed import cluster
        entries = [_entry(i, t, f"o{i}", i) for i, t in enumerate(QUAKE)]
        entries.append(_entry(9, "City council approves new bike lanes downtown", "o9"))
        # Same words, but long after the event began: a separate one.
        entries.append(_entry(10, QUAKE[0], "o10", 5 * 60))
        events = cluster(entries, timedelta(minutes=90))
        self.assertEqual(sorted(len(e) for e in events), [1, 1, 3])
        self.assertEqual(next(e for e in events if len(e) == 3)[0].id, 0)

    def test_the_span_is_adjustable(self):
        from news_fetcher.breaking_feed import cluster
        entries = [_entry(0, QUAKE[0], "a", 0), _entry(1, QUAKE[1], "b", 40)]
        self.assertEqual(len(cluster(entries, timedelta(minutes=90))), 1)
        self.assertEqual(len(cluster(entries, timedelta(minutes=30))), 2)


class JunkFilterTests(unittest.TestCase):
    def test_is_junk(self):
        from news_fetcher.breaking_feed import is_junk
        blocks = (["spam.example"], ["nintendo"])
        for title, url in (("Kalshi odds show Fed cut likely", "https://a.example/kalshi"),
                           ("Nintendo unveils new console", "https://a.example/n"),
                           ("Storm nears coast", "https://spam.example/storm"),
                           ("Opinion: The storm we ignored", "https://a.example/s"),
                           ("Best deals today", "https://www.cnn.com/cnn-underscored/deals")):
            self.assertTrue(is_junk(title, url, *blocks), title)
        # Live blogs and videos of an event are what Breaking looks for.
        for title, url in (("Earthquake live updates: aftershocks hit Tokyo", "https://a.example/live/quake"),
                           ("Watch: Plane lands on the Hudson", "https://a.example/video/plane"),
                           ("BREAKING: Plane lands on river", "https://a.example/plane")):
            self.assertFalse(is_junk(title, url, *blocks), title)


class DatabaseBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from aggregator import create_app
        with mock.patch.dict(os.environ, {"SECRET_KEY": "breaking-test", "DATABASE_URL": "sqlite://"}):
            cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        from aggregator import db, breaking
        from news_fetcher import breaking_feed
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        for env in ("BREAKING_NEWS_ENABLED", "BREAKING_POLL_MINUTES", "BREAKING_MIN_OUTLETS", "BREAKING_SPAN_MINUTES"):
            os.environ.pop(env, None)
        breaking_feed._validators.clear()
        breaking_feed._junk_verdicts.update(signature=None, by_id={})
        breaking_feed._last_poll = breaking_feed._last_prune = None
        self.breaking, self.feed, self.db = breaking, breaking_feed, db

    def tearDown(self):
        from aggregator.models import AppSetting, FeedEntry, Story, RssFeed, IngestionBlock
        self.db.session.rollback()
        for model in (FeedEntry, Story, RssFeed, AppSetting, IngestionBlock):
            model.query.delete()
        self.db.session.commit()
        self.db.session.remove()
        self.ctx.pop()
        for env in ("BREAKING_NEWS_ENABLED", "BREAKING_POLL_MINUTES", "BREAKING_MIN_OUTLETS", "BREAKING_SPAN_MINUTES"):
            os.environ.pop(env, None)

    def store(self, rows):
        """rows: (title, outlet, minutes after 11:00)."""
        articles = [{"title": t, "url": f"https://{o}.example/{i}", "source_name": o,
                     "published_at": NOW - timedelta(hours=1) + timedelta(minutes=m)}
                    for i, (t, o, m) in enumerate(rows)]
        return self.breaking.store_headlines(articles, "https://feed.example/rss", now=NOW)


class DatabaseTests(DatabaseBase):

    # -- settings ----------------------------------------------------------

    def test_off_by_default_with_the_agreed_thresholds(self):
        values = self.breaking.settings()
        self.assertEqual({k: v["value"] for k, v in values.items()},
                         {"enabled": False, "catch_up": False, "poll_minutes": 10, "min_outlets": 3, "span_minutes": 90})
        self.assertTrue(all(v["source"] == "default" for v in values.values()))

    def test_env_then_saved_setting_then_reset(self):
        os.environ.update(BREAKING_NEWS_ENABLED="true", BREAKING_POLL_MINUTES="5", BREAKING_MIN_OUTLETS="bogus")
        values = self.breaking.settings()
        self.assertEqual((values["enabled"]["value"], values["enabled"]["source"]), (True, "env"))
        self.assertEqual(values["poll_minutes"]["value"], 5)
        self.assertEqual(values["min_outlets"], {"value": 3, "source": "default"})  # unusable: default
        self.breaking.save({"enabled": False, "poll_minutes": "15"})
        values = self.breaking.settings()
        self.assertEqual((values["enabled"]["value"], values["enabled"]["source"]), (False, "admin"))
        self.assertEqual(values["poll_minutes"]["value"], 15)
        self.breaking.reset()
        self.assertTrue(self.breaking.enabled())

    def test_unusable_values_are_refused(self):
        for values in ({"poll_minutes": "0"}, {"min_outlets": "1"}, {"span_minutes": "x"}, {"enabled": "yes"}):
            with self.assertRaises(ValueError, msg=values):
                self.breaking.save(values)
        self.assertEqual(self.breaking.current()["min_outlets"], 3)

    # -- storing -----------------------------------------------------------

    def test_headlines_are_stored_once_and_old_ones_dropped(self):
        from aggregator.models import FeedEntry
        same = {"title": "Storm nears coast", "url": "https://a.example/1?utm=x", "source_name": "a",
                "published_at": NOW - timedelta(minutes=5)}
        self.assertEqual(self.breaking.store_headlines([same, dict(same, url="https://a.example/1")], None, now=NOW), 1)
        self.assertEqual(self.breaking.store_headlines([same], None, now=NOW), 0)
        old = {"title": "Old news", "url": "https://a.example/old", "source_name": "a",
               "published_at": NOW - timedelta(days=4)}
        self.assertEqual(self.breaking.store_headlines([old], None, now=NOW), 0)
        self.assertEqual(FeedEntry.query.count(), 1)

    def test_entries_are_deleted_after_three_days(self):
        from aggregator.models import FeedEntry
        self.store([("Storm nears coast", "a", 0)])
        entry = FeedEntry.query.one()
        entry.first_seen_at = NOW - timedelta(days=3, minutes=1)
        self.db.session.commit()
        self.store([("Bridge reopens downtown", "b", 5)])
        self.assertEqual(self.breaking.prune(NOW), 1)
        self.assertEqual([e.title for e in FeedEntry.query.all()], ["Bridge reopens downtown"])

    # -- flagging ----------------------------------------------------------

    def flagged(self):
        from aggregator.models import FeedEntry
        return sorted(e.title for e in FeedEntry.query.filter_by(is_breaking=True))

    def test_three_outlets_make_one_breaking_event_shown_as_its_first(self):
        self.store([(QUAKE[0], "a", 0), (QUAKE[1], "b", 5), (QUAKE[2], "c", 9), ("Council approves bike lanes", "d", 3)])
        self.assertEqual(self.feed.mark_breaking(NOW), 1)
        self.assertEqual(self.flagged(), [QUAKE[0]])

    def test_two_outlets_are_not_enough_by_default_but_the_threshold_is_adjustable(self):
        self.store([(QUAKE[0], "a", 0), (QUAKE[1], "b", 5)])
        self.assertEqual(self.feed.mark_breaking(NOW), 0)
        self.assertEqual(self.feed.mark_breaking(NOW, min_outlets=2), 1)

    def test_a_marker_alone_is_not_enough_it_needs_two_outlets(self):
        self.store([("BREAKING: " + QUAKE[0], "a", 0)])
        self.assertEqual(self.feed.mark_breaking(NOW), 0)
        self.store([(QUAKE[1], "b", 4)])
        self.assertEqual(self.feed.mark_breaking(NOW), 1)

    def test_an_event_older_than_the_window_or_already_a_story_is_not_breaking(self):
        from aggregator.models import Story
        self.db.session.add(Story(title="Magnitude 6.8 earthquake strikes off the coast of Japan",
                                  created_at=NOW - timedelta(hours=5)))
        self.db.session.commit()
        self.store([(QUAKE[0], "a", 0), (QUAKE[1], "b", 5), (QUAKE[2], "c", 9)])
        self.assertEqual(self.feed.mark_breaking(NOW), 0)
        self.assertEqual(self.feed.mark_breaking(NOW + timedelta(hours=14)), 0)

    def test_junk_is_stored_by_nobody_and_counted_by_nobody(self):
        from aggregator.models import IngestionBlock
        self.db.session.add(IngestionBlock(kind="title_keyword", pattern="earthquake", is_active=True))
        self.db.session.commit()
        self.store([(QUAKE[0], "a", 0), (QUAKE[1], "b", 5), (QUAKE[2], "c", 9)])
        self.assertEqual(self.feed.mark_breaking(NOW), 0)

    # -- polling -----------------------------------------------------------

    def _feeds(self, *urls):
        from aggregator.models import RssFeed
        for url in urls:
            self.db.session.add(RssFeed(url=url, bucket="general", enabled=True))
        self.db.session.add(RssFeed(url="https://off.example/rss", bucket="general", enabled=False))
        self.db.session.add(RssFeed(url="https://oped.example/rss", bucket="op_ed", enabled=True))
        self.db.session.commit()

    def test_poll_reads_general_feeds_and_skips_google_news_ones(self):
        self._feeds("https://a.example/rss", "https://news.google.com/rss/search?q=site:cnn.com")
        seen = []

        def read(url, etag, modified, body_hash):
            seen.append(url)
            return ([{"title": "Storm nears coast", "url": "https://a.example/1", "source_name": "A",
                      "published_at": NOW - timedelta(minutes=5), "image_url": None}], "e1", None, "h1")

        with mock.patch.object(self.feed, "read_headlines", side_effect=read):
            metrics = self.feed.poll_feeds(NOW)
        self.assertEqual(seen, ["https://a.example/rss"])
        self.assertEqual((metrics["feeds"], metrics["new"], metrics["failed"]), (1, 1, 0))
        self.assertEqual(self.feed._validators["https://a.example/rss"], ("e1", None, "h1"))

    def test_a_failing_or_unchanged_feed_does_not_stop_the_poll(self):
        self._feeds("https://a.example/rss", "https://b.example/rss")

        def read(url, *args):
            if "a.example" in url:
                raise RuntimeError("timeout")
            return None, "e", None, "h"

        with mock.patch.object(self.feed, "read_headlines", side_effect=read):
            metrics = self.feed.poll_feeds(NOW)
        self.assertEqual((metrics["failed"], metrics["unchanged"], metrics["new"]), (1, 1, 0))

    def test_the_job_does_nothing_while_off_and_polls_when_the_interval_has_passed(self):
        with mock.patch.object(self.feed, "poll_feeds", return_value={}) as poll:
            self.assertIsNone(self.feed.run_if_due(1000.0))
            poll.assert_not_called()
            self.breaking.save({"enabled": True})
            self.feed.run_if_due(2000.0)
            self.feed.run_if_due(2060.0)        # a minute later: not due (10-minute default)
            self.feed.run_if_due(2000.0 + 596)  # due: the job's own jitter is allowed for
            self.assertEqual(poll.call_count, 2)
            self.breaking.save({"poll_minutes": 1})
            self.feed.run_if_due(2000.0 + 660)
            self.assertEqual(poll.call_count, 3)

    def test_off_still_clears_out_old_entries_hourly(self):
        with mock.patch.object(self.breaking, "prune") as prune:
            self.feed.run_if_due(1000.0)
            self.feed.run_if_due(1060.0)
            self.feed.run_if_due(5000.0)
        self.assertEqual(prune.call_count, 2)

    # -- reading one feed ----------------------------------------------------

    RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>The Daily Wire Service</title>'
           b'<item><title>Storm nears coast</title><link>https://a.example/1</link>'
           b'<pubDate>Sun, 06 Dec 2026 11:50:00 GMT</pubDate></item>'
           b'<item><title></title><link>https://a.example/2</link></item></channel></rss>')

    def _response(self, status=200, body=RSS, headers=None):
        return SimpleNamespace(status_code=status, content=body, headers=headers or {"ETag": "abc"},
                               raise_for_status=lambda: None)

    def test_read_headlines_is_conditional_and_skips_unchanged_bodies(self):
        session = mock.Mock()
        with mock.patch.object(self.feed, "_http", return_value=session):
            session.get.return_value = self._response()
            articles, etag, _, digest = self.feed.read_headlines("https://a.example/rss")
            self.assertEqual([a["title"] for a in articles], ["Storm nears coast"])
            self.assertEqual(etag, "abc")
            session.get.return_value = self._response(304)
            self.assertEqual(self.feed.read_headlines("https://a.example/rss", etag, None, digest)[0], None)
            self.assertEqual(session.get.call_args.kwargs["headers"]["If-None-Match"], "abc")
            session.get.return_value = self._response()
            self.assertIsNone(self.feed.read_headlines("https://a.example/rss", "old", None, digest)[0])


class SettingsPageTests(DatabaseBase):
    def _admin(self):
        return mock.patch("aggregator.permissions.current_user",
                          SimpleNamespace(is_authenticated=True, has_role=lambda minimum: True))

    def test_the_page_is_admin_only(self):
        reader = SimpleNamespace(is_authenticated=True, has_role=lambda minimum: minimum == "reader")
        with mock.patch("aggregator.permissions.current_user", reader):
            self.assertEqual(self.app.test_client().get("/admin/settings/breaking").status_code, 403)
            self.assertEqual(self.app.test_client().post("/admin/settings/breaking", data={}).status_code, 403)

    def test_saving_and_resetting(self):
        with self._admin():
            client = self.app.test_client()
            page = client.get("/admin/settings/breaking")
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"Poll for breaking news", page.data)
            client.post("/admin/settings/breaking", data={
                "enabled": "true", "poll_minutes": "7", "min_outlets": "4", "span_minutes": "60"})
            self.assertEqual(self.breaking.current(),
                             {"enabled": True, "catch_up": False, "poll_minutes": 7, "min_outlets": 4, "span_minutes": 60})
            bad = client.post("/admin/settings/breaking", data={"poll_minutes": "0"}, follow_redirects=True)
            self.assertIn("whole number from 1 to 1440".encode(), bad.data)
            self.assertEqual(self.breaking.current()["poll_minutes"], 7)
            client.post("/admin/settings/breaking", data={"reset": "true"})
            self.assertEqual(self.breaking.current()["enabled"], False)


if __name__ == "__main__":
    unittest.main()
