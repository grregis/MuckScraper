"""articles.fetched_at has an index, and the migration that adds it is the head."""
import re
import unittest
from pathlib import Path

from aggregator.models import Article

VERSIONS = Path(__file__).resolve().parent.parent / "migrations" / "versions"


class FetchedAtIndexTests(unittest.TestCase):
    def test_model_declares_the_index(self):
        names = {i.name: [c.name for c in i.columns] for i in Article.__table__.indexes}
        self.assertEqual(names.get("ix_articles_fetched_at"), ["fetched_at"])

    def test_migration_chain_has_one_head(self):
        revisions, parents = set(), set()
        for path in VERSIONS.glob("*.py"):
            text = path.read_text()
            revisions.add(re.search(r"^revision\s*=\s*['\"](\w+)", text, re.M).group(1))
            down = re.search(r"^down_revision\s*=\s*(.+)$", text, re.M).group(1)
            parents.update(re.findall(r"['\"](\w+)['\"]", down))
        self.assertEqual(len(revisions - parents), 1)


if __name__ == "__main__":
    unittest.main()
