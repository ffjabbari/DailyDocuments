"""Remove numbers that identify a person or an account before any text is stored, embedded or sent to a model (Fred's rule: his SSN
is never stored). Files in Google are untouched; only DailyDocuments' copy of their text is cleaned.
"""
from __future__ import annotations
import re
MARK = "[number removed]"
PATTERNS = [
    re.compile(r"(?<![\d-])\d{3}[- .]\d{2}[- .]\d{4}(?![\d-])"),                 # SSN / ITIN: 123-45-6789, 123 45 6789
    re.compile(r"(?<![\d-])\d{2}-\d{7}(?![\d-])"),                                # EIN: 12-3456789
    re.compile(r"(?<![\d])(?:\d[ -]?){12,18}\d(?![\d])"),                         # card and account numbers: 13 to 19 digits
    re.compile(r"(?<![\d.,$-])\d{9}(?![\d%]|[.,]\d)"),                                 # 9 digits in a row: SSN, routing or account number
]


def redact(text: str, cells: bool = False) -> str:
    """cells=True for spreadsheet text (CSV): each cell is checked on its own, so a 9-digit account number between commas is caught."""
    if cells:
        text = text.replace(",", ", ")
    for p in PATTERNS:
        text = p.sub(MARK, text)
    return text
