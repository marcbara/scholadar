"""Build small, valid synthetic PDFs without committing third-party papers.

The helper writes minimal PDF object/xref syntax because the tests need real,
pypdf-extractable text rather than visual fidelity.
"""

from __future__ import annotations


def _escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def build_minimal_pdf(pages_text: list[str]) -> bytes:
    """One page per entry in `pages_text` (empty string -> a real empty
    page, no Tj operators). Uses base-14 Helvetica so no embedded font
    data is needed."""
    if not pages_text:
        raise ValueError("build_minimal_pdf requires at least one page")

    next_id = 1
    catalog_id = next_id
    next_id += 1
    pages_id = next_id
    next_id += 1
    font_id = next_id
    next_id += 1

    page_ids = []
    content_ids = []
    for _ in pages_text:
        page_ids.append(next_id)
        next_id += 1
        content_ids.append(next_id)
        next_id += 1

    objects: dict[int, bytes] = {}
    objects[catalog_id] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode()
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_id] = f"<< /Type /Pages /Kids [{kids}] /Count {len(pages_text)} >>".encode()
    objects[font_id] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"

    for page_id, content_id, text in zip(page_ids, content_ids, pages_text, strict=True):
        objects[page_id] = (
            f"<< /Type /Page /Parent {pages_id} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/MediaBox [0 0 612 792] /Contents {content_id} 0 R >>"
        ).encode()

        lines = text.split("\n") if text else []
        stream_parts = ["BT", "/F1 12 Tf", "72 750 Td", "14 TL"]
        for i, line in enumerate(lines):
            if i > 0:
                stream_parts.append("T*")
            stream_parts.append(f"({_escape(line)}) Tj")
        stream_parts.append("ET")
        stream_body = "\n".join(stream_parts).encode("latin-1")
        objects[content_id] = f"<< /Length {len(stream_body)} >>\nstream\n".encode() + stream_body + b"\nendstream"

    buf = bytearray()
    buf += b"%PDF-1.4\n"
    offsets: dict[int, int] = {}
    all_ids = sorted(objects.keys())
    for oid in all_ids:
        offsets[oid] = len(buf)
        buf += f"{oid} 0 obj\n".encode()
        buf += objects[oid]
        buf += b"\nendobj\n"

    xref_offset = len(buf)
    max_id = max(all_ids)
    buf += f"xref\n0 {max_id + 1}\n".encode()
    buf += b"0000000000 65535 f \n"
    for oid in range(1, max_id + 1):
        buf += f"{offsets.get(oid, 0):010d} 00000 n \n".encode()
    buf += f"trailer\n<< /Size {max_id + 1} /Root {catalog_id} 0 R >>\n".encode()
    buf += f"startxref\n{xref_offset}\n%%EOF".encode()
    return bytes(buf)


def build_corrupt_pdf() -> bytes:
    """Has the %PDF- signature (passes the download-time check) but is not
    a parseable PDF beyond that — exercises the extraction FAILED path."""
    return b"%PDF-1.4\nthis is not a valid pdf body at all\n%%EOF"
