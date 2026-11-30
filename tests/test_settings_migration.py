"""The extracted migration must follow a real revision in this branch."""
from pathlib import Path
from alembic.script import ScriptDirectory


def test_saved_settings_migration_follows_a_real_revision_and_there_is_one_head():
    root = Path(__file__).resolve().parents[1]
    script = ScriptDirectory(str(root/'migrations'))
    assert len(script.get_heads()) == 1
    assert script.get_revision('d3b8f6a1e2c9').down_revision == 'b8d2e4f6a901'
