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
        # The tests use small fixed ids. If a database already holds any of
        # them it is not a scratch database, so skip instead of touching it.
        from aggregator.models import Article, Story
        ids = range(1, 10)
        if Story.query.filter(Story.id.in_(ids)).count() or Article.query.filter(Article.id.in_(ids)).count():
            db.session.remove()
            self.ctx.pop()
            self.skipTest("the test database already has stories or articles with ids 1-9")
        # Only rows this test created (recorded after they are saved) are
        # removed afterwards.
        self.story_ids, self.article_ids = set(), set()

    def tearDown(self):
        from aggregator import db
        from aggregator.models import Article, Story
        db.session.rollback()
        if self.article_ids:
            Article.query.filter(Article.id.in_(self.article_ids)).delete(synchronize_session=False)
        if self.story_ids:
            Story.query.filter(Story.id.in_(self.story_ids)).delete(synchronize_session=False)
        db.session.commit()
        db.session.remove()
        self.ctx.pop()

    def add(self, story_id, title, article_id, seed, age_days=0):
        from aggregator import db
        from aggregator.models import Article, Story
        story = db.session.get(Story, story_id)
        created_story = story is None
        if created_story:
            story = Story(id=story_id, title=title, created_at=datetime.utcnow() - timedelta(days=age_days))
            db.session.add(story)
        db.session.add(Article(id=article_id, title=title, url=f"https://x.example/{article_id}",
                               story_id=story_id, embedding=_vec(seed), content="c"))
        db.session.commit()
        if created_story:
            self.story_ids.add(story_id)
        self.article_ids.add(article_id)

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


    def test_tied_stories_are_ordered_by_article_count_then_latest_article(self):
        from aggregator import db
        from aggregator.models import Article
        from news_fetcher.story_grouper import pick_by_priority
        title = "Senate passes sweeping infrastructure spending bill Friday night"
        self.add(1, title, 1, seed=1)
        self.add(2, title, 2, seed=2)
        self.add(2, title, 3, seed=3)
        self.add(3, title, 4, seed=4)
        now = datetime.utcnow()
        for article_id, days in ((1, 0), (2, 5), (3, 6), (4, 1)):
            db.session.get(Article, article_id).date = now - timedelta(days=days)
        db.session.commit()
        pool = self.load()
        self.assertEqual(pool.article_stats(pool.get(2))[0], 2)
        # Story 2 has the most articles; of 1 and 3 (one each) story 3's is newer.
        self.assertEqual(pick_by_priority([pool.get(1), pool.get(2), pool.get(3)], pool).id, 2)
        self.assertEqual(pick_by_priority([pool.get(3), pool.get(1)], pool).id, 1)
