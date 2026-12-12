"""Tests for html_to_text."""

from instapyper import html_to_text


class TestHtmlToText:
    """Tests for HTML to text conversion."""

    def test_simple_html(self) -> None:
        html = "<p>Hello World</p>"
        text = html_to_text(html)
        assert text == "Hello World"

    def test_paragraphs(self) -> None:
        html = "<p>First paragraph</p><p>Second paragraph</p>"
        text = html_to_text(html)
        assert text is not None
        assert "First paragraph" in text
        assert "Second paragraph" in text

    def test_line_breaks(self) -> None:
        html = "Line one<br>Line two"
        text = html_to_text(html)
        assert text is not None
        assert "Line one" in text
        assert "Line two" in text

    def test_whitespace_normalization(self) -> None:
        html = "<p>Too    many   spaces</p>"
        text = html_to_text(html)
        assert text is not None
        assert "Too many spaces" in text

    def test_none_input(self) -> None:
        assert html_to_text(None) is None

    def test_empty_input(self) -> None:
        assert html_to_text("") is None
