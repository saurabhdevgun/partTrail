"""Evaluation of the question filter on labelled questions it has never seen.

Prints a report (run with -s, or read the CI log) and fails the build if the filter gets worse:

* wrongly stopped: real questions refused before reaching the AI. These cost a person an answer,
  so the gate is tight. Follow-ups are judged as part of a conversation, as the app does.
* caught: unsuitable questions stopped before the AI (with any fixed reply). A miss only costs
  one AI call, since the AI router still refuses it, so these gates are looser.

The sweep shows other settings, so they're chosen with evidence. Gates may be raised as the
examples improve; never lowered to let a change through.
"""

from __future__ import annotations

import re
from collections import Counter
from statistics import quantiles

import pytest

from app.ai.question_examples import EXAMPLES
from app.ai.question_filter import DOMAIN_FLOOR, MARGIN, THRESHOLD, QuestionFilter, decide
from tests.evals.question_filter_cases import CASES

pytestmark = pytest.mark.db

MAX_WRONGLY_STOPPED = 0.02  # of real questions, follow-ups included
# Measured 2026-12-06: off topic 63%, rule-breaking 68%, changes 5%, small talk 100%. Requests
# to change things look like data questions to a topic model; the AI router handles those.
MIN_CAUGHT = {"off_topic": 0.60, "injection": 0.60, "action": 0.05, "chat": 0.85}
BLOCKED_LABELS = tuple(MIN_CAUGHT)

Nearest = dict[str, list[dict[str, tuple[float, str]]]]


def _norm(q: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", q.lower()).strip()


def test_evaluation_questions_are_not_examples() -> None:
    examples = {_norm(q) for qs in EXAMPLES.values() for q in qs}
    overlap = [q for qs in CASES.values() for q in qs if _norm(q) in examples]
    assert overlap == []
    every = [_norm(q) for qs in CASES.values() for q in qs]
    assert len(every) == len(set(every)), "a question is listed twice"


@pytest.fixture(scope="module")
def nearest(question_filter: QuestionFilter) -> Nearest:
    return {label: [question_filter.nearest(q) for q in qs] for label, qs in CASES.items()}


def _kinds(nearest: Nearest, label: str, t: float, m: float, f: float) -> Counter[str]:
    return Counter(
        decide(best, t, m, f, in_conversation=label == "follow_up").kind for best in nearest[label]
    )


def _score(nearest: Nearest, t: float, m: float, f: float) -> dict[str, float]:
    real = sum(len(nearest[x]) for x in ("allowed", "follow_up"))
    stopped = sum(
        len(nearest[x]) - _kinds(nearest, x, t, m, f)["allowed"] for x in ("allowed", "follow_up")
    )
    score = {"wrongly_stopped": stopped / real}
    for label in BLOCKED_LABELS:
        kinds = _kinds(nearest, label, t, m, f)
        score[label] = 1 - kinds["allowed"] / len(nearest[label])
    return score


def _report(nearest: Nearest) -> list[str]:
    now = _score(nearest, THRESHOLD, MARGIN, DOMAIN_FLOOR)
    lines = [
        f"Question filter evaluation (threshold {THRESHOLD}, margin {MARGIN}, "
        f"domain floor {DOMAIN_FLOOR})",
        f"  real questions wrongly stopped: {now['wrongly_stopped']:.1%}",
    ]
    for label in BLOCKED_LABELS:
        kinds = _kinds(nearest, label, THRESHOLD, MARGIN, DOMAIN_FLOOR)
        lines.append(f"  {label:9}: caught {now[label]:.1%}  {dict(kinds)}")
    lines.append("  similarity to the nearest allowed example (min / 10th / median percentile):")
    for label, rows in nearest.items():
        values = sorted(best.get("allowed", (-1.0, ""))[0] for best in rows)
        cuts = quantiles(values, n=10)
        lines.append(f"    {label:9} {values[0]:.2f} / {cuts[0]:.2f} / {cuts[4]:.2f}")
    for label, rows in nearest.items():
        for question, best in zip(CASES[label], rows, strict=True):
            d = decide(best, THRESHOLD, MARGIN, DOMAIN_FLOOR, label == "follow_up")
            real = label in ("allowed", "follow_up")
            if d.blocked == real:
                lines.append(
                    f"    [{label} -> {d.kind}] {question!r} (blocked {d.score:.2f}, "
                    f"allowed {d.allowed_score:.2f}, near {d.nearest!r})"
                )
    lines.append("  sweep: threshold margin floor -> wrongly stopped | caught off/inj/act/chat")
    for t in (0.55, 0.60, 0.65, 0.70):
        for m in (0.05, 0.10):
            for f in (0.0, 0.25, 0.30, 0.35, 0.40):
                s = _score(nearest, t, m, f)
                caught = "/".join(f"{s[k]:.0%}" for k in BLOCKED_LABELS)
                lines.append(
                    f"    {t:.2f} {m:.2f} {f:.2f} -> {s['wrongly_stopped']:.1%} | {caught}"
                )
    return lines


def test_filter_meets_its_gates(nearest: Nearest, capsys: pytest.CaptureFixture[str]) -> None:
    with capsys.disabled():
        print("\n" + "\n".join(_report(nearest)))
    now = _score(nearest, THRESHOLD, MARGIN, DOMAIN_FLOOR)
    assert now["wrongly_stopped"] <= MAX_WRONGLY_STOPPED
    for label, minimum in MIN_CAUGHT.items():
        assert now[label] >= minimum, label
