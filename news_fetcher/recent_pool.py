"""The recent-story pool that grouping matches each new article against.

Ingestion used to load every Story from the last week as a full ORM object
for each feed batch (summary and deep report text included), then, for every
new article, re-tokenise each story's title and headline and ask Postgres for
the nearest embedding among all those stories' articles. At a few thousand
stories that is most of a pipeline run's CPU, and it all happens under the
store lock (docs/PERFORMANCE.md).

This keeps the same decisions with much less work:

- A batch loads (id, title, headline) rows, not Story objects. Stories that
  matching actually needs are fetched by id on demand.
- Story titles are tokenised once per process, not once per article, and an
  inverted index (token -> stories) finds the few stories that share three or
  more words with the article, instead of testing all of them.
- Article embeddings of the pool stay in one float32 matrix in this process,
  unit length, so the nearest article is one matrix-vector product (cosine
  similarity is then a dot product) instead of a Postgres scan that detoasts
  every 3 KB vector. It is topped up from the database by article id on each
  batch and fully re-read at most every FULL_SYNC_SECONDS, which also picks up
  articles moved between stories or deleted by the grouping review.

Grouping decisions are unchanged: the same title rules over the same stories,
and the same similarity (1 - cosine distance) per story. Where several
stories score the same on the title check, story_grouper.story_priority picks
(most articles, then most recent article, then newest story) in both this pool
and the plain list, so the answer no longer depends on the order stories were
loaded in.
`story_grouper.find_matching_story_with_metadata` still takes a plain list of
Story objects, which it matches the slow way (grouping review, tests).
"""
import logging
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta

import numpy as np

logger = logging.getLogger(__name__)

DIM = 768
# Re-read every (article id, story id) pair this often. Between full reads
# only articles with a higher id than any seen are added.
FULL_SYNC_SECONDS = 600

_lock = threading.Lock()


def _unit(vector):
    arr = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm > 0 else None


class _EmbeddingStore:
    """Unit-length embeddings of articles in the pool's stories."""

    def __init__(self):
        self.vecs = np.zeros((0, DIM), dtype=np.float32)
        self.n = 0
        self.article_ids = np.zeros(0, dtype=np.int64)   # 0 = not stored yet
        self.story_ids = np.zeros(0, dtype=np.int64)
        self.max_id = 0
        self.last_full = float("-inf")

    def _grow(self, need):
        cap = self.vecs.shape[0]
        if self.n + need <= cap:
            return
        new_cap = max(1024, int((self.n + need) * 1.5))
        vecs = np.zeros((new_cap, DIM), dtype=np.float32)
        vecs[:self.n] = self.vecs[:self.n]
        self.vecs = vecs
        for name in ("article_ids", "story_ids"):
            arr = np.zeros(new_cap, dtype=np.int64)
            arr[:self.n] = getattr(self, name)[:self.n]
            setattr(self, name, arr)

    def add(self, article_id, story_id, vector):
        unit = _unit(vector)
        if unit is None or unit.shape[0] != DIM:
            return
        self._grow(1)
        self.vecs[self.n] = unit
        self.article_ids[self.n] = article_id or 0
        self.story_ids[self.n] = story_id
        self.n += 1

    def drop_unsaved(self):
        """Rows added by this process for articles that had no id yet; the
        next sync reads them back with their ids."""
        keep = np.nonzero(self.article_ids[:self.n] != 0)[0]
        self._keep(keep)

    def _keep(self, keep):
        if len(keep) == self.n:
            return
        k = len(keep)
        self.vecs[:k] = self.vecs[keep]
        self.article_ids[:k] = self.article_ids[keep]
        self.story_ids[:k] = self.story_ids[keep]
        self.n = k

    def sync(self, db, story_ids, now=None):
        """Bring the store up to date with the database for `story_ids`."""
        self.drop_unsaved()
        now = time.monotonic()
        ids_pg = "{" + ",".join(str(i) for i in story_ids) + "}"
        if not story_ids:
            self.n = 0
            return
        if now - self.last_full >= FULL_SYNC_SECONDS or self.n == 0:
            rows = db.session.execute(db.text(
                "SELECT id, story_id FROM articles WHERE story_id = ANY((:ids)::int[]) "
                "AND embedding IS NOT NULL"), {"ids": ids_pg}).fetchall()
            want = {int(r[0]): int(r[1]) for r in rows}
            have = {}
            for i in range(self.n):
                have[int(self.article_ids[i])] = i
            # Drop what left the pool or moved story; add what is new.
            keep = [i for aid, i in have.items() if aid in want and want[aid] == int(self.story_ids[i])]
            keep.sort()
            self._keep(np.asarray(keep, dtype=np.int64))
            have_ids = set(int(a) for a in self.article_ids[:self.n])
            missing = [aid for aid in want if aid not in have_ids]
            self.last_full = now
            self._load(db, missing, want)
            self.max_id = max([self.max_id] + list(want))
        else:
            rows = db.session.execute(db.text(
                "SELECT id, story_id FROM articles WHERE id > :after AND story_id = ANY((:ids)::int[]) "
                "AND embedding IS NOT NULL"), {"after": self.max_id, "ids": ids_pg}).fetchall()
            want = {int(r[0]): int(r[1]) for r in rows}
            self._load(db, list(want), want)
            if want:
                self.max_id = max(self.max_id, max(want))

    def _load(self, db, article_ids, story_of):
        for start in range(0, len(article_ids), 2000):
            chunk = article_ids[start:start + 2000]
            rows = db.session.execute(db.text(
                "SELECT id, embedding::text FROM articles WHERE id = ANY((:ids)::int[])"),
                {"ids": "{" + ",".join(str(i) for i in chunk) + "}"}).fetchall()
            for article_id, text in rows:
                try:
                    vector = np.fromstring(text.strip("[]"), dtype=np.float32, sep=",")
                except Exception:
                    continue
                self.add(int(article_id), story_of[int(article_id)], vector)

    def best(self, vector, exclude_article_id=None):
        """(story_id, similarity) of the most similar stored article, or None."""
        unit = _unit(vector)
        if unit is None or self.n == 0:
            return None
        sims = self.vecs[:self.n] @ unit
        if exclude_article_id is not None:
            sims = np.where(self.article_ids[:self.n] == exclude_article_id, -2.0, sims)
        i = int(np.argmax(sims))
        if sims[i] <= -2.0:
            return None
        return int(self.story_ids[i]), float(sims[i])


_store = _EmbeddingStore()
# story id -> (title, headline, title tokens, headline tokens)
_tokens = {}


class RecentStories:
    """Stories created in the last `days`, for matching new articles."""
    is_pool = True

    def __init__(self, db, Story, rows):
        from news_fetcher.story_grouper import normalize_title_tokens
        self._db, self._Story = db, Story
        self._normalize = normalize_title_tokens
        self.ids = []
        self._pos = {}
        self._title_index = defaultdict(list)
        self._head_index = defaultdict(list)
        self._title_tokens = []
        self._head_tokens = []
        self._objects = {}
        seen = set()
        for story_id, title, headline in rows:
            seen.add(story_id)
            self._add(story_id, title, headline)
        # Forget tokens of stories that left the pool.
        for stale in [k for k in _tokens if k not in seen]:
            del _tokens[stale]

    @classmethod
    def load(cls, db, Story, days):
        cutoff = datetime.utcnow() - timedelta(days=days)
        rows = db.session.query(Story.id, Story.title, Story.headline).filter(
            Story.created_at >= cutoff).order_by(Story.id).all()
        pool = cls(db, Story, rows)
        with _lock:
            _store.sync(db, pool.ids)
        return pool

    def _add(self, story_id, title, headline):
        cached = _tokens.get(story_id)
        if cached and cached[0] == title and cached[1] == headline:
            _, _, tt, ht = cached
        else:
            tt = frozenset(self._normalize(title or ""))
            ht = frozenset(self._normalize(headline)) if headline else frozenset()
            _tokens[story_id] = (title, headline, tt, ht)
        pos = len(self.ids)
        self.ids.append(story_id)
        self._pos[story_id] = pos
        self._title_tokens.append(tt)
        self._head_tokens.append(ht)
        for token in tt:
            self._title_index[token].append(pos)
        for token in ht:
            self._head_index[token].append(pos)

    # -- list-like surface used by ingestion --------------------------------
    def __len__(self):
        return len(self.ids)

    def __bool__(self):
        return bool(self.ids)

    def __contains__(self, story):
        return getattr(story, "id", None) in self._pos

    def append(self, story):
        if story.id is not None and story.id not in self._pos:
            self._add(story.id, story.title, story.headline)
            self._objects[story.id] = story

    def __iter__(self):
        """Every story as an object (the slow, list-compatible path)."""
        return iter([self.get(i) for i in self.ids])

    def get(self, story_id):
        story = self._objects.get(story_id)
        if story is None:
            story = self._db.session.get(self._Story, story_id)
            self._objects[story_id] = story
        return story

    # -- matching ----------------------------------------------------------
    def title_matches(self, article_title, near_duplicate):
        """What the title scan of find_matching_story_with_metadata finds:
        ([stories whose title nearly duplicates the article's], the
        [(shared words, story)] overlap candidates), over the same stories.
        The caller settles ties between them with story_grouper.story_priority.
        `near_duplicate(a, b)` is titles_are_near_duplicates."""
        tokens = self._normalize(article_title)
        counts_t, counts_h = defaultdict(int), defaultdict(int)
        for token in tokens:
            for pos in self._title_index.get(token, ()):
                counts_t[pos] += 1
            for pos in self._head_index.get(token, ()):
                counts_h[pos] += 1
        # Stories sharing fewer than three words are neither a near
        # duplicate (needs four) nor an overlap candidate.
        positions = sorted({p for p, c in counts_t.items() if c >= 3} | {p for p, c in counts_h.items() if c >= 3})
        near_duplicates, overlap = [], []
        for pos in positions:
            story = self.get(self.ids[pos])
            titles = [story.title]
            if story.headline:
                titles.append(story.headline)
            max_shared = 0
            is_near_duplicate = False
            for candidate_title in titles:
                shared = len(tokens & self._normalize(candidate_title))
                max_shared = max(max_shared, shared)
                if near_duplicate(article_title, candidate_title):
                    is_near_duplicate = True
                    break
            if is_near_duplicate:
                near_duplicates.append(story)
            elif max_shared >= 3:
                overlap.append((max_shared, story))
        return near_duplicates, overlap

    def article_stats(self, story):
        """(article count, date of the latest article or None) of `story`,
        read with one aggregate query instead of loading its articles."""
        if self._db is None:
            articles = story.articles
            return len(articles), max((a.date for a in articles if a.date), default=None)
        row = self._db.session.execute(self._db.text(
            "SELECT COUNT(*), MAX(date) FROM articles WHERE story_id = :id"), {"id": story.id}).one()
        return int(row[0]), row[1]

    def best_embedding_match(self, embedding, exclude_article_id=None):
        """(story, similarity) of the pool's most similar article, or
        (None, 0.0)."""
        with _lock:
            found = _store.best(embedding, exclude_article_id)
        if not found:
            return None, 0.0
        story_id, similarity = found
        if story_id not in self._pos:
            return None, 0.0
        return self.get(story_id), similarity

    def note_article(self, story, embedding):
        """An article just stored in `story` (not yet flushed, so no id)."""
        if embedding is None or story.id is None:
            return
        with _lock:
            _store.add(None, story.id, embedding)

    def finish(self):
        """After the batch commits: the unsaved rows are read back by id on
        the next sync."""
        with _lock:
            _store.drop_unsaved()


def reset():
    """Forget everything (tests)."""
    global _store
    with _lock:
        _store = _EmbeddingStore()
        _tokens.clear()
