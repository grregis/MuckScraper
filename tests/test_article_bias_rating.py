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
            score = bias.get_article_bias_from_llm("A headline", content)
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
