"""Article text pasted in by hand (news_fetcher/pasted_text.py and the
"Paste article text" form on the article page)."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from news_fetcher import pasted_text as pt

TEXT = "\n\n".join(f"Paragraph {n} says the council voted on the new budget after a long debate." for n in range(12))
SM = "news_fetcher.summarizer."


@pytest.fixture
def world():
    from aggregator import create_app, db
    from aggregator.models import Article, Outlet, Story, User
    with patch.dict("os.environ", DATABASE_URL="sqlite://", SECRET_KEY="fixture-key"):
        app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, PUBLIC_READ_ACCESS=True)
    with app.app_context():
        db.create_all()
        now = datetime.utcnow()
        users = {}
        for role in ("reader", "scraper"):
            users[role] = User(username=role, email=f"{role}@example.com", role=role)
            users[role].set_password("password123")
        outlets = [Outlet(name=name, bias_score=3) for name in ("Daily", "Herald")]
        story = Story(title="Budget vote", summary="Old summary", deep_report="Old report",
                      summary_generated_at=now - timedelta(days=1))
        single = Story(title="Lone story", summary="Old lone summary")
        db.session.add_all([*users.values(), *outlets, story, single])
        db.session.flush()

        def article(n, outlet, in_story, **kw):
            return Article(title=f"Article {n}", url=f"https://daily.example/{n}", outlet=outlet, story=in_story,
                           date=now, fetched_at=now - timedelta(days=2), **kw)
        blocked = article(1, outlets[0], story, content="", scrape_status="blocked", scrape_failure_reason="http_403")
        read = article(2, outlets[1], story, content="<p>" + "Other words here. " * 60 + "</p>", scrape_status="success")
        lone = article(3, outlets[0], single, content="", scrape_status="blocked")
        db.session.add_all([blocked, read, lone])
        db.session.commit()
        yield SimpleNamespace(app=app, db=db, blocked=blocked.id, read=read.id, lone=lone.id,
                              users={role: u.id for role, u in users.items()})
        db.session.remove()
        db.drop_all()


def _get(world, article_id):
    from aggregator.models import Article
    world.db.session.expire_all()
    return world.db.session.get(Article, article_id)


def _client(world, role=None):
    client = world.app.test_client()
    if role:
        with client.session_transaction() as session:
            session["_user_id"] = str(world.users[role])
            session["_fresh"] = True
    return client


def _model(**overrides):
    answers = {"summarize_article": "New article summary", "generate_article_deep_analysis": "New analysis",
               "summarize_story": "New story summary", "generate_deep_report": "New report", **overrides}
    patches = [patch(SM + name, return_value=value) for name, value in answers.items()]
    patches.append(patch("news_fetcher.story_grouper.get_embedding", return_value=[0.1] * 768))
    patches.append(patch(SM + "check_ollama_status", return_value=True))
    return patches


class _all:
    def __init__(self, patches):
        self.patches = patches

    def __enter__(self):
        return [p.start() for p in self.patches]

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


# ── pure helpers ──

def test_clean_paste_normalises_line_endings_and_invisible_characters():
    assert pt.clean_paste(" One\u00a0 two\u200b\r\n\r\n\r\n\r\nThree\x00 ") == "One two\n\nThree"
    assert pt.clean_paste(None) == ""


def test_to_html_escapes_markup_and_keeps_paragraphs():
    assert pt.to_html("A & B\nstill A\n\n<script>x</script>") == (
        "<p>A &amp; B still A</p>\n<p>&lt;script&gt;x&lt;/script&gt;</p>")
    assert pt.to_html("One\nTwo") == "<p>One</p>\n<p>Two</p>"


def test_paste_problem_limits():
    assert "characters" in pt.paste_problem("x" * (pt.MIN_CHARS - 1))
    assert pt.paste_problem("x" * pt.MIN_CHARS) is None
    assert "limit" in pt.paste_problem("x" * (pt.MAX_CHARS + 1))


# ── processing ──

def test_finish_rewrites_the_article_and_its_story(world):
    article = _get(world, world.blocked)
    pt.save_paste(article, TEXT)
    world.db.session.commit()
    assert article.scrape_status == "success" and article.scrape_method == pt.PENDING
    assert article.scrape_audited and article.scrape_failure_reason is None
    with _all(_model()):
        assert pt.finish_article(article)
    article = _get(world, world.blocked)
    assert (article.scrape_method, article.summary, article.deep_analysis) == (
        pt.PASTED, "New article summary", "New analysis")
    assert (article.story.summary, article.story.deep_report) == ("New story summary", "New report")


def test_failed_rewrite_keeps_old_story_text_and_stays_pending(world):
    article = _get(world, world.blocked)
    before = article.story.summary_generated_at
    pt.save_paste(article, TEXT)
    world.db.session.commit()
    with _all(_model(generate_deep_report=None)):
        assert not pt.finish_article(article)
    article = _get(world, world.blocked)
    assert article.scrape_method == pt.PENDING
    assert article.story.deep_report == "Old report"
    assert article.story.summary_generated_at == before
    with _all(_model()):
        assert pt.finish_pasted_articles() == {"status": "ok", "pending": 1, "finished": 1}
    assert _get(world, world.blocked).scrape_method == pt.PASTED


def test_one_article_story_takes_the_article_summary(world):
    article = _get(world, world.lone)
    pt.save_paste(article, TEXT)
    world.db.session.commit()
    with _all(_model(summarize_story=AssertionError)):
        assert pt.finish_article(article)
    assert _get(world, world.lone).story.summary == "New article summary"


def test_run_step_waits_for_the_model(world):
    assert pt.finish_pasted_articles()["pending"] == 0
    pt.save_paste(_get(world, world.blocked), TEXT)
    world.db.session.commit()
    with patch(SM + "check_ollama_status", return_value=False):
        assert pt.finish_pasted_articles() == {
            "status": "skipped", "reason": "llm_offline", "pending": 1, "finished": 0}


def test_later_scrapes_and_the_audit_leave_a_paste_alone(world):
    from aggregator.blueprints.admin._shared import apply_scrape_result
    from news_fetcher.fetch_and_store_articles.maintenance import audit_existing_scrapes
    from news_fetcher.scraper import should_auto_rescrape_article
    article = _get(world, world.blocked)
    # Words the audit takes for a login wall when a scraper brought them.
    pt.save_paste(article, "Please enable JavaScript. Are you a robot? Subscribe to continue reading.\n\n" + TEXT)
    world.db.session.commit()
    assert not should_auto_rescrape_article(article)
    apply_scrape_result(article, SimpleNamespace(status="fallback", method="x", failure_reason="http_403",
                                                 http_status=403, content="stub"))
    assert article.scrape_method == pt.PENDING and "council voted" in article.content
    audit_existing_scrapes()
    assert "council voted" in _get(world, world.blocked).content


# ── the form ──

def test_paste_needs_the_scraper_role(world):
    for role in (None, "reader"):
        _client(world, role).post(f"/admin/paste-article/{world.blocked}", data={"text": TEXT})
        assert not _get(world, world.blocked).content
        assert "Paste article text" not in _client(world, role).get(f"/article/{world.blocked}").get_data(as_text=True)


def test_paste_saves_and_starts_the_summaries(world):
    client = _client(world, "scraper")
    assert "Paste article text" in client.get(f"/article/{world.blocked}").get_data(as_text=True)
    assert "Paste article text" not in client.get(f"/article/{world.read}").get_data(as_text=True)
    with patch(SM + "check_ollama_status", return_value=True), \
         patch("aggregator.blueprints.admin.articles.launch_ai_task") as launch:
        response = client.post(f"/admin/paste-article/{world.blocked}", data={"text": TEXT, "back": "/headlines"})
    assert response.status_code == 302
    assert "back=/headlines" in response.headers["Location"].replace("%2F", "/")
    launch.assert_called_once_with("pasted_text", world.blocked)
    page = client.get(f"/article/{world.blocked}").get_data(as_text=True)
    assert "Paragraph 3 says" in page and "Replace the pasted text" in page


def test_paste_with_the_model_offline_waits_for_the_next_run(world):
    client = _client(world, "scraper")
    with patch(SM + "check_ollama_status", return_value=False), \
         patch("aggregator.blueprints.admin.articles.launch_ai_task") as launch:
        client.post(f"/admin/paste-article/{world.blocked}", data={"text": TEXT})
    launch.assert_not_called()
    assert _get(world, world.blocked).scrape_method == pt.PENDING


def test_short_paste_is_refused(world):
    client = _client(world, "scraper")
    client.post(f"/admin/paste-article/{world.blocked}", data={"text": "Too short"})
    assert _get(world, world.blocked).scrape_status == "blocked"
    assert "Paste the whole article" in client.get(f"/article/{world.blocked}").get_data(as_text=True)


def test_pasted_text_is_never_shown_signed_out(world):
    pt.save_paste(_get(world, world.blocked), TEXT)
    world.db.session.commit()
    for path in (f"/article/{world.blocked}", f"/story/{_get(world, world.blocked).story_id}"):
        response = _client(world).get(path)
        assert response.status_code == 200
        assert "Paragraph 3 says" not in response.get_data(as_text=True)
