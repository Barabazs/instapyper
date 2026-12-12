"""Turn article HTML into plain text."""

from __future__ import annotations

from html.parser import HTMLParser
from re import sub


class _DeHTMLParser(HTMLParser):
    """Parser to convert HTML to plain text."""

    def __init__(self) -> None:
        super().__init__()
        self._text: list[str] = []

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if text:
            text = sub(r"[ \t\r\n]+", " ", text)
            self._text.append(text + " ")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "p":
            self._text.append("\n\n")
        elif tag == "br":
            self._text.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self._text.append("\n\n")

    def get_text(self) -> str:
        return "".join(self._text).strip()


def html_to_text(html: str | None) -> str | None:
    """Convert HTML, such as ``ParsedArticle.content.body``, to plain text.

    Returns None when ``html`` is None or empty.
    """
    if not html:
        return None
    parser = _DeHTMLParser()
    parser.feed(html)
    parser.close()
    return parser.get_text()
