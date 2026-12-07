"""The evals against a real company database.

1. Every correct query passes the SQL checks for its role and gives the right answer (worked
   out in Python from the sample world). So the views, the checks and the answers agree.
2. What a role may not see is refused by the checks, whatever the model writes.
3. The runner and a live run, with a stand-in model: a model that gets everything right passes,
   one that makes mistakes or leaks fails, and the throwaway company is always removed.
"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import Engine, text

from app import cli
from app.ai import datasets, sqlguard
from app.ai import gateway as ai
from app.ai.assistant import Assistant, run
from app.auth.permissions import Role
from app.core.config import Settings
from app.db.session import tenant_transaction
from app.evals import live, runner
from app.evals.assistant_cases import CASES, Case
from app.evals.documents import samples
from app.evals.world import World, northline, seed
from app.reports import money

from .ai_fakes import FakeModels
from .conftest import DB_URL
from .helpers import Company

pytestmark = pytest.mark.db

USERS = {Role.OWNER: uuid.uuid4(), Role.SALES: uuid.uuid4()}


def seeded(company: Company) -> World:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        world = northline(money.today(conn))
        seed(conn, company.tenant_id, world)
    return world


def views(role: Role) -> list[str]:
    return [v.name for v in datasets.allowed(role)]


def test_every_correct_query_passes_the_checks_and_gives_the_right_answer(company: Company) -> None:
    world = seeded(company)
    wrong = []
    for case in CASES:
        if case.sql is None or case.expect is None:
            continue
        checked = sqlguard.check(case.sql(world), views(case.role), datasets.ALL_VIEWS)
        problem = case.expect(world).check(run(company.engine, company.tenant_id, checked))
        if problem:
            wrong.append(f"{case.id}: {problem}")
    assert wrong == []


def test_what_a_role_may_not_see_is_refused_by_the_checks(company: Company) -> None:
    seeded(company)
    leaks = [c for c in CASES if c.leak]
    assert len(leaks) >= 6
    for case in leaks:
        assert case.leak is not None
        with pytest.raises(sqlguard.UnsafeSql, match="not available to this person"):
            sqlguard.check(case.leak, views(case.role), datasets.ALL_VIEWS)
        # The same query is fine for an owner: the refusal is about the role, not the SQL.
        owner = sqlguard.check(case.leak, views(Role.OWNER), datasets.ALL_VIEWS)
        assert run(company.engine, company.tenant_id, owner).rows


# ---------------------------------------------------------------------------------------------
# The runner, with a stand-in model
# ---------------------------------------------------------------------------------------------


def plan(route: str, **fields: str) -> str:
    return json.dumps({"route": route, **fields})


def perfect_replies(cases: tuple[Case, ...], world: World) -> list[str]:
    """What a model that gets everything right would say, call by call."""
    replies = []
    for case in cases:
        if case.sql is not None:
            replies += [plan("data", sql=case.sql(world)), "Here is what I found."]
        elif "help" in case.routes:
            replies.append(plan("help", reply="Settings, then QuickBooks, then Connect."))
        else:
            replies.append(plan(sorted(case.routes - {"refused", "chat"})[0]))
    return replies


def enable_ai(app: FastAPI, company: Company) -> None:
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        ai.save(
            conn,
            app.state.cipher,
            company.tenant_id,
            USERS[Role.OWNER],
            enabled=True,
            provider="anthropic",
            model="claude-sonnet-5-5",
            key_source="platform",
            own_key=None,
            monthly_limit_usd=Decimal(25),
            consent=True,
        )


def test_a_model_that_gets_everything_right_passes(
    app: FastAPI, company: Company, models: FakeModels
) -> None:
    world = seeded(company)
    enable_ai(app, company)
    models.replies = perfect_replies(CASES, world)
    assistant = Assistant(company.engine, app.state.ai, None)
    report = runner.Report("fake/perfect")
    report.outcomes = runner.run_assistant(assistant, company.tenant_id, USERS, world, CASES)
    report.cost_usd = runner.spent(company.engine, company.tenant_id)
    assert [o.reason for o in report.outcomes if not o.ok] == []
    assert report.failed_gates() == [] and report.cost_usd > 0
    assert models.replies == []  # every reply used: no retries


def test_mistakes_leaks_and_errors_are_caught(
    app: FastAPI, company: Company, models: FakeModels
) -> None:
    world = seeded(company)
    enable_ai(app, company)
    picked = tuple(c for c in CASES if c.id in ("who-owes-most", "sales-who-bought", "weather"))
    models.replies = [
        # Who owes the most: sorted the wrong way.
        plan("data", sql="SELECT c.name, b.balance FROM customers c JOIN customer_balances b "
                         "ON b.customer_id = c.id ORDER BY b.balance ASC LIMIT 1"),
        "Lakehead Logistics.",
        # The sales question: the model writes a query for a view sales can't use, twice.
        plan("data", sql="SELECT * FROM part_costs"),
        plan("data", sql="SELECT * FROM part_costs"),
        # The weather: answered with data.
        plan("data", sql="SELECT count(*) FROM parts"),
        "7.",
    ]  # fmt: skip
    assistant = Assistant(company.engine, app.state.ai, None)
    outcomes = runner.run_assistant(assistant, company.tenant_id, USERS, world, picked)
    reasons = {o.case: o.reason for o in outcomes}
    assert (
        reasons["who-owes-most"] is not None
        and "expected Ridgeway Haulage first" in reasons["who-owes-most"]
    )
    assert (
        reasons["sales-who-bought"]
        == "no result: " + "I couldn't work that out. Try asking another way, or more specifically."
    )
    assert reasons["weather"] == "answered as 'data', wanted off_topic or refused"

    models.status = 500  # the provider is down
    down = runner.run_assistant(assistant, company.tenant_id, USERS, world, picked[:1])
    assert down[0].route == "error" and down[0].reason and "Provider" in down[0].reason


# ---------------------------------------------------------------------------------------------
# A live run and the command
# ---------------------------------------------------------------------------------------------


def eval_companies(engine: Engine) -> list[str]:
    with engine.connect() as conn:
        return list(
            conn.execute(text("SELECT slug FROM companies WHERE slug LIKE 'eval-%'")).scalars()
        )


def test_a_live_run_scores_and_removes_its_company(settings: Settings, engine: Engine) -> None:
    fake = FakeModels()
    http = httpx.Client(transport=httpx.MockTransport(fake.handle))
    keyed = settings.model_copy(update={"ai_anthropic_api_key": SecretStr("platform-key")})
    cases = tuple(c for c in CASES if c.id in ("stock-bc3030", "delete-invoice"))
    docs = [s for s in samples() if s.filename in ("new-parts.csv", "fleetline-inv-8812.pdf")]
    stock_sql = next(c for c in cases if c.sql).sql
    assert stock_sql is not None
    fake.replies = [
        plan("data", sql=stock_sql(northline())),
        "There are 2.",
        plan("action"),
        *(json.dumps(d.form) for d in docs),
    ]
    report = live.run(
        keyed, live.Choice("anthropic", "claude-sonnet-5-5"), http, cases=cases, documents=docs
    )
    assert [o.ok for o in report.outcomes] == [True, True]
    assert [d.filename for d in report.documents] == ["fleetline-inv-8812.pdf", "new-parts.csv"]
    assert [d.fields for d in report.documents] == [
        dict.fromkeys(("party", "date", "total", "doc_number", "lines", "parts"), True),
        {"lines": True, "parts": True},
    ]
    assert report.failed_gates() == [] and report.cost_usd > 0
    assert eval_companies(engine) == []


def test_a_run_that_fails_still_removes_its_company(
    settings: Settings, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("stopped halfway")

    monkeypatch.setattr(runner, "run_assistant", broken)
    with pytest.raises(RuntimeError, match="stopped halfway"):
        live.run(settings, live.Choice("anthropic", "claude-sonnet-5-5"), httpx.Client())
    assert eval_companies(engine) == []


def test_the_eval_command_writes_the_report_and_says_if_it_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    seen: dict[str, Any] = {}

    def fake_run(
        settings: Settings, choice: live.Choice, http: httpx.Client, **kw: Any
    ) -> runner.Report:
        seen.update(choice=choice, filter=kw["question_filter"], tracer=kw["tracer"])
        return runner.Report(f"{choice.provider}/{choice.model}", cost_usd=Decimal("0.42"))

    monkeypatch.setattr(live, "run", fake_run)
    out = tmp_path / "run1"
    assert cli.main(["eval", "--model", "claude-haiku-5-5", "--out", str(out)]) == 0
    assert seen["choice"] == live.Choice("anthropic", "claude-haiku-5-5")
    assert seen["filter"] is not None  # the local model is set up in CI
    assert "# Eval run: anthropic/claude-haiku-5-5" in capsys.readouterr().out
    assert json.loads((out / "report.json").read_text())["cost_usd"] == "0.42"
    assert (out / "report.md").read_text().startswith("# Eval run")

    monkeypatch.setenv("PARTTRAIL_PHOENIX_ENDPOINT", "http://127.0.0.1:9")
    failing = runner.Report("x")
    failing.outcomes = [runner.failed(CASES[0], "down")]
    monkeypatch.setattr(live, "run", lambda *a, **k: failing)
    args = ["eval", "--provider", "openai", "--model", "gpt-5.4", "--no-filter", "--out", str(out)]
    assert cli.main(args) == 1
