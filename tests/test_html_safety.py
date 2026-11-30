from aggregator.html_safety import clean_html, plain_text_br, sanitize_html


def test_strips_everything_that_can_run():
    attacks = [
        "<p>hi</p><script>alert(1)</script>",
        '<img src="x" onerror="alert(1)">',
        '<a href="javascript:alert(1)">click</a>',
        '<iframe src="https://evil.example"></iframe>',
        '<form action="https://evil.example"><input name="pw"></form>',
        '<p onclick="steal()">text</p>',
        '<svg onload="alert(1)"></svg>',
        '<img src="data:text/html;base64,PHNjcmlwdD4=">',
        "<style>body{display:none}</style>",
    ]
    for raw in attacks:
        out = sanitize_html(raw).lower()
        for bad in ("<script", "onerror", "onclick", "onload", "javascript:", "<iframe", "<form", "<input", "data:", "<style", "<svg"):
            assert bad not in out, (raw, out)


def test_keeps_article_formatting():
    raw = ('<h2>Head</h2><p>One <strong>bold</strong> <a href="https://example.com/x" title="t">link</a></p>'
           '<ul><li>item</li></ul><blockquote>q</blockquote><img src="https://example.com/a.jpg" alt="a">')
    assert sanitize_html(raw) == raw


def test_clean_html_is_markup():
    assert str(clean_html("<p>ok</p><script>x</script>")) == "<p>ok</p>x"


def test_plain_text_br_escapes_and_keeps_lines():
    assert str(plain_text_br("A & B\n<script>x</script>")) == "A &amp; B<br>&lt;script&gt;x&lt;/script&gt;"
    assert str(plain_text_br(None)) == ""


def test_stripped_block_tags_leave_a_newline_between_words():
    import re
    out = sanitize_html("<div>One</div><div>Two</div><section>Three</section>")
    assert re.sub(r"<[^>]+>", "", out).split() == ["One", "Two", "Three"]
    assert "<div" not in out and "<section" not in out


def test_inline_cleaner_keeps_a_little_markup():
    from aggregator.html_safety import clean_inline
    assert clean_inline("5 < 6 & <b>bold</b> <script>x</script>") == "5 &lt; 6 &amp; <b>bold</b> x"
    assert "javascript:" not in clean_inline('<a href="javascript:alert(1)">x</a>')


def test_agrees_with_bleach_on_well_formed_article_html():
    import bleach
    from aggregator.html_safety import ALLOWED_ATTRIBUTES, ALLOWED_PROTOCOLS, ALLOWED_TAGS
    samples = [
        '<p>One <a href="https://example.com/x?a=1&amp;b=2" title="t">link</a> &amp; more</p>',
        '<h2>Head</h2><ul><li>a</li><li>b</li></ul><blockquote>q</blockquote>',
        '<p onclick="x()">text<br>more</p><img src="https://example.com/a.jpg" alt="a" onerror="x()">',
        '<table><thead><tr><th colspan="2">h</th></tr></thead><tbody><tr><td>c</td></tr></tbody></table>',
        '<p>é ü 中文 &lt;not a tag&gt;</p><pre>  keep   spacing </pre>',
        '<a href="javascript:alert(1)">x</a><a href="mailto:a@b.c">m</a><a href="/relative">r</a>',
    ]
    for raw in samples:
        expected = bleach.clean(raw, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES,
                                protocols=ALLOWED_PROTOCOLS, strip=True)
        assert sanitize_html(raw) == expected, raw
