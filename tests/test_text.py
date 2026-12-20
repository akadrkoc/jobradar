"""Tests for text helpers."""

import pytest

from jobradar.text import html_to_text


def test_paragraphs_and_lists_become_lines() -> None:
    html = (
        "<h2>Om stillingen</h2><p>Vi søker en <strong>junior</strong> utvikler.</p>"
        "<ul><li>Java</li><li>Spring Boot</li></ul>"
    )

    assert html_to_text(html) == (
        "Om stillingen\nVi søker en junior utvikler.\n- Java\n- Spring Boot"
    )


def test_line_breaks_are_kept() -> None:
    assert html_to_text("Linje 1<br>Linje 2<br/>Linje 3") == "Linje 1\nLinje 2\nLinje 3"


def test_entities_are_decoded() -> None:
    html = "<p>R&amp;D &lt;team&gt; i B&aelig;rum &oslash;nsker &#229;pne folk</p>"

    assert html_to_text(html) == "R&D <team> i Bærum ønsker åpne folk"


def test_whitespace_is_collapsed() -> None:
    html = "<p>  Mange \n\t  mellomrom\u00a0her  </p>\n\n\n<p></p>"

    assert html_to_text(html) == "Mange mellomrom her"


def test_script_and_style_content_is_dropped() -> None:
    html = "<style>p{color:red}</style><p>Tekst</p><script>alert('x')</script>"

    assert html_to_text(html) == "Tekst"


def test_empty_list_items_are_dropped() -> None:
    assert html_to_text("<ul><li></li><li>SQL</li></ul>") == "- SQL"


@pytest.mark.parametrize("text", ["", "Ren tekst uten HTML", "Æ Ø Å æ ø å"])
def test_plain_text_is_unchanged(text: str) -> None:
    assert html_to_text(text) == text


def test_broken_html_does_not_raise() -> None:
    assert html_to_text("<p>Uferdig <b>html <li>punkt") == "Uferdig html\n- punkt"
