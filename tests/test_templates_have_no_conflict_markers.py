"""No template ships with unresolved merge conflict markers: Jinja renders
them as plain text, so a bad resolution shows up on the page itself."""
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "aggregator" / "templates"


def _is_marker(line):
    return line.startswith(("<<<<<<< ", ">>>>>>> ")) or line == "======="


def test_templates_have_no_conflict_markers():
    templates = sorted(TEMPLATES.rglob("*.html"))
    assert templates, f"no templates found under {TEMPLATES}"
    found = [
        f"{path.relative_to(TEMPLATES.parents[1])}:{number}: {line}"
        for path in templates
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _is_marker(line)
    ]
    assert not found, "Unresolved merge conflict markers:\n" + "\n".join(found)
