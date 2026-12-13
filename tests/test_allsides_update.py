"""Updating outlet ratings by pasting the AllSides list (Settings › AllSides
ratings; news_fetcher/allsides_lookup.py). In-memory SQLite."""
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from news_fetcher import allsides_lookup as al

# Two shapes a copied page can take: name and rating on one line (a table),
# or on separate lines with counts and labels around them.
TWO_LINES = """AllSides Media Bias Ratings
Showing 1-6 of 6
ABC News (Online)
AllSides Rating: Lean Left
1,234 agree / 567 disagree
Community feedback
Fox News Digital
Right
Rating: Right
New York Times (Opinion)
Left
New York Times (News)
Lean Left
Center for American Progress
Left
Some Mixed Outlet
Mixed
Lean Right
"""
TABLE = "News Source\tRating\nReuters\tCenter\nThe Guardian\tLean Left\nCNN Digital\tLean Left\nReuters\tLeft\n"


class ParseTests(unittest.TestCase):
    def test_name_and_rating_on_separate_lines(self):
        parsed = al.parse_paste(TWO_LINES)
        self.assertEqual(parsed["entries"], [("ABC News (Online)", 2), ("Fox News Digital", 5),
                                             ("New York Times (News)", 2), ("Center for American Progress", 1)])
        self.assertEqual(parsed["opinion"], ["New York Times (Opinion)"])
        self.assertEqual(parsed["mixed"], ["Some Mixed Outlet"])
        self.assertEqual(parsed["orphans"], 1)          # the last "Lean Right" has no name before it

    def test_table_rows_and_first_rating_wins(self):
        parsed = al.parse_paste(TABLE)
        self.assertEqual(parsed["entries"], [("Reuters", 3), ("The Guardian", 2), ("CNN Digital", 2)])
        self.assertEqual(parsed["conflicts"], ["Reuters"])

    def test_type_column_is_dropped_and_non_news_left_out(self):
        # What a copy of the allsides.com ratings table gives (2026-12-11).
        paste = ("News Source\tType\tBias Rating\tDo you agree?\n"
                 "ABC News (Online)\tNews Media\tLean Left\tagree\tdisagree\n"
                 "Some Columnist\tAuthor\tRight\n"
                 "Fox\tNews Media\tRight\tagree\tdisagree\n"
                 "BBC News News Media\nCenter\n"
                 "Heritage Foundation Think Tank / Policy Group\nRight\n")
        parsed = al.parse_paste(paste)
        self.assertEqual(parsed["entries"], [("ABC News (Online)", 2), ("Fox", 5), ("BBC News", 3)])
        self.assertEqual(parsed["not_news"], ["Some Columnist", "Heritage Foundation"])

    def test_a_real_copy_of_the_ratings_page(self):
        # Pasted by Regis from allsides.com on 2026-12-11 (excerpt).
        path = os.path.join(os.path.dirname(__file__), "allsides_paste_sample.txt")
        parsed = al.parse_paste(open(path, encoding="utf-8").read())
        self.assertEqual(parsed["entries"], [
            ("ABC News (Online)", 2), ("Associated Press Fact Check", 2), ("Semafor", 2), ("The Daily Caller", 4), ("The Guardian", 1), ("The Hill", 3),
            ("The Washington Post", 2), ("USA TODAY", 2), ("Wall Street Journal (News)", 3),
            ("Washington Times", 4)])
        self.assertEqual(parsed["opinion"], ["Wall Street Journal (Opinion)"])
        self.assertEqual(parsed["orphans"], 0)

    def test_empty_and_junk(self):
        self.assertEqual(al.parse_paste("")["entries"], [])
        self.assertEqual(al.parse_paste("hello\nworld\n123")["entries"], [])

    def test_name_key_matches_allsides_spellings(self):
        for allsides, ours in (("CNN Digital", "CNN"), ("ABC News (Online)", "ABC News"),
                               ("The Guardian", "Guardian"), ("New York Times (News)", "New York Times"),
                               ("NPR (Online News)", "NPR"), ("Fox News Digital", "Fox News"),
                               ("Wall Street Journal (News)", "WSJ"), ("PBS NewsHour", "PBS News")):
            self.assertEqual(al.name_key(allsides), al.name_key(ours), allsides)
        self.assertNotEqual(al.name_key("Fox Business"), al.name_key("Fox News"))


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from aggregator import create_app
        with mock.patch.dict(os.environ, {"SECRET_KEY": "allsides-test", "DATABASE_URL": "sqlite://"}):
            cls.app = create_app()
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)

    def setUp(self):
        from aggregator import db
        from datetime import date
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        al.invalidate_cache()
        self.db = db
        # A small fixed list and date, so updating the real list from
        # allsides.com never breaks these tests.
        self._patches = [mock.patch.object(al, "ALLSIDES_BIAS", {"CNN": 2, "Reuters": 3, "Fox News": 5}),
                         mock.patch.object(al, "BUILTIN_RATINGS_DATE", date(2026, 4, 1))]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.db.session.remove()
        self.db.drop_all()
        al.invalidate_cache()
        self.ctx.pop()

    def _outlets(self):
        from aggregator.models import Article, Outlet
        cnbc = Outlet(name="CNBC", bias_score=4.0, bias_source=None)
        cnn = Outlet(name="CNN", bias_score=2.0, bias_source="allsides", allsides_bias_score=2.0)
        self.db.session.add_all([cnbc, cnn])
        self.db.session.flush()
        self.db.session.add(Article(title="Markets", url="https://cnbc.example/1", source="CNBC",
                                    outlet_id=cnbc.id, bias_score=4.0))
        self.db.session.commit()

    def test_plan_files_under_our_name_and_shows_current_rating(self):
        self._outlets()
        rows = al.plan_update([("CNBC", 3), ("CNN Digital", 2), ("Brand New Outlet", 4)],
                              {"CNBC": 4.0, "CNN": 2.0})
        by = {r["allsides"]: r for r in rows}
        self.assertEqual((by["CNBC"]["ours"], by["CNBC"]["old"], by["CNBC"]["in_db"]), ("CNBC", 4, True))
        self.assertEqual((by["CNN Digital"]["ours"], by["CNN Digital"]["old"]), ("CNN", 2))
        self.assertEqual((by["Brand New Outlet"]["in_db"], by["Brand New Outlet"]["old"]), (False, None))

    def test_saved_ratings_win_over_the_list_and_reset_the_timer(self):
        from aggregator.models import AppSetting
        self.assertEqual(al.get_allsides_score("Reuters"), 3.0)
        self.assertTrue(al.update_status()["due"])
        now = datetime(2026, 12, 11, 12, 0)
        al.save_update([{"allsides": "Reuters", "ours": "Reuters", "old": 3, "new": 2, "in_db": True}], now=now)
        self.db.session.commit()
        self.assertEqual(al.get_allsides_score("Reuters"), 2.0)
        self.assertEqual(AppSetting.query.get("last_allsides_sync").value, now.isoformat())
        status = al.update_status(now=now + timedelta(days=29))
        self.assertFalse(status["due"])
        self.assertEqual((status["pasted"], status["changed"]), (1, 1))
        self.assertTrue(al.update_status(now=now + timedelta(days=30))["due"])

    def _admin(self):
        return mock.patch("aggregator.permissions.current_user",
                          SimpleNamespace(is_authenticated=True, has_role=lambda minimum: True))

    def test_page_is_admin_only(self):
        reader = SimpleNamespace(is_authenticated=True, has_role=lambda minimum: minimum == "reader")
        with mock.patch("aggregator.permissions.current_user", reader):
            client = self.app.test_client()
            self.assertEqual(client.get("/admin/settings/allsides").status_code, 403)
            self.assertEqual(client.post("/admin/settings/allsides", data={"paste": TABLE}).status_code, 403)

    def test_preview_changes_nothing_and_apply_queues_the_update(self):
        from aggregator.models import AppSetting, Article, Outlet
        from news_fetcher import allsides_apply
        self._outlets()
        with self._admin(), mock.patch.dict(os.environ, {"SECRET_KEY": "allsides-test", "DATABASE_URL": "sqlite://"}):
            client = self.app.test_client()
            page = client.get("/admin/settings/allsides")
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"allsides.com/media-bias/ratings", page.data)
            self.assertIn(b"Update due", page.data)
            preview = client.post("/admin/settings/allsides", data={"paste": "CNBC\tCenter\nCNN Digital\tLean Left\n"})
            self.assertEqual(preview.status_code, 200)
            self.assertIn(b"Apply these ratings", preview.data)
            self.assertIsNone(AppSetting.query.get(al.RATINGS_SETTING))
            client.post("/admin/settings/allsides", data={"paste": "CNBC\tCenter\nCNN Digital\tLean Left\n",
                                                          "action": "apply"})
            # Saved and queued; the outlets wait for the scheduler.
            self.assertEqual(allsides_apply.status()["state"], "pending")
            self.assertEqual(Outlet.query.filter_by(name="CNBC").one().bias_score, 4.0)
            self.assertIn(b"Queued", client.get("/admin/settings/allsides").data)
            # The scheduler's check runs it.
            self.assertEqual(allsides_apply.run_pending(), 1)          # CNBC; CNN already matched
            self.assertIsNone(allsides_apply.run_pending())            # nothing left queued
            self.assertIn(b"1 outlet and their articles updated", client.get("/admin/settings/allsides").data)
        cnbc = Outlet.query.filter_by(name="CNBC").one()
        self.assertEqual((cnbc.bias_score, cnbc.bias_source), (3.0, "allsides"))
        self.assertEqual(Article.query.one().bias_score, 3.0)
        self.assertFalse(al.update_status()["due"])
        self.assertEqual(al.update_status()["outlets_updated"], 1)

    def test_apply_queue_errors_restarts_and_reruns(self):
        from news_fetcher import allsides_apply
        allsides_apply.request_apply()

        def broken():
            raise RuntimeError("database went away")
        self.assertIsNone(allsides_apply.run_pending(sync=broken))
        self.assertEqual(allsides_apply.status()["state"], "error")
        # A scheduler restart mid-run queues it again.
        allsides_apply._save({"state": "running", "requested_at": "2026-12-11T10:00:00"})
        allsides_apply.mark_interrupted_at_startup()
        self.assertEqual(allsides_apply.status()["state"], "pending")
        # A new paste while one runs: it runs again afterwards.
        calls = []

        def sync_with_new_paste():
            calls.append(1)
            if len(calls) == 1:
                allsides_apply.request_apply()
            return 2
        self.assertEqual(allsides_apply.run_pending(sync=sync_with_new_paste), 2)
        self.assertEqual(allsides_apply.status()["state"], "pending")
        self.assertEqual(allsides_apply.run_pending(sync=sync_with_new_paste), 2)
        self.assertEqual(allsides_apply.status()["state"], "done")

    def test_as_of_is_the_newer_of_the_built_in_list_and_the_paste(self):
        from datetime import date
        from aggregator.filters import allsides_as_of_text
        self.assertEqual(al.ratings_as_of(), date(2026, 4, 1))
        self.assertEqual(allsides_as_of_text(), "Apr 1, 2026")
        status = al.update_status(now=datetime(2026, 4, 20))
        self.assertFalse(status["due"]); self.assertEqual(status["next_in"], 11)
        self.assertTrue(al.update_status(now=datetime(2026, 5, 1))["due"])
        al.save_update([{"allsides": "Reuters", "ours": "Reuters", "old": 3, "new": 3, "in_db": True}],
                       now=datetime(2026, 12, 11, 7, 30))
        self.db.session.commit()
        self.assertEqual(al.ratings_as_of(), date(2026, 12, 11))
        self.assertEqual(allsides_as_of_text(), "Dec 11, 2026")
        with mock.patch.object(al, "BUILTIN_RATINGS_DATE", date(2027, 1, 5)):
            al.invalidate_cache()
            self.assertEqual(al.ratings_as_of(), date(2027, 1, 5))   # a newer built-in list wins

    def test_admin_tools_and_menu_say_when_an_update_is_due(self):
        with self._admin(), mock.patch.object(al, "BUILTIN_RATINGS_DATE", datetime.utcnow().date() - timedelta(days=45)):
            al.invalidate_cache()
            tools = self.app.test_client().get("/admin/tools").data
            self.assertIn(b"AllSides ratings", tools)
            self.assertIn(b"Update due", tools)
            self.assertIn(b">DUE<", self.app.test_client().get("/admin/settings/breaking").data)
        with self._admin(), mock.patch.object(al, "BUILTIN_RATINGS_DATE", datetime.utcnow().date()):
            al.invalidate_cache()
            tools = self.app.test_client().get("/admin/tools").data
            self.assertIn(b"Up to date", tools)
            self.assertNotIn(b">DUE<", self.app.test_client().get("/admin/settings/breaking").data)

    def test_nothing_found_says_so(self):
        with self._admin():
            page = self.app.test_client().post("/admin/settings/allsides", data={"paste": "just some text"})
        self.assertIn(b"No ratings found", page.data)
