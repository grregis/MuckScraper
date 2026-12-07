"""Rate bias: how the article is shown to the model and how its reply is read."""
import importlib.util
import unittest
from pathlib import Path
from unittest import mock

from news_fetcher import outlet_bias_llm as bias

MIGRATION = (Path(__file__).resolve().parent.parent / "migrations" / "versions"
             / "e3b9d4a7c1f8_article_lean_prompt.py")


class ParseBiasScoreTests(unittest.TestCase):
    def test_bare_number_and_the_lean_line(self):
        self.assertEqual(bias._parse_bias_score("3", "x"), 3)
        self.assertEqual(bias._parse_bias_score("LEAN: 4\nWHY: Quotes only one side.", "x"), 4)

    def test_wrapped_replies(self):
        for raw in ("**2**", "Rating: 2.", "2/5", "  lean:  2  ", "LEAN: **2**\nWHY: x"):
            self.assertEqual(bias._parse_bias_score(raw, "x"), 2, raw)

    def test_unknown_and_junk_are_none(self):
        for raw in (None, "", "unknown", "LEAN: unknown\nWHY: Too short.", "no idea",
                    "6", "0", "3.5", "WHY: 4 sources quoted"):
            self.assertIsNone(bias._parse_bias_score(raw, "x"), raw)

    def test_why_line_is_not_read_as_the_score(self):
        self.assertEqual(bias._parse_bias_score("WHY: 4 sources\nLEAN: 2", "x"), 2)


class ArticleRatingPromptTests(unittest.TestCase):
    def _rate(self, content, reply="LEAN: 2\nWHY: x"):
        seen = {}

        def render(key, **kwargs):
            seen.update(kwargs)
            return "prompt"

        with mock.patch.object(bias, "render_prompt", side_effect=render), \
                mock.patch.object(bias, "_ask_ollama", return_value=reply):
            score, _reason = bias.get_article_bias_from_llm("A headline", content)
        return score, seen["article_text"]

    def test_model_reads_far_more_than_the_lede(self):
        score, text = self._rate("word " * 2000)
        self.assertEqual(score, 2)
        self.assertGreater(len(text), 3500)
        self.assertLessEqual(len(text), bias.ARTICLE_TEXT_CHARS + 100)

    def test_whitespace_is_collapsed_and_title_always_sent(self):
        _, text = self._rate("one\n\n\ntwo    three")
        self.assertIn("Title: A headline", text)
        self.assertIn("one two three", text)

    def test_title_only_still_rates(self):
        score, text = self._rate(None, reply="3")
        self.assertEqual(score, 3)
        self.assertEqual(text, "Title: A headline")


class PromptMigrationTests(unittest.TestCase):
    def test_migration_text_matches_the_seeded_default(self):
        from aggregator.seed_defaults import PROMPT_OUTLET_BIAS_BY_ARTICLE
        spec = importlib.util.spec_from_file_location("lean_prompt_migration", MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.OUTLET_BIAS_BY_ARTICLE, PROMPT_OUTLET_BIAS_BY_ARTICLE)


if __name__ == "__main__":
    unittest.main()


class ModelLeanIsKeptApartTests(unittest.TestCase):
    """2026-12-06 (Regis): Rate bias stores the model's reading of the article
    in model_lean / model_lean_reason and never overwrites bias_score, which is
    the outlet's rating and what the balance counts use."""

    def test_reason_line_is_read(self):
        self.assertEqual(bias.parse_lean_reason("LEAN: 2\nWHY: Quotes only Democratic officials."),
                         "Quotes only Democratic officials.")
        self.assertIsNone(bias.parse_lean_reason("3"))

    def test_button_keeps_the_outlets_rating(self):
        import os
        from flask.sessions import SecureCookieSessionInterface
        from werkzeug.test import Client
        from werkzeug.wrappers import Response
        from aggregator import create_app, db
        from aggregator.models import Article, Outlet, User
        with mock.patch.dict(os.environ, {"DATABASE_URL": "sqlite://", "SECRET_KEY": "lean-test"}):
            app = create_app()
        app.config["WTF_CSRF_ENABLED"] = False
        with app.app_context():
            db.create_all()
            outlet = Outlet(name="Daily", url="https://daily.example", description="x", bias_score=3)
            user = User(username="s", email="s@example.com", role="scraper")
            user.set_password("pw-pw-pw-pw")
            db.session.add_all([outlet, user]); db.session.flush()
            article = Article(title="A story", url="https://daily.example/a", outlet_id=outlet.id,
                              bias_score=3, content="<p>text</p>")
            db.session.add(article); db.session.commit()
            aid, uid = article.id, user.id
        cookie = SecureCookieSessionInterface().get_signing_serializer(app).dumps({"_user_id": str(uid), "_fresh": True})
        client = Client(app, Response); client.set_cookie("session", cookie)
        with mock.patch.object(bias, "get_article_bias_from_llm", return_value=(2, "Frames it as a win for one side.")):
            client.post(f"/admin/rate-article/{aid}", base_url="http://localhost")
        with app.app_context():
            a = db.session.get(Article, aid)
            self.assertEqual(a.bias_score, 3)
            self.assertEqual(a.model_lean, 2)
            self.assertEqual(a.model_lean_reason, "Frames it as a win for one side.")
            self.assertIsNotNone(a.model_lean_at)
            db.session.remove(); db.drop_all()
