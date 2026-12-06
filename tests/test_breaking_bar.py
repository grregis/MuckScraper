"""The Breaking News bar on Headlines (templates/_breaking_bar.html,
public.breaking_bar). Runs on the in-memory SQLite the suite uses."""
import os
import unittest
from datetime import datetime, timedelta
from unittest import mock


class BreakingBarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from aggregator import create_app
        with mock.patch.dict(os.environ, {"SECRET_KEY": "bar-test", "DATABASE_URL": "sqlite://"}):
            cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, PUBLIC_READ_ACCESS=True)

    def setUp(self):
        from aggregator import db
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        os.environ.pop("BREAKING_NEWS_ENABLED", None)
        self.db = db
        self.client = self.app.test_client()

    def tearDown(self):
        from aggregator.models import AppSetting, Edition, FeedEntry
        self.db.session.rollback()
        for model in (FeedEntry, AppSetting, Edition):
            model.query.delete()
        self.db.session.commit()
        self.db.session.remove()
        self.ctx.pop()

    def add(self, title, source, minutes_ago, breaking=True, link=None):
        from aggregator.models import FeedEntry
        published = datetime.utcnow() - timedelta(minutes=minutes_ago)
        entry = FeedEntry(url=link or f"https://{source}.example/{title[:8]}", link=link or f"https://{source}.example/{title[:8]}",
                          title=title, source_name=source, published_at=published, is_breaking=breaking)
        self.db.session.add(entry)
        self.db.session.commit()
        return entry

    def turn_on(self):
        from aggregator import breaking
        breaking.save({"enabled": True})

    def test_the_newest_three_breaking_entries_in_the_last_12_hours(self):
        from aggregator import breaking
        self.turn_on()
        for i, minutes in enumerate((300, 10, 60, 30, 13 * 60)):
            self.add(f"Event {i}", f"o{i}", minutes)
        self.add("Not breaking", "x", 1, breaking=False)
        self.assertEqual([e.title for e in breaking.bar_entries()], ["Event 1", "Event 3", "Event 2"])

    def test_nothing_while_it_is_off(self):
        from aggregator import breaking
        self.add("Event", "a", 5)
        self.assertEqual(breaking.bar_entries(), [])
        page = self.client.get("/headlines")
        self.assertNotIn(b'id="breaking-bar"', page.data)
        self.assertEqual(self.client.get("/headlines/breaking").data, b"")

    def test_headlines_shows_the_bar_with_links_to_the_outlets(self):
        self.turn_on()
        self.add("Earthquake strikes off Japan", "The Wire", 12, link="https://wire.example/quake")
        page = self.client.get("/headlines").data.decode()
        self.assertIn('id="breaking-bar"', page)
        self.assertIn('href="https://wire.example/quake" target="_blank" rel="noopener noreferrer">Earthquake strikes off Japan', page)
        self.assertIn("<strong>The Wire</strong> · 12m", page)

    def test_no_bar_when_nothing_is_breaking_but_the_page_keeps_watching(self):
        self.turn_on()
        page = self.client.get("/headlines").data.decode()
        self.assertNotIn('id="breaking-bar"', page)
        self.assertIn("const tracked = true;", page)

    def test_the_fragment_is_what_the_page_refreshes_in_place(self):
        self.turn_on()
        self.assertEqual(self.client.get("/headlines/breaking").data, b"")
        self.add("Earthquake strikes off Japan", "The Wire", 90)
        html = self.client.get("/headlines/breaking").data.decode()
        self.assertTrue(html.lstrip().startswith("<section"))
        self.assertIn("Earthquake strikes off Japan", html)
        self.assertIn("<strong>The Wire</strong> · 1h", html)

    def test_a_past_edition_has_no_bar(self):
        from aggregator.models import Edition
        self.turn_on()
        self.add("Earthquake strikes off Japan", "The Wire", 12)
        old = Edition(edition_type="morning", date=datetime.utcnow().date() - timedelta(days=2), published=True,
                      created_at=datetime.utcnow() - timedelta(days=2))
        new = Edition(edition_type="morning", date=datetime.utcnow().date(), published=True)
        self.db.session.add_all([old, new])
        self.db.session.commit()
        self.assertIn(b'id="breaking-bar"', self.client.get("/headlines").data)
        past = self.client.get(f"/headlines?edition={old.id}").data
        self.assertNotIn(b'id="breaking-bar"', past)
        self.assertIn(b"const tracked = false;", past)


if __name__ == "__main__":
    unittest.main()
