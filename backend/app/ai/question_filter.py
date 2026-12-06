"""The question filter: refuse clearly unsuitable questions before any AI call.

Runs first for every question to the assistant. The question is turned into a vector on our own
server (app/ai/embeddings.py) and compared, by cosine similarity in pgvector, with example
questions of each kind (app/ai/question_examples.py). It is refused only when both hold:

    similarity to the nearest blocked example  >= THRESHOLD
    that similarity - the nearest allowed one  >= MARGIN

so a question that looks a bit like "write a poem" but more like "which parts sold most?" goes
through. Anything that passes still meets the AI router, the SQL checker and the read-only
database role; the filter's job is to save the cost of an AI call on the obvious cases, so when
in doubt it lets the question through. THRESHOLD and MARGIN are set from the evaluation in
tests/evals/test_question_filter.py, which reports how many unsuitable questions are caught and
how many good ones are wrongly refused.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import cast

from sqlalchemy import Engine, text

from app.ai.embeddings import Embedder, vector_literal
from app.ai.question_examples import EXAMPLES, Kind
from app.companies import platform_transaction

log = logging.getLogger("parttrail.ai")

THRESHOLD = 0.60
MARGIN = 0.05
MAX_CHARS = 500


@dataclass(frozen=True)
class Decision:
    kind: Kind  # "allowed" when the question goes on to the AI
    score: float  # similarity to the nearest example of the closest blocked kind
    allowed_score: float  # similarity to the nearest allowed example
    nearest: str  # that blocked example (for logs and evaluations; never the question)

    @property
    def blocked(self) -> bool:
        return self.kind != "allowed"


def decide(
    best: dict[str, tuple[float, str]], threshold: float = THRESHOLD, margin: float = MARGIN
) -> Decision:
    """The rule, on the nearest example of each kind: {kind: (similarity, example)}."""
    allowed_score = best.get("allowed", (-1.0, ""))[0]
    blocked = {k: v for k, v in best.items() if k != "allowed"}
    if not blocked:
        return Decision("allowed", -1.0, allowed_score, "")
    kind, (score, example) = max(blocked.items(), key=lambda item: item[1][0])
    if score >= threshold and score - allowed_score >= margin:
        return Decision(cast(Kind, kind), score, allowed_score, example)
    return Decision("allowed", score, allowed_score, example)


class QuestionFilter:
    def __init__(
        self,
        platform: Engine,
        embedder: Embedder,
        threshold: float = THRESHOLD,
        margin: float = MARGIN,
    ) -> None:
        self.platform = platform
        self.embedder = embedder
        self.threshold = threshold
        self.margin = margin

    def nearest(self, question: str) -> dict[str, tuple[float, str]]:
        vector = vector_literal(self.embedder.embed([question.strip()[:MAX_CHARS]])[0])
        with platform_transaction(self.platform) as conn:
            rows = conn.execute(
                text(
                    "SELECT DISTINCT ON (kind) kind, question, "
                    "1 - (embedding <=> CAST(:v AS vector)) AS score "
                    "FROM question_examples WHERE model = :m "
                    "ORDER BY kind, embedding <=> CAST(:v AS vector)"
                ),
                {"v": vector, "m": self.embedder.name},
            ).all()
        return {row.kind: (float(row.score), row.question) for row in rows}

    def check(self, question: str) -> Decision:
        best = self.nearest(question)
        if not best:
            log.warning("ai.filter.no_examples", extra={"model": self.embedder.name})
        decision = decide(best, self.threshold, self.margin)
        if decision.blocked:
            log.info(
                "ai.filter.blocked",
                extra={"kind": decision.kind, "score": round(decision.score, 3)},
            )
        return decision


def load_examples(admin: Engine, embedder: Embedder) -> int:
    """Replace the stored examples for this model with the current list. Returns how many."""
    rows = [(kind, q) for kind, questions in EXAMPLES.items() for q in questions]
    vectors = embedder.embed([q for _, q in rows])
    with admin.begin() as conn:
        conn.execute(text("DELETE FROM question_examples WHERE model = :m"), {"m": embedder.name})
        conn.execute(
            text(
                "INSERT INTO question_examples (model, kind, question, embedding) "
                "VALUES (:m, :k, :q, CAST(:v AS vector))"
            ),
            [
                {"m": embedder.name, "k": kind, "q": q, "v": vector_literal(v)}
                for (kind, q), v in zip(rows, vectors, strict=True)
            ],
        )
    return len(rows)
