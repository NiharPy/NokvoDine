"""Reading a menu PDF, and refusing to pretend when it cannot be read."""

from __future__ import annotations

import pytest

from app.menu.pdf import MAX_PAGES, NoTextLayer, PdfUnreadable, read_pages
from tests.menu.conftest import make_pdf


def test_text_comes_back_page_by_page():
    data = make_pdf([["STARTERS", "Paneer Tikka 220"], ["Mutton Biryani 320"]])

    pages = read_pages(data)

    assert len(pages) == 2
    assert "Paneer Tikka 220" in pages[0]
    assert "Mutton Biryani 320" in pages[1]


def test_a_blank_page_keeps_its_place_in_the_numbering():
    """Dropping empty pages would shift every page number after them.

    The `page` a reviewer sees has to match what their own PDF viewer shows,
    or "check page 3" sends them to the wrong place.
    """
    data = make_pdf([["Mutton Biryani 320"], [], ["Gulab Jamun 90"]])

    pages = read_pages(data)

    assert len(pages) == 3
    assert pages[1] == ""
    assert "Gulab Jamun" in pages[2]


def test_a_menu_with_no_text_layer_is_refused_by_name():
    """THE SCANNED-MENU CASE, and why it has its own exception.

    A photographed or flattened menu extracts nothing. Returning an empty
    success would look identical to a menu the model simply failed at, and the
    two need completely different advice.
    """
    with pytest.raises(NoTextLayer) as caught:
        read_pages(make_pdf([[]]))

    # The message is shown to a rep standing in a restaurant, so it has to say
    # what to do rather than what went wrong.
    assert "scan" in str(caught.value).lower()


def test_something_that_is_not_a_pdf_is_refused():
    with pytest.raises(PdfUnreadable):
        read_pages(b"this is a photograph, not a pdf")


def test_a_truncated_pdf_does_not_crash_the_import():
    """Half a file is a failed import with a sentence, never a traceback."""
    data = make_pdf([["Mutton Biryani 320"]])

    with pytest.raises(PdfUnreadable):
        read_pages(data[: len(data) // 3])


def test_a_very_long_menu_is_capped():
    """A 200-page PDF is a catalogue, and each page costs a model call."""
    data = make_pdf([[f"Dish {n} 120"] for n in range(MAX_PAGES + 10)])

    assert len(read_pages(data)) == MAX_PAGES
