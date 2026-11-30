"""The recent-story pool against a database (news_fetcher/recent_pool.py):
it reads stories and article embeddings, picks up articles added later by
id, and notices articles that moved to another story on the full re-read.
Runs against the scratch Postgres named by API_TEST_DATABASE_URL (it removes
the rows it adds) and is skipped without it."""
import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

import numpy as np

TEST_DB = os.environ.get("API_TEST_DATABASE_URL", "")


def _vec(seed):
    v = np.random.default_rng(seed).normal(size=768).astype("float32")
    return (v / np.linalg.norm(v)).tolist()


@unittest.skipUnless(TEST_DB, "API_TEST_DATABASE_URL is not set")
class RecentPoolDbTests(unittest.TestCase):
    def setUp(self):
        from aggregator import create_app, db
        with mock.patch.dict(os.environ, {"DATABASE_URL": TEST_DB, "SECRET_KEY": "test-secret"}):
            self.app = create_app()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        from news_fetcher import recent_pool
        recent_pool.reset()
        self.recent_pool = recent_pool

    def tearDown(self):
        from aggregator import db
        from aggregator.models import Article, Story
        db.session.rollback()
        Article.query.delete()
        Story.query.delete()
        db.session.commit()
        db.session.remove()
        self.ctx.pop()

    def add(self, story_id, title, article_id, seed, age_days=0):
        from aggregator import db
        from aggregator.models import Article, Story
        story = db.session.get(Story, story_id)
        if story is None:
            story = Story(id=story_id, title=title, created_at=datetime.utcnow() - timedelta(days=age_days))
            db.session.add(story)
        db.session.add(Article(id=article_id, title=title, url=f"https://x.example/{article_id}",
                               story_id=story_id, embedding=_vec(seed), content="c"))
        db.session.commit()

    def load(self):
        from aggregator import db
        from aggregator.models import Story
        return self.recent_pool.RecentStories.load(db, Story, 7)

    def test_matches_the_nearest_article_of_the_pool(self):
        self.add(1, "First story about wells", 1, seed=1)
        self.add(2, "Second story about bridges", 2, seed=2)
        self.add(3, "Old story outside the window", 3, seed=3, age_days=30)
        pool = self.load()
        self.assertEqual(len(pool), 2)
        story, similarity = pool.best_embedding_match(_vec(2))
        self.assertEqual(story.id, 2)
        self.assertAlmostEqual(similarity, 1.0, places=4)
        # the old story's article is not in the pool
        story, _ = pool.best_embedding_match(_vec(3))
        self.assertNotEqual(story.id if story else None, 3)

    def test_later_articles_and_moves_are_picked_up(self):
        from aggregator import db
        from aggregator.models import Article
        self.add(1, "First story about wells", 1, seed=1)
        self.add(2, "Second story about bridges", 2, seed=2)
        self.load()
        self.add(2, "Second story about bridges", 3, seed=3)   # a newer article
        pool = self.load()
        story, _ = pool.best_embedding_match(_vec(3))
        self.assertEqual(story.id, 2)
        # Moved to story 1: seen after the full re-read, not before.
        db.session.get(Article, 3).story_id = 1
        db.session.commit()
        story, _ = self.load().best_embedding_match(_vec(3))
        self.assertEqual(story.id, 2)
        self.recent_pool._store.last_full = float("-inf")
        story, _ = self.load().best_embedding_match(_vec(3))
        self.assertEqual(story.id, 1)

    def test_articles_stored_in_the_batch_are_matchable_before_they_have_ids(self):
        self.add(1, "First story about wells", 1, seed=1)
        pool = self.load()
        story = pool.get(1)
        pool.note_article(story, _vec(9))
        found, similarity = pool.best_embedding_match(_vec(9))
        self.assertEqual(found.id, 1)
        self.assertAlmostEqual(similarity, 1.0, places=4)
        pool.finish()
        found, similarity = pool.best_embedding_match(_vec(9))
        self.assertLess(similarity, 0.5)
