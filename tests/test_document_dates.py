"""Which date a document is filed under (Grok review, Low)."""
from datetime import datetime

import pytest

from hermes_organizer.naming import extract_date

NONE = datetime(2000, 1, 1)


@pytest.mark.parametrize("text,expected", [
    # The label belongs to the date it introduces, not the next one.
    ("DOB 01/15/1990 Issued 03/02/2026", "2026-03-02"),
    ("Expires 01/15/2027 Issued: 03/02/2026", "2026-03-02"),
    ("10/12/2026 DOB: 01/15/1990", "2026-10-12"),
    ("EXP 12/2029 paid 03/02/2026", "2026-03-02"),
    # The label comes after its date.
    ("01/15/1990 (Date of Birth)\nIssued March 2, 2026", "2026-03-02"),
    ("1990-01-15 date of birth", None),
    ("Receipt 10/12/2026 valid thru: see store", "2026-10-12"),
    # OCR noise.
    ("DATE OF B1RTH 01/15/1990\nDATE 03/02/2026", "2026-03-02"),
    ("D0B:01/15/1990 03/02/2026", "2026-03-02"),
    ("DATEOFBIRTH 01/15/1990", None),
    ("Total 3.10 10/12/9026", None),
    # Other languages.
    ("Fecha de nacimiento 15/01/1990 Fecha: 25/02/2026", "2026-02-25"),
    ("Date de naissance : 1990-01-15", None),
    ("Geburtsdatum: 15/01/1990", None),
    ("GÜLTIG BIS 2026-12-01", None),
    ("Data di nascita 1990-01-15", None),
    # Words that only contain a label's letters.
    ("Expense report 03/02/2026", "2026-03-02"),
    ("newborn clinic 03/02/2026", "2026-03-02"),
    # Day first, when it cannot be anything else.
    ("Fecha 25/12/2025", "2025-12-25"),
    ("Statement period October 2026", "2026-10-01"),
    ("Oct 2026 statement", "2026-10-01"),
    ("October 12, 2026", "2026-10-12"),
])
def test_document_date(text, expected):
    found = extract_date(text, fallback=NONE)
    want = datetime.fromisoformat(expected) if expected else NONE
    assert found == want
