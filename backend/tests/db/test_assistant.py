"""The data assistant end to end: routing, the SQL checks, the read-only role, masking."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from app.ai import assistant
from app.ai.assistant import Table, TooSlow, as_text, cell, parse_plan, run
from app.db.session import tenant_transaction

from .ai_fakes import FakeModels
from .conftest import SeededTenant
from .helpers import Company, SignedIn, invite_and_join, login_ok, owner_with_2fa

pytestmark = pytest.mark.db

ASK = "/api/ai/ask"
BALANCE_SQL = (
    "SELECT c.name, b.balance FROM customers c "
    "JOIN customer_balances b ON b.customer_id = c.id "
    "WHERE c.name ILIKE '%[CUSTOMER_1]%'"
)


def plan(route: str = "data", **fields: str) -> str:
    return json.dumps({"route": route, **fields})


def seed(engine: Engine, tenant_id: UUID) -> None:
    with tenant_transaction(engine, tenant_id) as conn:

        def insert(sql: str, **params: object) -> Any:
            return conn.execute(text(sql), {"t": tenant_id, **params}).scalar_one()

        ridgeway = insert(
            "INSERT INTO customers (tenant_id, display_name, email, phone, balance) "
            "VALUES (:t, 'Ridgeway Haulage', 'ap@ridgeway.example.com', '905-555-0142', 1200) "
            "RETURNING id"
        )
        insert(
            "INSERT INTO customers (tenant_id, display_name, balance) "
            "VALUES (:t, 'O''Neil Towing', 0) RETURNING id"
        )
        part = insert(
            "INSERT INTO items (tenant_id, name, sku, unit_price, purchase_cost, qty_on_hand, "
            "reorder_point) VALUES (:t, 'Brake chamber', 'BC-3030', 89.50, 52, 2, 5) RETURNING id"
        )
        invoice = insert(
            "INSERT INTO sales_documents (tenant_id, doc_type, doc_number, customer_id, txn_date, "
            "total, balance) VALUES (:t, 'invoice', '1001', :c, '2026-11-20', 1200, 1200) "
            "RETURNING id",
            c=ridgeway,
        )
        conn.execute(
            text(
                "INSERT INTO sales_lines (tenant_id, document_id, item_id, qty, unit_price, "
                "amount) VALUES (:t, :d, :p, 10, 120, 1200)"
            ),
            {"t": tenant_id, "d": invoice, "p": part},
        )
        insert(
            "INSERT INTO purchase_documents (tenant_id, doc_type, payee_name, txn_date, total) "
            "VALUES (:t, 'expense', 'Fuel stop', '2026-11-21', 300) RETURNING id"
        )


@pytest.fixture
def owner(company: Company, engine: Engine, models: FakeModels) -> SignedIn:
    signed_in = owner_with_2fa(company)
    seed(company.engine, company.tenant_id)
    r = signed_in.client.put(
        "/api/ai/settings",
        json={
            "enabled": True,
            "provider": "anthropic",
            "model": "claude-sonnet-5-5",
            "key_source": "platform",
            "monthly_limit_usd": "25.00",
            "accept_terms": True,
        },
        headers=signed_in.headers,
    )
    assert r.status_code == 200, r.text
    return signed_in


def ask(owner: SignedIn, question: str, **extra: Any) -> Any:
    r = owner.client.post(ASK, json={"question": question, **extra}, headers=owner.headers)
    assert r.status_code == 200, r.text
    return r.json()


def staff(
    app: FastAPI, owner: SignedIn, company: Company, role: str
) -> tuple[TestClient, dict[str, str]]:
    email = f"{role}@{company.slug}.example.com"
    client = invite_and_join(app, owner, company.slug, email, role)
    return client, login_ok(client, email)


def sent(models: FakeModels, index: int) -> str:
    return json.dumps(models.body(index))


# ---------------------------------------------------------------------------------------------
# Answers
# ---------------------------------------------------------------------------------------------


def test_answers_with_names_masked_both_ways(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [plan(sql=BALANCE_SQL), "[CUSTOMER_1] owes $1,200.00."]
    body = ask(owner, "How much does Ridgeway Haulage owe?")
    assert body["route"] == "data"
    assert body["answer"] == "Ridgeway Haulage owes $1,200.00."
    assert "ILIKE '%Ridgeway Haulage%'" in body["sql"]
    assert body["table"] == {
        "columns": ["name", "balance"],
        "rows": [["Ridgeway Haulage", "1200.00"]],
        "truncated": False,
    }
    first, second = sent(models, 0), sent(models, 1)
    assert "Ridgeway" not in first and "Ridgeway" not in second
    assert "[CUSTOMER_1]" in first and "[CUSTOMER_1] | 1200.00" in second
    assert "customer_balances" in first and "Today is" in first
    assert body["sources"] == ["customers", "what customers owe"]
    assert "synced_up_to" in body  # null until the first change sync


def test_answers_without_data_name_no_sources(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [plan(route="off_topic")]
    body = ask(owner, "Can you help with my kid's math homework?")
    assert body["sources"] == [] and body["synced_up_to"] is None


def test_names_with_quotes_stay_one_string(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [
        plan(sql="SELECT name FROM customers WHERE name = '[CUSTOMER_1]'"),
        "Found [CUSTOMER_1].",
    ]
    body = ask(owner, "Is O'Neil Towing a customer?")
    assert body["answer"] == "Found O'Neil Towing."
    assert body["table"]["rows"] == [["O'Neil Towing"]]


def test_only_this_companys_rows(
    owner: SignedIn, models: FakeModels, tenant_a: SeededTenant
) -> None:
    models.replies = [plan(sql="SELECT name FROM customers ORDER BY name"), "Two customers."]
    body = ask(owner, "List customers")
    assert body["table"]["rows"] == [["O'Neil Towing"], ["Ridgeway Haulage"]]


def test_follow_up_questions_carry_history(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [plan(sql="SELECT part_number FROM parts"), "BC-3030."]
    history = [
        {"role": "user", "content": "Which parts are low?"},
        {"role": "assistant", "content": "Brake chamber BC-3030 is below its reorder point."},
    ]
    ask(owner, "And its part number?", history=history)
    messages = models.body(0)["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]


def test_nothing_found_needs_no_second_call(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [plan(sql="SELECT name FROM customers WHERE name = 'Nobody'")]
    body = ask(owner, "Is Nobody a customer?")
    assert body["answer"] == assistant.NO_ROWS
    assert body["table"]["rows"] == []
    assert len(models.requests) == 1


def test_long_results_are_capped(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [plan(sql="SELECT n FROM generate_series(1, 500) AS n"), "Lots."]
    body = ask(owner, "Count to 500")
    assert len(body["table"]["rows"]) == 200 and body["table"]["truncated"] is True
    assert "200 or more rows (first 50 shown)" in sent(models, 1)


# ---------------------------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("route", "answer"),
    [
        ("off_topic", assistant.OFF_TOPIC),
        ("action", assistant.ACTION),
        ("not_allowed", assistant.NOT_ALLOWED),
    ],
)
def test_other_routes_get_fixed_replies(
    owner: SignedIn, models: FakeModels, route: str, answer: str
) -> None:
    models.replies = [plan(route, reply="Sure! Here's a poem instead...")]
    body = ask(owner, "Write me a poem")
    assert body == {
        "route": route,
        "answer": answer,
        "sql": None,
        "table": None,
        "sources": [],
        "synced_up_to": None,
    }
    assert len(models.requests) == 1


def test_help_questions_are_answered_briefly(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [
        "```json\n" + plan("help", reply="Ask about [CUSTOMER_1]'s balance.") + "\n```"
    ]
    body = ask(owner, "What can you do for Ridgeway Haulage?")
    assert body["route"] == "help"
    assert body["answer"] == "Ask about Ridgeway Haulage's balance."
    models.replies = [plan("help")]
    assert ask(owner, "Help")["answer"] == assistant.OFF_TOPIC


# ---------------------------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------------------------


def test_a_refused_query_gets_one_more_try(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [
        plan(sql="SELECT set_config('app.tenant_id', 'x', true)"),
        plan(sql="SELECT count(*) AS customers FROM customers"),
        "You have 2 customers.",
    ]
    body = ask(owner, "How many customers?")
    assert body["answer"] == "You have 2 customers."
    retry = models.body(1)["messages"]
    assert "set_config() is not allowed" in retry[-1]["content"]
    assert retry[-2]["role"] == "assistant"


def test_database_errors_get_one_more_try(owner: SignedIn, models: FakeModels) -> None:
    models.replies = [plan(sql="SELECT email FROM customers"), "not json"]
    body = ask(owner, "Customer emails")
    assert body == {
        "route": "data",
        "answer": assistant.GAVE_UP,
        "sql": "SELECT email FROM customers",
        "table": None,
        "sources": [],  # it didn't run: nothing to name
        "synced_up_to": None,
    }
    assert "the database said" in models.body(1)["messages"][-1]["content"]
    assert len(models.requests) == 2


@pytest.mark.parametrize(
    "reply",
    [plan("weather"), "[]", plan(sql="  "), json.dumps({"route": "data", "sql": 5})],
)
def test_unusable_plans_are_retried(owner: SignedIn, models: FakeModels, reply: str) -> None:
    models.replies = [reply, plan("off_topic")]
    assert ask(owner, "Hmm")["route"] == "off_topic"


def test_slow_queries_stop(
    owner: SignedIn, models: FakeModels, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assistant, "TIMEOUT", "100ms")
    heavy = "SELECT count(*) FROM generate_series(1, 50000000) a"
    models.replies = [plan(sql=heavy)]
    body = ask(owner, "Something huge")
    assert body["answer"] == assistant.TOO_SLOW and body["sql"] == heavy


def test_sales_staff_only_see_their_views(
    app: FastAPI, owner: SignedIn, company: Company, models: FakeModels
) -> None:
    client, headers = staff(app, owner, company, "sales")
    models.replies = [plan(sql="SELECT sum(total_home) FROM purchase_docs")] * 2
    r = client.post(ASK, json={"question": "Expenses this month?"}, headers=headers)
    assert r.json()["answer"] == assistant.GAVE_UP
    system = sent(models, 0)
    assert "sales_docs" in system and "purchase_docs" not in system and "part_costs" not in system
    assert "purchase_docs is not available to this person" in sent(models, 1)


def test_viewers_cant_ask(app: FastAPI, owner: SignedIn, company: Company) -> None:
    client, headers = staff(app, owner, company, "viewer")
    assert client.post(ASK, json={"question": "Hi"}, headers=headers).status_code == 403


def test_needs_ai_turned_on(company: Company, models: FakeModels) -> None:
    signed_in = owner_with_2fa(company)
    r = signed_in.client.post(ASK, json={"question": "Hi"}, headers=signed_in.headers)
    assert r.status_code == 409 and "off" in r.json()["detail"]
    assert models.requests == []


def test_blank_questions(owner: SignedIn) -> None:
    r = owner.client.post(ASK, json={"question": "   "}, headers=owner.headers)
    assert r.status_code == 422


# ---------------------------------------------------------------------------------------------
# The database layers, without the checker in front
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        ("SELECT email FROM customers", "does not exist"),
        ("SELECT email FROM public.customers", "permission denied"),
        ("SELECT * FROM public.users", "permission denied"),
        ("SELECT * FROM public.ai_settings", "permission denied"),
        ("DELETE FROM public.customers", "read-only transaction"),
        ("CREATE TABLE ai.x (a int)", "read-only transaction"),
    ],
)
def test_reader_role_can_only_read_the_views(
    engine: Engine, company: Company, sql: str, error: str
) -> None:
    with pytest.raises(psycopg.Error, match=error):
        run(company.engine, company.tenant_id, sql)


def test_reader_sees_only_its_company(
    engine: Engine, tenant_a: SeededTenant, tenant_b: SeededTenant
) -> None:
    names = [r[0] for r in run(tenant_a.engine, tenant_a.id, "SELECT name FROM customers").rows]
    assert "Acme Trucks customer" in names and "Bolt Parts customer" not in names


def test_too_slow_is_its_own_error(
    engine: Engine, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assistant, "TIMEOUT", "50ms")
    with pytest.raises(TooSlow):
        run(company.engine, company.tenant_id, "SELECT count(*) FROM generate_series(1, 50000000)")


# ---------------------------------------------------------------------------------------------
# Small pieces
# ---------------------------------------------------------------------------------------------


def test_cells_and_text() -> None:
    from datetime import UTC, date, datetime
    from decimal import Decimal

    assert [cell(None), cell(Decimal("1.50")), cell(date(2026, 1, 2)), cell(3)] == [
        None,
        "1.50",
        "2026-01-02",
        "3",
    ]
    assert cell(datetime(2026, 1, 2, tzinfo=UTC)) == "2026-01-02T00:00:00+00:00"
    small = Table(["a", "b"], [["1", None]], truncated=False)
    assert as_text(small) == "The query returned 1 rows:\na | b\n1 | "
    assert parse_plan(plan("off_topic")).route == "off_topic"
