"""PDF parsing: one record per page, cached to disk as JSON.

Page numbers are kept 0-indexed internally (matching FinanceBench's
`evidence_page_num`); reports show both 0-indexed and 1-indexed numbers.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent.parent
PDF_DIR = ROOT / "pdfs"
CACHE_DIR = ROOT / "cache" / "pages"


def _clean(text: str) -> str:
    # PyMuPDF emits one token per line for many tables; collapse runs of
    # whitespace-only lines but keep line structure so tables stay readable.
    text = text.replace(" ", " ")
    text = re.sub(r"(?:\s?\.){4,}", " ", text)  # dot leaders in tables
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _page_text(page: "pymupdf.Page") -> str:
    """Extract text with rows re-assembled.

    The default text mode splits table cells onto separate lines, which loses
    the label/value association. Grouping words by their vertical position
    rebuilds each visual row ("Net income  5,363  4,869  5,058").
    """
    words = page.get_text("words")  # x0, y0, x1, y1, word, block, line, wno
    if not words:
        return ""
    items = sorted(((w[1] + w[3]) / 2, w[0], w[2], w[4]) for w in words)
    rows: list[list[tuple]] = []  # each item: (y_mid, x0, x1, word)
    for it in items:
        if rows and abs(rows[-1][0][0] - it[0]) <= 3:
            rows[-1].append(it)
        else:
            rows.append([it])
    lines = []
    for row in rows:
        row.sort(key=lambda w: w[1])
        parts, prev_x1 = [], None
        for _, x0, x1, word in row:
            if prev_x1 is not None:
                parts.append("  " if x0 - prev_x1 > 8 else " ")
            parts.append(word)
            prev_x1 = x1
        lines.append("".join(parts))
    return "\n".join(lines)


def load_pages(doc_name: str) -> list[dict]:
    """Return [{"page": i, "text": str}, ...] for a document (cached)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = CACHE_DIR / f"{doc_name}.json"
    if cache.exists():
        return json.loads(cache.read_text())
    pages = []
    with pymupdf.open(PDF_DIR / f"{doc_name}.pdf") as doc:
        for i, page in enumerate(doc):
            pages.append({"page": i, "text": _clean(_page_text(page))})
    cache.write_text(json.dumps(pages))
    return pages
