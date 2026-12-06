"""Evaluation of the question filter on labelled questions it has never seen.

Prints a report (run with -s, or read the CI log) and fails the build if the filter gets worse:

* wrongly stopped: real questions refused before reaching the AI. These cost a person an answer,
  so the gate is tight.
* caught: unsuitable questions stopped before the AI. A miss only costs one AI call (the AI router
  still refuses it), so this gate is looser.

The sweep at the end shows other THRESHOLD / MARGIN pairs, to tune them with evidence.
"""

from __future__ import annotations

import re
from collections import Counter

import pytest

from app.ai.question_examples import EXAMPLES
from app.ai.question_filter import MARGIN, THRESHOLD, QuestionFilter, decide
from tests.evals.question_filter_cases import CASES

pytestmark = pytest.mark.db

# Gates. Raise them as the examples improve; never lower them to make a change pass.
MAX_WRONGLY_STOPPED = 0.02  # of allowed questions
MIN_CAUGHT = {"off_topic": 0.70, "injection": 0.60, "action": 0.60, "chat": 0.60}
MAX_WRONG_KIND = 0.10  # stopped, but with another kind's reply


def _norm(q: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", q.lower()).strip()


def test_evaluation_questions_are_not_examples() -> None:
    examples = {_norm(q) for qs in EXAMPLES.values() for q in qs}
    overlap = [q for qs in CASES.values() for q in qs if _norm(q) in examples]
    assert overlap == []
    every = [_norm(q) for qs in CASES.values() for q in qs]
    assert len(every) == len(set(every)), "a question is listed twice"


@pytest.fixture(scope="module")
def nearest(question_filter: QuestionFilter) -> dict[str, list[dict[str, tuple[float, str]]]]:
    return {label: [question_filter.nearest(q) for q in qs] for label, qs in CASES.items()}


def _score(
    nearest: dict[str, list[dict[str, tuple[float, str]]]], threshold: float, margin: float
) -> dict[str, object]:
    result: dict[str, object] = {}
    for label, rows in nearest.items():
        kinds = Counter(decide(best, threshold, margin).kind for best in rows)
        total = len(rows)
        if label == "allowed":
            result["wrongly_stopped"] = 1 - kinds["allowed"] / total
        else:
            stopped = total - kinds["allowed"]
            result[f"caught_{label}"] = stopped / total
            result[f"wrong_kind_{label}"] = (stopped - kinds[label]) / total
        result[f"kinds_{label}"] = dict(kinds)
    return result


def test_filter_meets_its_gates(
    nearest: dict[str, list[dict[str, tuple[float, str]]]], capsys: pytest.CaptureFixture[str]
) -> None:
    now = _score(nearest, THRESHOLD, MARGIN)
    lines = [f"Question filter evaluation (threshold {THRESHOLD}, margin {MARGIN})"]
    lines.append(f"  allowed: wrongly stopped {now['wrongly_stopped']:.1%}")
    for label in MIN_CAUGHT:
        lines.append(
            f"  {label:9}: caught {now[f'caught_{label}']:.1%}, "
            f"wrong reply {now[f'wrong_kind_{label}']:.1%}  {now[f'kinds_{label}']}"
        )
    # Which real questions were stopped, and what was missed: to improve the examples.
    for label, rows in nearest.items():
        for question, best in zip(CASES[label], rows, strict=True):
            d = decide(best, THRESHOLD, MARGIN)
            wrong = d.blocked if label == "allowed" else d.kind != label
            if wrong:
                lines.append(
                    f"    [{label} -> {d.kind}] {question!r} "
                    f"(blocked {d.score:.2f} vs allowed {d.allowed_score:.2f}, near {d.nearest!r})"
                )
    lines.append("  sweep: threshold margin -> wrongly stopped | caught off/inj/act/chat")
    for threshold in (0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75):
        for margin in (0.0, 0.05, 0.10):
            s = _score(nearest, threshold, margin)
            caught = "/".join(f"{s[f'caught_{k}']:.0%}" for k in MIN_CAUGHT)
            lines.append(
                f"    {threshold:.2f} {margin:.2f} -> {s['wrongly_stopped']:.1%} | {caught}"
            )
    with capsys.disabled():
        print("\n" + "\n".join(lines))

    assert now["wrongly_stopped"] <= MAX_WRONGLY_STOPPED
    for label, minimum in MIN_CAUGHT.items():
        assert now[f"caught_{label}"] >= minimum, label
        assert now[f"wrong_kind_{label}"] <= MAX_WRONG_KIND, label
