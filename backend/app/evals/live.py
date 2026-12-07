"""A live run: a throwaway company with the sample data, the real model, a scored report.

The model's key comes from the usual platform key setting (PARTTRAIL_AI_ANTHROPIC_API_KEY and
friends), read from the environment like every other secret, never from the command line. The
company is made for the run and removed afterwards, whatever happens.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, cast

import httpx
from sqlalchemy import Engine, text

from app import provisioning
from app.ai import gateway as ai
from app.ai.assistant import Assistant
from app.ai.catalogue import Provider
from app.ai.gateway import Gateway
from app.ai.question_filter import QuestionFilter
from app.auth.permissions import Role
from app.companies import CompanyDatabases
from app.core.config import Settings
from app.db.session import make_engine, tenant_transaction
from app.documents import classify, reading
from app.documents.extract import extract
from app.documents.sniff import FileType
from app.evals import runner
from app.evals.assistant_cases import CASES, Case
from app.evals.documents import AnyDraft, Sample, samples
from app.evals.world import World, northline, seed
from app.reports import money
from app.security import build_cipher, build_log_redactor

# A run asks about 50 questions and reads 8 documents: well under a dollar on any listed model.
RUN_LIMIT_USD = Decimal("5.00")


@dataclass(frozen=True)
class Choice:
    provider: Provider
    model: str


def _lookup(engine: Engine, tenant_id: uuid.UUID) -> tuple[dict[Any, str], dict[Any, str]]:
    with tenant_transaction(engine, tenant_id) as conn:
        names = {
            r.id: r.display_name
            for r in conn.execute(
                text(
                    "SELECT id, display_name FROM vendors "
                    "UNION ALL SELECT id, display_name FROM customers"
                )
            )
        }
        parts = {
            r.id: r.part_number for r in conn.execute(text("SELECT id, part_number FROM items"))
        }
    return names, parts


def run(
    settings: Settings,
    choice: Choice,
    http: httpx.Client,
    *,
    question_filter: QuestionFilter | None = None,
    cases: tuple[Case, ...] = CASES,
    documents: list[Sample] | None = None,
    tracer: Any = None,
) -> runner.Report:
    cipher = build_cipher(settings)
    gateway = Gateway(cipher, settings, http, build_log_redactor(settings), tracer)
    databases = CompanyDatabases(settings)
    platform = make_engine(settings)
    slug = f"eval-{uuid.uuid4().hex[:10]}"
    made = provisioning.create_company(
        settings, slug, "Northline Truck Parts", "CA", f"owner@{slug}.example"
    )
    company = made.company
    users = {Role.OWNER: uuid.uuid4(), Role.MANAGER: uuid.uuid4(), Role.SALES: uuid.uuid4()}
    report = runner.Report(model=f"{choice.provider}/{choice.model}")
    try:
        engine = databases.engine(company)
        with tenant_transaction(engine, company.id) as conn:
            world: World = northline(money.today(conn))
            seed(conn, company.id, world)
            ai.save(
                conn,
                cipher,
                company.id,
                users[Role.OWNER],
                enabled=True,
                provider=choice.provider,
                model=choice.model,
                key_source="platform",
                own_key=None,
                monthly_limit_usd=RUN_LIMIT_USD,
                consent=True,
            )
        assistant = Assistant(engine, gateway, question_filter)
        report.outcomes = runner.run_assistant(assistant, company.id, users, world, cases)

        vendors = list(world.vendors)
        customers = [c.name for c in world.customers]

        def read(sample: Sample) -> AnyDraft:
            found = extract(sample.data, cast(FileType, sample.file_type), settings.ocr_languages)
            guessed = classify.classify(sample.filename, found, vendors, customers)
            result = {**found.to_dict(), **guessed.to_dict()}
            return reading.read_with_ai(
                engine, gateway, company.id, users[Role.OWNER], sample.truth.kind, result
            )

        names, parts = _lookup(engine, company.id)
        chosen = samples() if documents is None else documents
        report.documents = runner.run_documents(read, chosen, names, parts)
        report.cost_usd = runner.spent(engine, company.id)
    finally:
        databases.forget(company)
        with platform.begin() as conn:
            conn.execute(text("DELETE FROM companies WHERE id = :i"), {"i": company.id})
        platform.dispose()
        provisioning.drop_database(settings, company.db_name)
    return report
