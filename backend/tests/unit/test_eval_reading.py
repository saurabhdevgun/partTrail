"""Reading documents without AI, scored on the sample set: is each one recognised as what it
is, and are its total and number found? Runs in every CI build; the pass marks are the floor.
"""

from __future__ import annotations

import shutil
from typing import cast

import pytest

from app.documents.extract import extract
from app.documents.sniff import FileType
from app.evals.documents import ReadScore, samples, score_reading
from app.evals.world import northline

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract missing"),
]

MIN_KIND = 0.85
MIN_TOTALS = 0.80
MIN_NUMBERS = 0.80


def share(values: list[bool | None]) -> float:
    counted = [v for v in values if v is not None]
    return sum(counted) / len(counted)


def test_documents_are_recognised_and_their_figures_found() -> None:
    world = northline()
    vendors = list(world.vendors)
    customers = [c.name for c in world.customers]
    scores: list[ReadScore] = [
        score_reading(s, extract(s.data, cast(FileType, s.file_type)), vendors, customers)
        for s in samples()
    ]
    table = "\n".join(
        f"{s.filename:28} wanted {s.kind_wanted:9} got {s.kind_found:9} "
        f"total {s.total_found} number {s.number_found}"
        for s in scores
    )
    print(table)  # in the test log, for the record
    assert share([s.kind_ok for s in scores]) >= MIN_KIND, table
    assert share([s.total_found for s in scores]) >= MIN_TOTALS, table
    assert share([s.number_found for s in scores]) >= MIN_NUMBERS, table
