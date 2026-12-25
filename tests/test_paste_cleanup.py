"""Clutter and bylines in pasted article text (news_fetcher/paste_cleanup.py)."""
import pytest

from news_fetcher.paste_cleanup import tidy_paste

P = ["The council voted on Tuesday to approve the new budget after a debate that ran past midnight.",
     "Members of both parties said the plan was a compromise that nobody had wanted at the start.",
     "The mayor is expected to sign it this week, a spokesperson said in an emailed statement.",
     "Opponents promised to challenge several parts of the plan in court before the summer."]
BODY = "\n\n".join(P)


def _credits(line):
    return tidy_paste(f"{BODY}\n\n{line}", "Reuters")[1]


@pytest.mark.parametrize("line", [
    "Advertisement", "Advertisement · Scroll to continue", "ADVERTISEMENT", "Sign up here.", "Share full article",
    "5 min read", "Listen (4 min)", "Read more: Mayor in trouble", "Purchase Licensing Rights",
    "Our Standards: The Thomson Reuters Trust Principles.", "Updated Dec. 24, 2026, 6:26 p.m. ET",
    "December 24, 2026 6:26 PM EST",
    "The Reuters Daily Briefing newsletter provides all the news you need to start your day. Sign up here.",
    "People wade through water in Kinshasa, December 24, 2026. REUTERS/Jane Doe",
    "Item 1 of 5 A man walks past a flooded house"])
def test_clutter_lines_are_left_out(line):
    text = "\n\n".join([P[0], P[1] + "\n" + line, line, *P[2:]])
    assert tidy_paste(text) == (BODY, None, [line, line])


@pytest.mark.parametrize("line", [
    "The advertisement drew complaints from viewers.", "Share prices fell.", "Save the Children said it was ready.",
    "Read more books, the mayor told pupils.", "He writes a newsletter about local politics.",
    "May 5, 2025 was the day the talks collapsed.", "REPORT WARNS OF DELAYS", "July 17, 2017:", "June 5, 2024",
    "What happens next",
    "By Tuesday night the hall was empty.", "Reporting by the newspaper led to the inquiry."])
def test_article_lines_stay(line):
    text = "\n\n".join([line, *P[:2], line, *P[2:]])
    assert tidy_paste(text) == (text, None, [])


def test_link_notes_go_but_the_sentence_stays():
    assert tidy_paste("The report , opens new tab said so.\n\n" + BODY)[0].startswith("The report said so.")


def test_caption_stuck_to_a_paragraph_goes_but_a_list_stays():
    caption = "Aftermath of the vote that split the council this week"
    assert tidy_paste("\n\n".join([P[0] + "\n" + caption, *P[1:]])) == (BODY, None, [caption])
    listed = "\n\n".join([P[0] + "\nMore money for the schools in the city\nLess money for the roads outside it", *P[1:]])
    assert tidy_paste(listed)[0] == listed
    single_spaced = "\n".join([P[0], caption, *P[1:]])
    assert tidy_paste(single_spaced)[0] == single_spaced


@pytest.mark.parametrize("line, byline", [
    ("Reportibg by Congo newsroom; Writing by Robbie Corey-Boulet and Ayen Deng Bior; Editing by Alistair Bell",
     "Robbie Corey-Boulet and Ayen Deng Bior"),
    ("(Reporting by Toby Sterling; Editing by Alexander Smith)", "Toby Sterling"),
    ("(Reporting by Hannah Lang in New York, Jiaxing Li in Hong Kong and Tom Westbrook in Singapore; Additional "
     "reporting by Harry Robertson in London; Editing by Peter Graff)", "Hannah Lang, Jiaxing Li and Tom Westbrook"),
    ("(Reporting by Seher Dareen in LondonAdditional reporting by Trixie Yap in SingaporeEditing by David Goodman)",
     "Seher Dareen"),
    ("(Reporting by Saeed Azhar in New York and Niket Nishant, Purvi Agarwal, Shashwat Chauhan and Avinash P in "
     "Bengaluru; Editing by Rod Nickel)", "Saeed Azhar, Niket Nishant and others"),
    ("Reporting by Nicholas P. Brown and Juveria Tabassum; Editing by Christian Plumb",
     "Nicholas P. Brown and Juveria Tabassum"),
    ("Reporting by Reuters staff; Editing by Alistair Bell", None)])
def test_byline_from_closing_credits(line, byline):
    assert _credits(line) == byline


def test_footer_after_the_credits_goes_and_the_credits_stay():
    credits = "Reporting by Toby Sterling; Editing by Alexander Smith"
    text, _, removed = tidy_paste(f"{BODY}\n\n{credits}\n\nToby Sterling\n\nCovers the Netherlands.")
    assert text == f"{BODY}\n\n{credits}"
    assert removed == ["Toby Sterling", "Covers the Netherlands."]


@pytest.mark.parametrize("top, byline", [
    ("By Jane Doe", "Jane Doe"), ("By JANE DOE and JOHN ROE", "Jane Doe and John Roe"),
    ("By Jane Doe, CNN", "Jane Doe"), ("By\nJane Doe\nand\nJohn Roe", "Jane Doe and John Roe"),
    ("By\n\nJane Doe", "Jane Doe")])
def test_byline_line_at_the_top_is_read_and_taken_out(top, byline):
    text, found, removed = tidy_paste(f"{top}\n\n{BODY}\n\nReporting by Other Person; Editing by Third Person")
    assert found == byline and removed == []
    assert text.startswith(P[0])


@pytest.mark.parametrize("top", ["By The Associated Press", "By Reuters", "By Monday, Congress had left town."])
def test_top_lines_that_name_nobody(top):
    assert tidy_paste(f"{top}\n\n{BODY}", "Reuters")[1] is None
