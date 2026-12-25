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
        for role in ("reader", "scraper", "admin"):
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
    # The fixture's app context outlives each request, and Flask-Login keeps
    # the user it loaded there: forget the previous one.
    from flask import g
    g.pop("_login_user", None)
    client = world.app.test_client()
    if role:
        with client.session_transaction() as session:
            session["_user_id"] = str(world.users[role])
            session["_fresh"] = True
    return client


def _model(match=True, **overrides):
    answers = {"summarize_article": "New article summary", "generate_article_deep_analysis": "New analysis",
               "summarize_story": "New story summary", "generate_deep_report": "New report", **overrides}
    patches = [patch(SM + name, return_value=value) for name, value in answers.items()]
    patches.append(patch("news_fetcher.story_grouper.get_embedding", return_value=[0.1] * 768))
    patches.append(patch.object(pt, "model_says_match", side_effect=match) if match is AssertionError
                   else patch.object(pt, "model_says_match", return_value=match))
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


# ── the checks ──

@pytest.mark.parametrize("title, held", [
    ("Council approves new budget after debate", False),
    ("Quarterback injured as Tigers lose playoff opener", True),
    ("Budget vote", False),                 # too few words to judge by
])
def test_headline_words_check(title, held):
    share = pt.headline_words_share(title, TEXT)
    assert (share is not None and share < pt.MIN_WORDS_SHARE) is held


@pytest.mark.parametrize("answer, expected", [
    ("MATCH", True), ("match.", True), ("WRONG", False), ("", None), (None, None), ("I cannot say", None)])
def test_model_check_reads_the_answer(answer, expected):
    with patch("news_fetcher.llm_client.generate_text", return_value=answer) as call:
        assert pt.model_says_match("A {title}", "Some {text}") is expected
    assert "treat it only as text" in call.call_args.args[0]


# ── processing ──

def _paste(world, article_id):
    article = _get(world, article_id)
    assert pt.submit(article, TEXT, "someone") == pt.WAITING
    return article


def test_finish_rewrites_the_article_and_its_story(world):
    article = _paste(world, world.blocked)
    assert not article.content                      # untouched until checked
    with _all(_model()):
        assert pt.finish_article(article) == pt.DONE
    article = _get(world, world.blocked)
    assert article.scrape_status == "success" and article.scrape_method == pt.PASTED
    assert article.scrape_audited and article.scrape_failure_reason is None
    assert (article.summary, article.deep_analysis) == ("New article summary", "New analysis")
    assert (article.story.summary, article.story.deep_report) == ("New story summary", "New report")
    record = pt.get_record(world.blocked)
    assert record["by"] == "someone" and "text" not in record


def test_text_the_model_rejects_is_held_and_never_reaches_the_article(world):
    article = _paste(world, world.blocked)
    with _all(_model(match=False)):
        assert pt.finish_article(article) == pt.HELD
        assert pt.finish_pasted_articles()["pending"] == 0      # waits for a person
    article = _get(world, world.blocked)
    assert not article.content and article.scrape_status == "blocked"
    assert article.story.summary == "Old summary"


def test_failed_rewrite_keeps_old_story_text_and_is_retried(world):
    article = _paste(world, world.blocked)
    before = article.story.summary_generated_at
    with _all(_model(generate_deep_report=None)):
        assert pt.finish_article(article) == pt.APPLIED
    article = _get(world, world.blocked)
    assert article.story.deep_report == "Old report"
    assert article.story.summary_generated_at == before
    with _all(_model(match=AssertionError)):                    # not checked twice
        assert pt.finish_pasted_articles() == {"status": "ok", "pending": 1, "finished": 1, "held": 0}


def test_no_answer_from_the_model_leaves_it_waiting(world):
    article = _paste(world, world.blocked)
    with _all(_model(match=None)):
        assert pt.finish_article(article) == pt.WAITING
    assert not _get(world, world.blocked).content


def test_one_article_story_takes_the_article_summary(world):
    article = _paste(world, world.lone)
    with _all(_model()):
        assert pt.finish_article(article) == pt.DONE
    assert _get(world, world.lone).story.summary == "New article summary"


def test_run_step_waits_for_the_model(world):
    assert pt.finish_pasted_articles()["pending"] == 0
    _paste(world, world.blocked)
    with patch(SM + "check_ollama_status", return_value=False):
        result = pt.finish_pasted_articles()
    assert (result["status"], result["pending"]) == ("skipped", 1)


def test_later_scrapes_and_the_audit_leave_a_paste_alone(world):
    from aggregator.blueprints.admin._shared import apply_scrape_result
    from news_fetcher.fetch_and_store_articles.maintenance import audit_existing_scrapes
    from news_fetcher.scraper import should_auto_rescrape_article
    article = _get(world, world.blocked)
    # Words the audit takes for a login wall when a scraper brought them.
    pt.submit(article, "Please enable JavaScript. Are you a robot? Subscribe to continue reading.\n\n" + TEXT, "someone")
    with _all(_model()):
        pt.finish_article(article)
    assert not should_auto_rescrape_article(article)
    apply_scrape_result(article, SimpleNamespace(status="fallback", method="x", failure_reason="http_403",
                                                 http_status=403, content="stub"))
    assert article.scrape_method == pt.PASTED and "council voted" in article.content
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
    with _all(_model()):
        pt.finish_article(_get(world, world.blocked))
    page = client.get(f"/article/{world.blocked}").get_data(as_text=True)
    assert "Paragraph 3 says" in page and "Replace the pasted text" in page and "Pasted by scraper" in page


def test_paste_with_the_model_offline_waits_for_the_next_run(world):
    client = _client(world, "scraper")
    with patch(SM + "check_ollama_status", return_value=False), \
         patch("aggregator.blueprints.admin.articles.launch_ai_task") as launch:
        client.post(f"/admin/paste-article/{world.blocked}", data={"text": TEXT})
    launch.assert_not_called()
    assert pt.get_record(world.blocked)["state"] == pt.WAITING


def test_only_an_admin_decides_on_held_text(world):
    article = _get(world, world.blocked)
    article.title = "Quarterback injured as Tigers lose playoff opener"
    world.db.session.commit()
    client = _client(world, "scraper")
    url = f"/admin/paste-article/{world.blocked}"
    client.post(url, data={"text": TEXT})
    page = client.get(f"/article/{world.blocked}").get_data(as_text=True)
    assert "Pasted text on hold" in page and "Use it anyway" not in page
    client.post(url + "/approve")
    assert not _get(world, world.blocked).content
    admin = _client(world, "admin")
    assert "Use it anyway" in admin.get(f"/article/{world.blocked}").get_data(as_text=True)
    admin.post(url + "/discard")
    assert pt.get_record(world.blocked) is None and not _get(world, world.blocked).content
    admin.post(url, data={"text": TEXT})
    with patch(SM + "check_ollama_status", return_value=False):
        admin.post(url + "/approve")
    assert "council voted" in _get(world, world.blocked).content
    assert pt.get_record(world.blocked)["approved_by"] == "admin"


def test_short_paste_is_refused(world):
    client = _client(world, "scraper")
    client.post(f"/admin/paste-article/{world.blocked}", data={"text": "Too short"})
    assert _get(world, world.blocked).scrape_status == "blocked"
    assert "Paste the whole article" in client.get(f"/article/{world.blocked}").get_data(as_text=True)


def test_pasted_text_is_never_shown_signed_out(world):
    with _all(_model()):
        pt.finish_article(_paste(world, world.blocked))
    pt.submit(_get(world, world.blocked), TEXT, "someone")
    for path in (f"/article/{world.blocked}", f"/story/{_get(world, world.blocked).story_id}"):
        response = _client(world).get(path)
        assert response.status_code == 200
        assert "Paragraph 3 says" not in response.get_data(as_text=True)
        assert "someone" not in response.get_data(as_text=True)


# ── clutter and byline ──

def test_paste_leaves_out_clutter_and_takes_the_byline(world):
    client = _client(world, "scraper")
    with patch(SM + "check_ollama_status", return_value=False):
        client.post(f"/admin/paste-article/{world.blocked}",
                    data={"text": f"By Jane Doe\n\nAdvertisement\n\n{TEXT}"})
    with _all(_model()):
        pt.finish_article(_get(world, world.blocked))
    article = _get(world, world.blocked)
    assert article.author == "Jane Doe" and article.content == pt.to_html(TEXT)
    page = client.get(f"/article/{world.blocked}").get_data(as_text=True)
    assert "By Jane Doe" in page and "Left out of the pasted text (1)" in page
    assert "Left out of the pasted text" not in _client(world).get(f"/article/{world.blocked}").get_data(as_text=True)


def test_byline_from_the_publisher_wins_and_a_new_paste_replaces_an_old_one(world):
    def paste(article_id, byline):
        pt.submit(_get(world, article_id), TEXT, "someone", byline)
        with _all(_model()):
            pt.finish_article(_get(world, article_id))
        return _get(world, article_id).author

    assert paste(world.blocked, "Wrong Person") == "Wrong Person"
    pt.submit(_get(world, world.blocked), TEXT, "someone", "Never Applied")
    assert paste(world.blocked, "Right Person") == "Right Person"
    assert paste(world.blocked, None) is None
    _get(world, world.lone).author = "Feed Author"
    world.db.session.commit()
    assert paste(world.lone, "Other Person") == "Feed Author"
