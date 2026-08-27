"""A real PDF, built here rather than committed as a binary.

WHY GENERATE ONE. `pypdf` reads a text layer, so the fixture has to be a PDF
with actual text objects in it — a committed blob would test the same thing
while being unreadable in review and unexplainable when it breaks. This writes
the minimum valid PDF that carries text, with the cross-reference offsets
computed rather than guessed, so a reviewer can see exactly what the parser is
being handed.

There is deliberately no reportlab. One test fixture is not worth a dependency
in `requirements.txt` that ships to production.
"""

from __future__ import annotations


def _escape(text: str) -> bytes:
    return (
        text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    ).encode("latin-1", "replace")


def make_pdf(pages: list[list[str]]) -> bytes:
    """A PDF with one page per entry, each carrying the given lines.

    Pass `[[]]` for a page with no text — that is how the scanned-menu case is
    modelled, and it must reach `NoTextLayer` rather than an empty success.
    """
    objects: list[bytes] = []

    page_count = len(pages)
    # 1 catalog, 2 pages, then per page: a page object and a content stream,
    # and finally the font. Ids are assigned up front so /Kids can name them.
    page_ids = [3 + (i * 2) for i in range(page_count)]
    content_ids = [4 + (i * 2) for i in range(page_count)]
    font_id = 3 + page_count * 2

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = b" ".join(f"{pid} 0 R".encode() for pid in page_ids)
    objects.append(
        b"<< /Type /Pages /Kids [" + kids + b"] /Count "
        + str(page_count).encode() + b" >>"
    )

    for index, lines in enumerate(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {content_ids[index]} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )

        body = b"BT /F1 12 Tf 72 720 Td 14 TL\n"
        for line in lines:
            body += b"(" + _escape(line) + b") Tj T*\n"
        body += b"ET"
        objects.append(
            b"<< /Length " + str(len(body)).encode() + b" >>\nstream\n"
            + body + b"\nendstream"
        )

    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, payload in enumerate(objects, start=1):
        offsets.append(len(out))
        out += str(number).encode() + b" 0 obj\n" + payload + b"\nendobj\n"

    xref_at = len(out)
    out += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n"
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        b"trailer\n<< /Size " + str(len(objects) + 1).encode()
        + b" /Root 1 0 R >>\nstartxref\n" + str(xref_at).encode() + b"\n%%EOF\n"
    )
    return bytes(out)
