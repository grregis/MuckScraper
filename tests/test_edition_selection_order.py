"""Edition selection (2026-12-17): the larger story wins a same-event match,
and the top 10 needs coverage from two sides. Pure functions, no database."""

import unittest
from datetime import datetime
from types import SimpleNamespace

from news_fetcher.fetch_and_store_articles import edition_publish as ep


def story(story_id, group=None, size=0, sides=()):
    return SimpleNamespace(id=story_id, group=group, size=size, sides=sides)


def same_group(a, b):
    return a.group is not None and a.group == b.group


def ids(pairs):
    return [pair[0].id for pair in pairs]


class PreferLargerSameEventTests(unittest.TestCase):
    def run_it(self, stories):
        return ep.prefer_larger_same_event_stories(
            [(s, False) for s in stories], size=lambda s: s.size, look_duplicate=same_group)

    def test_larger_later_story_takes_the_first_slot(self):
        # ed. 857: India deal (15) ranked above the G20 story (65)
        india, other, g20 = story(1, "g20", 15), story(2), story(3, "g20", 65)
        result, swaps = self.run_it([india, other, g20])
        self.assertEqual(ids(result), [3, 2])
        self.assertEqual([(a.id, b.id) for a, b in swaps], [(1, 3)])

    def test_smaller_later_story_is_left_for_the_selection(self):
        big, small = story(1, "g20", 40), story(2, "g20", 4)
        result, swaps = self.run_it([big, small])
        self.assertEqual(ids(result), [1, 2])
        self.assertEqual(swaps, [])

    def test_tie_keeps_the_ranker_order(self):
        result, swaps = self.run_it([story(1, "x", 5), story(2, "x", 5)])
        self.assertEqual(ids(result), [1, 2])
        self.assertEqual(swaps, [])

    def test_unrelated_stories_unchanged(self):
        result, swaps = self.run_it([story(1, size=3), story(2, size=30), story(3, size=10)])
        self.assertEqual(ids(result), [1, 2, 3])

    def test_chain_of_larger_stories_keeps_the_largest(self):
        result, swaps = self.run_it([story(1, "x", 2), story(2, "x", 10), story(3), story(4, "x", 20)])
        self.assertEqual(ids(result), [4, 3])
        self.assertEqual([(a.id, b.id) for a, b in swaps], [(1, 2), (2, 4)])

    def test_new_article_count_uses_previous_edition_time(self):
        prev = datetime(2026, 12, 15, 12, 0)
        articles = [
            SimpleNamespace(fetched_at=datetime(2026, 12, 15, 11, 0), copy_of_id=None),
            SimpleNamespace(fetched_at=datetime(2026, 12, 15, 13, 0), copy_of_id=None),
            SimpleNamespace(fetched_at=datetime(2026, 12, 15, 14, 0), copy_of_id=5, story_id=1,
                            copy_of=SimpleNamespace(story_id=1)),
        ]
        s = SimpleNamespace(articles=articles)
        self.assertEqual(ep.new_original_article_count(s, prev), 1)
        self.assertEqual(ep.new_original_article_count(s, None), 2)


def rated(*scores):
    return SimpleNamespace(articles=[
        SimpleNamespace(bias_score=score, outlet=None, copy_of_id=None) for score in scores
    ])


class TwoSidesTests(unittest.TestCase):
    def test_one_side_only(self):
        self.assertFalse(ep.story_has_two_sides(rated(5, 4, 5, 5, 4)))
        self.assertFalse(ep.story_has_two_sides(rated(1, 2)))

    def test_two_sides(self):
        self.assertTrue(ep.story_has_two_sides(rated(5, 3)))
        self.assertTrue(ep.story_has_two_sides(rated(1, 4)))

    def test_unrated_articles_do_not_count(self):
        self.assertFalse(ep.story_has_two_sides(rated(5, None, None)))

    def test_outlet_score_used_when_article_has_none(self):
        s = SimpleNamespace(articles=[
            SimpleNamespace(bias_score=None, outlet=SimpleNamespace(bias_score=1), copy_of_id=None),
            SimpleNamespace(bias_score=5, outlet=None, copy_of_id=None),
        ])
        self.assertTrue(ep.story_has_two_sides(s))


class TwoSidedTopTests(unittest.TestCase):
    def order(self, flags, top=10):
        ranked = [(story(i + 1, sides=flag), False) for i, flag in enumerate(flags)]
        return ids(ep.order_with_two_sided_top(ranked, has_two_sides=lambda s: s.sides, top=top))

    def test_one_sided_story_moves_below_the_top(self):
        # ed. 859: a 0/0/5 story at #2
        flags = [True, False] + [True] * 18
        result = self.order(flags)
        self.assertEqual(result[:10], [1, 3, 4, 5, 6, 7, 8, 9, 10, 11])
        self.assertEqual(result[10], 2)
        self.assertEqual(len(result), 20)

    def test_one_sided_below_the_top_stays_put(self):
        flags = [True] * 12 + [False] + [True] * 7
        self.assertEqual(self.order(flags), list(range(1, 21)))

    def test_best_one_sided_fill_when_too_few_two_sided(self):
        flags = [False, True, False, False, True]
        self.assertEqual(self.order(flags, top=4), [1, 2, 3, 5, 4])

    def test_short_edition(self):
        self.assertEqual(self.order([False, True]), [1, 2])


if __name__ == "__main__":
    unittest.main()
