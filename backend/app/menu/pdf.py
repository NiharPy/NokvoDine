"""A menu PDF, reduced to text a model can read.

`pypdf`, NOT PyMuPDF. PyMuPDF is the library everyone reaches for on PDF work
and it is **AGPL** — a licensing problem for a commercial product, and one that
is far cheaper to avoid now than to unpick later. `pypdf` is BSD and reads the
text layer, which is all this needs. If rasterising is ever added for scanned
menus, `pypdfium2` is the permissive renderer; do not reach for PyMuPDF or
`pdf2image` without a licence decision.

TEXT LAYER ONLY, AND IT FAILS LOUDLY WITHOUT ONE. Plenty of restaurant menus
are designed artwork exported flat, or a photograph of a laminated card — no
text layer, nothing to extract. `NoTextLayer` exists so that case reaches a rep
as "this looks like a scan" rather than as an import that succeeds and proposes
nothing, which looks identical to a menu the model simply failed at.

Nothing here touches a model, a database, or the network.
"""

from __future__ import annotations

import io
import logging

from pypdf import PdfReader
from pypdf.errors import PdfReadError

log = logging.getLogger("nokvo.menu.pdf")

#: Beyond this, a menu is a catalogue and something has gone wrong. Bounds the
#: model call that follows, which is the expensive half.
MAX_PAGES = 40

#: A page with less than this is a cover, a photo, or a decorative divider.
#: Kept low: a drinks page really can be two short lines.
MIN_PAGE_CHARS = 20


class PdfUnreadable(RuntimeError):
    """The file is not a PDF we can open. The message is shown to a person."""


class NoTextLayer(PdfUnreadable):
    """Opened fine, and there is no text in it.

    Its own type because the remedy is completely different: an unreadable file
    means try another file, and this means the file is a picture of a menu and
    needs a human or a vision model.
    """


def read_pages(data: bytes) -> list[str]:
    """Per-page text, in order, from PDF bytes.

    Returns one entry per page including the near-empty ones, so a dish's
    `page` number matches what the reviewer sees in their own PDF viewer.
    Dropping blank pages here would shift every number after them.
    """
    try:
        reader = PdfReader(io.BytesIO(data))
    except (PdfReadError, ValueError, OSError) as exc:
        raise PdfUnreadable(
            "That file could not be opened as a PDF. If it was exported from a "
            "design tool, try re-saving it as a standard PDF."
        ) from exc

    if reader.is_encrypted:
        # Attempting an empty-password decrypt would work for some files and
        # is a rabbit hole; a password-protected menu is a conversation with
        # the restaurant, not a parsing problem.
        raise PdfUnreadable(
            "That PDF is password-protected. Please upload an unlocked copy."
        )

    pages = reader.pages[:MAX_PAGES]
    if len(reader.pages) > MAX_PAGES:
        log.warning(
            "menu pdf has %s pages; reading the first %s",
            len(reader.pages), MAX_PAGES,
        )

    out: list[str] = []
    for number, page in enumerate(pages, start=1):
        try:
            out.append((page.extract_text() or "").strip())
        except Exception:  # noqa: BLE001 - one bad page must not lose the rest
            # pypdf raises a wide variety on malformed content streams. A page
            # that will not parse is an empty page, not a failed import.
            log.warning("menu pdf: page %s could not be read", number)
            out.append("")

    if sum(len(text) for text in out) < MIN_PAGE_CHARS:
        raise NoTextLayer(
            "We couldn't find any text in that PDF — it looks like a scan or an "
            "image. Please upload a PDF exported from the original document, or "
            "add the dishes by hand."
        )

    return out
