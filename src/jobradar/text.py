"""Source-independent text helpers."""

import re
from html.parser import HTMLParser

# Tags that start a new line when converted to plain text.
_BLOCK_TAGS = frozenset(
    {
        "br", "p", "div", "section", "article", "ul", "ol", "li", "tr",
        "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "table",
    }
)  # fmt: skip
_SKIPPED_TAGS = frozenset({"script", "style", "head", "title"})


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        # convert_charrefs=True turns entities such as &amp; and &oslash;
        # into normal characters for us.
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip_depth += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
            if tag == "li":
                self.parts.append("- ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            # In HTML a newline in the source is just whitespace; only tags
            # create line breaks.
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    """Convert an HTML fragment to readable plain text.

    Block elements become line breaks, list items get a ``- `` prefix and
    HTML entities are decoded. The result is meant for keyword matching and
    previews, not for rendering; it is never inserted into HTML unescaped.

    >>> html_to_text("<p>Vi s&oslash;ker</p><ul><li>Java</li><li>SQL</li></ul>")
    'Vi søker\\n- Java\\n- SQL'
    """
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()

    lines = []
    for raw_line in "".join(parser.parts).splitlines():
        line = re.sub(r" +", " ", raw_line).strip()
        if line and line != "-":
            lines.append(line)
    return "\n".join(lines)
