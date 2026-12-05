"""The recent-story pool (news_fetcher/recent_pool.py) gives the same answers
as the plain loops it replaced."""
import random
import re
import string
from types import SimpleNamespace

import numpy as np
import pytest

from news_fetcher import recent_pool, story_grouper

RNG_SEED = 1234


def _vocab(n=400, seed=RNG_SEED):
    rng = random.Random(seed)
    return [''.join(rng.choices(string.ascii_lowercase, k=rng.randint(4, 8))) for _ in range(n)]


def _title(rng, vocab, low=7, high=12):
    # A small vocabulary, so titles share words the way news titles do.
    return ' '.join(rng.choices(vocab, k=rng.randint(low, high))).title()


# -- recent-story pool: title scan -------------------------------------------

def _reference_title_scan(article_title, stories):
    """The loop find_matching_story_with_metadata runs over a list of stories:
    every near duplicate and every overlap candidate, in list order."""
    near_duplicates, overlap = [], []
    for story in stories:
        titles = [story.title] + ([story.headline] if story.headline else [])
        max_shared = 0
        is_near_duplicate = False
        for title in titles:
            shared = story_grouper.shared_title_tokens(article_title, title)
            max_shared = max(max_shared, len(shared))
            if story_grouper.titles_are_near_duplicates(article_title, title):
                is_near_duplicate = True
                break
        if is_near_duplicate:
            near_duplicates.append(story)
        elif max_shared >= 3:
            overlap.append((max_shared, story))
    return near_duplicates, overlap


def _pool_of(stories):
    pool = recent_pool.RecentStories(None, None, [(s.id, s.title, s.headline) for s in stories])
    pool._objects = {s.id: s for s in stories}
    return pool


def test_title_index_finds_what_the_scan_finds():
    rng, vocab = random.Random(RNG_SEED), _vocab(60)
    stories = [SimpleNamespace(id=i + 1, title=_title(rng, vocab),
                               headline=_title(rng, vocab) if rng.random() < 0.5 else None)
               for i in range(400)]
    pool = _pool_of(stories)
    hits = 0
    for _ in range(300):
        article = _title(rng, vocab)
        if rng.random() < 0.3:  # a rewording of a story, so near duplicates occur
            base = rng.choice(stories).title.split()
            article = ' '.join(base[:-1] + [rng.choice(vocab)])
        expected = _reference_title_scan(article, stories)
        got = pool.title_matches(article, story_grouper.titles_are_near_duplicates)
        # The pool visits stories in id order, the list in list order; compare as sets of ids.
        assert sorted(s.id for s in got[0]) == sorted(s.id for s in expected[0])
        assert sorted((n, s.id) for n, s in got[1]) == sorted((n, s.id) for n, s in expected[1])
        hits += bool(expected[0]) or bool(expected[1])
    assert hits > 20  # the comparison was not vacuous


def test_pool_append_makes_a_new_story_matchable():
    pool = _pool_of([SimpleNamespace(id=1, title="Quiet Day At The Zoo Today", headline=None)])
    new = SimpleNamespace(id=2, title="Senate Passes Sweeping Infrastructure Spending Bill Friday", headline=None)
    assert new not in pool
    pool.append(new)
    assert new in pool
    (found,), _ = pool.title_matches("Senate Passes Infrastructure Spending Bill Friday Night",
                                     story_grouper.titles_are_near_duplicates)
    assert found is new


# -- recent-story pool: embeddings -------------------------------------------

def _unit_rows(n, seed=1):
    rows = np.random.default_rng(seed).normal(size=(n, recent_pool.DIM)).astype("float32")
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


def test_embedding_store_best_is_the_highest_cosine():
    store = recent_pool._EmbeddingStore()
    rows = _unit_rows(200)
    for i, row in enumerate(rows):
        store.add(i + 1, 1000 + i // 3, row * 2.5)  # length must not matter
    query = rows[17] + np.random.default_rng(2).normal(scale=0.02, size=recent_pool.DIM).astype("float32")
    story_id, similarity = store.best(query)
    cos = rows @ (query / np.linalg.norm(query))
    assert story_id == 1000 + int(np.argmax(cos)) // 3
    assert similarity == pytest.approx(float(cos.max()), abs=1e-5)
    # the article's own row can be left out, as grouping review needs
    _, with_self = store.best(rows[17])
    _, without_self = store.best(rows[17], exclude_article_id=18)
    assert with_self == pytest.approx(1.0, abs=1e-5) and without_self < 0.5


def test_embedding_store_drops_unsaved_rows_and_survives_growth():
    store = recent_pool._EmbeddingStore()
    for i, row in enumerate(_unit_rows(3000)):
        store.add(i + 1 if i % 2 else None, 5, row)
    assert store.n == 3000
    store.drop_unsaved()
    assert store.n == 1500
    assert set(store.article_ids[:store.n]) == set(range(2, 3001, 2))
