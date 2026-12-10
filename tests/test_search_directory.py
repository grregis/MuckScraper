"""Search page: the Byline column, the Articles tab's exact filters, and the
Outlets / Journalists directories (aggregator/blueprints/admin/search_page.py)."""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from aggregator.blueprints.admin import search_page as sp

SINCE = datetime(2026, 10, 24, 21, 0)
OLD = SINCE - timedelta(days=30)
NEW = SINCE + timedelta(days=10)


@pytest.fixture()
def app():
    from aggregator import create_app, db
    with patch.dict("os.environ", SECRET_KEY="directory-fixture", DATABASE_URL="sqlite://"):
        app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app.app_context():
        db.create_all()
        sp._directory_cache.clear()
        yield app
        sp._directory_cache.clear()
        db.session.remove()
        db.drop_all()


def _seed():
    """Two outlets. Jane Doe wrote for both; Émile Zola for one. Each outlet has
    unsigned articles since bylines were recorded, and the CNN one also has an
    older article whose byline was never recorded."""
    from aggregator import db
    from aggregator.models import Article, Outlet, Story
    cnn = Outlet(name="CNN", bias_score=2.0)
    fox = Outlet(name="Fox News", bias_score=4.0)
    story = Story(title="A story")
    db.session.add_all([cnn, fox, story])
    db.session.flush()
    n = 0

    def add(outlet, author, fetched):
        nonlocal n
        n += 1
        a = Article(title=f"Article {n}", url=f"https://example.test/{n}", source=outlet.name,
                    outlet_id=outlet.id, author=author, story_id=story.id,
                    date=fetched, fetched_at=fetched)
        db.session.add(a)
        return a

    first_signed = add(cnn, "Jane Doe", SINCE)        # the first byline ever recorded
    add(fox, "Jane Doe", NEW)
    add(fox, "Jane Doe", NEW + timedelta(hours=1))
    add(cnn, "Émile Zola", NEW)
    add(fox, "Max Power and Jane Doe", NEW)           # shared byline: counts for both
    unsigned_cnn = add(cnn, None, NEW)
    add(fox, "", NEW)                                 # empty string counts as no byline
    old_cnn = add(cnn, None, OLD)                     # before bylines: not known
    db.session.commit()
    return {"cnn": cnn, "fox": fox, "unsigned_cnn": unsigned_cnn, "old_cnn": old_cnn, "first": first_signed}


def _client(app):
    from flask.sessions import SecureCookieSessionInterface
    from werkzeug.test import Client
    from werkzeug.wrappers import Response
    from aggregator import db
    from aggregator.models import User
    user = User(username="reader", email="reader@example.test", role="reader")
    user.set_password("x" * 12)
    db.session.add(user)
    db.session.commit()
    client = Client(app, Response)
    client.set_cookie("session", SecureCookieSessionInterface().get_signing_serializer(app).dumps(
        {"_user_id": str(user.id), "_fresh": True}))
    return client


def _get(client, **params):
    return client.get("/admin/search", query_string=params, base_url="http://localhost").get_data(as_text=True)


# Pure helpers ------------------------------------------------------------------

def test_letters_fold_accents_and_file_symbols_under_hash():
    assert sp.letter_of("Émile Zola") == "E"
    assert sp.letter_of("jane doe") == "J"
    assert sp.letter_of("1440 Daily") == "#"
    assert sp.letter_of("") == "#"


def test_filter_ranks_name_start_then_word_start_then_anywhere():
    entries = [{"name": n, "letter": sp.letter_of(n)} for n in
               ("Anna Smithers", "Bob Smith", "Smith Jones", "Goldsmith Lee")]
    assert [e["name"] for e in sp.filter_directory(entries, text="smith")] == [
        "Smith Jones", "Anna Smithers", "Bob Smith", "Goldsmith Lee"]
    assert [e["name"] for e in sp.filter_directory(entries, letter="B")] == ["Bob Smith"]
    assert len(sp.filter_directory(entries)) == 4


# Bylines since --------------------------------------------------------------

def test_bylines_since_is_saved_once_and_a_backfill_cannot_move_it(app):
    from aggregator import db
    from aggregator.models import Article
    rows = _seed()
    assert sp.bylines_since() == SINCE
    # A later byline backfill fills in an older article...
    db.session.get(Article, rows["old_cnn"].id).author = "Old Writer"
    db.session.commit()
    # ...and the saved date stays put.
    assert sp.bylines_since() == SINCE


def test_no_bylines_at_all_means_no_coverage_entries(app):
    from aggregator import db
    from aggregator.models import Article
    _seed()
    Article.query.update({Article.author: None})
    db.session.commit()
    assert sp.bylines_since() is None
    assert sp.directory_entries("journalists") == []


# Directories -------------------------------------------------------------------

def test_journalists_are_names_alone_plus_outlet_coverage(app):
    _seed()
    entries = {e["name"]: e for e in sp.directory_entries("journalists")}
    assert set(entries) == {"Jane Doe", "Max Power", "Émile Zola", "CNN coverage", "Fox News coverage"}
    jane = entries["Jane Doe"]
    assert jane["articles"] == 4 and jane["outlets"] == ["Fox News", "CNN"]   # most articles first
    assert entries["Max Power"]["articles"] == 1
    assert "Max Power and Jane Doe" not in entries
    # The old CNN article (byline not known) is not CNN coverage.
    assert entries["CNN coverage"]["articles"] == 1
    assert entries["Fox News coverage"]["articles"] == 1
    assert entries["Émile Zola"]["letter"] == "Z" and entries["Émile Zola"]["display"] == "Zola, Émile"
    assert entries["CNN coverage"]["display"] == "CNN coverage"      # outlets keep their name
    assert [e["display"] for e in sp.directory_entries("journalists")] == [
        "CNN coverage", "Doe, Jane", "Fox News coverage", "Power, Max", "Zola, Émile"]


def test_outlets_directory(app):
    _seed()
    entries = {e["name"]: e for e in sp.directory_entries("outlets")}
    assert entries["CNN"]["articles"] == 4 and entries["Fox News"]["articles"] == 4


def test_directory_pages_letter_filter_and_list_only_fragment(app):
    _seed()
    client = _client(app)
    html = _get(client, tab="journalists")
    assert "Doe, Jane" in html and "CNN coverage" in html and "Filter journalists by name" in html
    # A coverage entry's Outlets column names its outlet, like everyone else's.
    assert "No byline" not in html and ">CNN</td>" in html
    by_letter = _get(client, tab="journalists", letter="Z")
    assert "Zola, Émile" in by_letter and "Doe, Jane" not in by_letter
    for typed in ("doe", "jane d", "doe, j"):
        filtered = _get(client, tab="journalists", q=typed)
        assert "Doe, Jane" in filtered and "Zola" not in filtered, typed
    fragment = client.get("/admin/search", query_string={"tab": "journalists", "q": "zola"},
                          headers={"X-Directory-Fragment": "1"}, base_url="http://localhost").get_data(as_text=True)
    assert fragment.lstrip().startswith("<div id=\"directory-list\">") and "Zola, Émile" in fragment
    assert "<html" not in fragment
    outlets = _get(client, tab="outlets")
    assert "CNN" in outlets and "Fox News" in outlets


# Articles tab ----------------------------------------------------------------

def test_byline_column_shows_name_coverage_or_dash(app):
    rows = _seed()
    html = _get(_client(app), tab="articles", range="all")
    assert ">Jane Doe</a>" in html
    assert ">CNN coverage</a>" in html            # signed: no, recorded era: yes
    assert "Byline not recorded for this article" in html   # the old article's dash
    assert html.count(">CNN coverage</a>") == 1


def test_articles_filters(app):
    rows = _seed()
    client = _client(app)
    jane = _get(client, tab="articles", author="Jane Doe", range="all")
    assert "Journalist: Jane Doe" in jane and jane.count('class="col-byline"><a') == 4
    assert ">Max Power</a> and <a" in jane         # each name links on its own, as written
    assert "Journalist: Jane Doe" in jane          # the chip keeps byline order too
    exact = _get(client, tab="articles", author="Jane", range="all")
    assert "No results" in exact                    # exact name, not a substring
    coverage = _get(client, tab="articles", outlet=rows["cnn"].id, nobyline=1, range="all")
    assert "CNN coverage (no byline)" in coverage
    assert f'id="article-{rows["unsigned_cnn"].id}"' in coverage
    assert f'id="article-{rows["old_cnn"].id}"' not in coverage
    outlet = _get(client, tab="articles", outlet=rows["cnn"].id, range="all")
    assert "Outlet: CNN" in outlet and outlet.count('<tr id="article-') == 4


def test_sorting_by_byline_puts_unknown_last(app):
    rows = _seed()
    html = _get(_client(app), tab="articles", range="all", sort="byline", dir="asc")
    order = [line for line in html.splitlines() if '<tr id="article-' in line]
    assert f'article-{rows["old_cnn"].id}"' in order[-1]


def test_byline_names():
    assert sp.byline_names("Jane Doe") == ["Jane Doe"]
    assert sp.byline_names("Kali Hays and Osmond Chia") == ["Kali Hays", "Osmond Chia"]
    assert sp.byline_names("Anna Schecter, Julia Ingram and Elliott Ramos") == ["Anna Schecter", "Julia Ingram", "Elliott Ramos"]
    assert sp.byline_names("Chris Hummer & John Talty") == ["Chris Hummer", "John Talty"]
    assert sp.byline_names("Ann Lee, Bo Diaz and others") == ["Ann Lee", "Bo Diaz"]
    assert sp.byline_names("Jane Doe, CFP") == ["Jane Doe"]          # a credential is not a name
    assert sp.byline_names("Madonna") == ["Madonna"]                 # one word, nothing else: as written
    assert sp.byline_names(None) == [] and sp.byline_names("  ") == []


def test_author_filter_matches_each_name_in_a_shared_byline_and_escapes_wildcards(app):
    from aggregator import db
    from aggregator.models import Article
    _seed()
    names = lambda name: sorted(a.author for a in Article.query.filter(sp._author_match(name)))
    assert names("Max Power") == ["Max Power and Jane Doe"]
    assert names("Jane Doe") == ["Jane Doe", "Jane Doe", "Jane Doe", "Max Power and Jane Doe"]
    assert names("Jane") == []                     # whole names only
    assert names("%") == [] and names("Jane_Doe") == []


def test_directory_name():
    assert sp.directory_name("Jane Doe") == "Doe, Jane"
    assert sp.directory_name("Mark W. Sanchez") == "Sanchez, Mark W."
    assert sp.directory_name("Rosa de la Cruz") == "de la Cruz, Rosa"
    assert sp.directory_name("Ludwig van Beethoven") == "van Beethoven, Ludwig"
    assert sp.directory_name("Martin Luther King Jr.") == "King, Martin Luther, Jr."
    assert sp.directory_name("Hasan al-Hassan") == "al-Hassan, Hasan"
    assert sp.directory_name("Madonna") == "Madonna"
    assert sp.directory_name("A reporter in southern Yemen") == "A reporter in southern Yemen"
    assert sp.directory_name("Robert De Niro") == "De Niro, Robert"
    assert sp.directory_name("Anna Wong (Economist)") == "Wong, Anna (Economist)"
    assert sp.directory_name("Dee-Ann Durbin -") == "Durbin, Dee-Ann"
    assert sp.directory_name("Bren .") == "Bren"
    assert sp.directory_name("American Chemistry Council (Sponsored)") == "American Chemistry Council (Sponsored)"
    assert sp.directory_name("Eli Hoff | Post-Dispatch") == "Eli Hoff | Post-Dispatch"
    assert sp.directory_name("Zach Dooley For LAKingsInsider.com") == "Zach Dooley For LAKingsInsider.com"
    assert sp.directory_name("the Visual Journalism Team") == "the Visual Journalism Team"
    assert sp.directory_name("Anne d'Arcy") == "d'Arcy, Anne"


# Sorting the directories ----------------------------------------------------

def test_sort_directory_columns_and_missing_values_last():
    entries = [
        {"name": "B Outlet", "display": "B Outlet", "bias": 4.0, "articles": 5, "latest": datetime(2026, 12, 1), "outlets": ["x"]},
        {"name": "A Outlet", "display": "A Outlet", "bias": None, "articles": 9, "latest": datetime(2026, 12, 3), "outlets": ["x", "y"]},
        {"name": "C Outlet", "display": "C Outlet", "bias": 2.0, "articles": 1, "latest": datetime(2026, 12, 2), "outlets": []},
    ]
    names = lambda key, desc: [e["name"] for e in sp.sort_directory(entries, key, desc)]
    assert names("name", False) == ["A Outlet", "B Outlet", "C Outlet"]
    assert names("name", True) == ["C Outlet", "B Outlet", "A Outlet"]
    assert names("articles", True) == ["A Outlet", "B Outlet", "C Outlet"]
    assert names("latest", True) == ["A Outlet", "C Outlet", "B Outlet"]
    assert names("outlets", True) == ["A Outlet", "B Outlet", "C Outlet"]
    # Unrated (no leaning) goes last whichever way.
    assert names("leaning", False) == ["C Outlet", "B Outlet", "A Outlet"]
    assert names("leaning", True) == ["B Outlet", "C Outlet", "A Outlet"]


def test_directory_sort_links_keep_the_filter_and_order_the_rows(app):
    _seed()
    client = _client(app)
    html = _get(client, tab="journalists", sort="articles", dir="desc")
    rows = [line for line in html.splitlines() if '<td class="col-title"><a' in line]
    assert "Doe, Jane" in rows[0]                      # 4 articles, the most
    assert "Articles ▼" in html
    # The header links keep the filter; the Articles link now reverses.
    filtered = _get(client, tab="journalists", q="o", sort="articles", dir="desc")
    assert "sort=articles&amp;dir=asc" in filtered and "q=o" in filtered
    # Unknown sort keys fall back to A to Z.
    assert "A to Z" in _get(client, tab="outlets", sort="bogus")


# Rows a page -----------------------------------------------------------------

def test_per_page_choice():
    from werkzeug.datastructures import MultiDict
    assert sp.per_page_choice(MultiDict()) == 25
    assert sp.per_page_choice(MultiDict({"per": "50"})) == 50
    assert sp.per_page_choice(MultiDict({"per": "100"})) == 100
    assert sp.per_page_choice(MultiDict({"per": "7"})) == 25
    assert sp.per_page_choice(MultiDict({"per": "lots"})) == 25


def test_per_page_on_articles_and_directories(app):
    from aggregator import db
    from aggregator.models import Article, Outlet
    outlet = Outlet(name="Many Pieces")
    db.session.add(outlet)
    db.session.flush()
    for n in range(60):
        db.session.add(Article(title=f"Piece {n}", url=f"https://example.test/p{n}", source="Many Pieces",
                               outlet_id=outlet.id, author=f"Writer {n:02d} Person", date=NEW, fetched_at=NEW))
    db.session.commit()
    client = _client(app)
    default = _get(client, tab="articles", range="all")
    assert default.count('<tr id="article-') == 25 and "<strong aria-current=\"true\">25</strong>" in default
    fifty = _get(client, tab="articles", range="all", per=50)
    assert fifty.count('<tr id="article-') == 50
    # Sort links and the other search tabs keep the choice; page 2 has the rest.
    assert "per=50" in fifty.split('class="results"')[1].split("</thead>")[0]
    assert _get(client, tab="articles", range="all", per=50, page=2).count('<tr id="article-') == 10
    journalists = _get(client, tab="journalists", per=100)
    assert journalists.count('<td class="col-title"><a') == 60
    assert _get(client, tab="journalists").count('<td class="col-title"><a') == 25


def test_directory_tabs_do_not_take_the_search_text(app):
    _seed()
    html = _get(_client(app), tab="stories", q="trump", range="all")
    tabs = html.split('<nav class="tabs">')[1].split("</nav>")[0]
    assert 'tab=journalists"' in tabs and "q=trump&amp;tab=journalists" not in tabs and "tab=journalists&amp;q=" not in tabs
