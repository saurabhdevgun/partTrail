"""Uploading documents: checks, sealed storage, reading in the background, who sees what."""

from __future__ import annotations

import io
from typing import Any
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.documents import clean_filename
from app.cli import main as cli_main
from app.db.session import tenant_transaction
from app.documents import extract as ex
from app.documents import store

from .conftest import DB_URL
from .helpers import Company, SignedIn, invite_and_join, login_ok, owner_with_2fa

pytestmark = pytest.mark.db
pytest.importorskip("PIL")

URL = "/api/documents"


def receipt_jpeg() -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (900, 600), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=36)
    lines = ["AXLE WORLD INC", "Receipt # 48213", "2026-11-21", "TOTAL $140.71", "VISA APPROVED"]
    for i, line in enumerate(lines):
        draw.text((40, 40 + i * 80), line, fill="black", font=font)
    out = io.BytesIO()
    image.save(out, format="JPEG")
    return out.getvalue()


STOCK_CSV = b"SKU,Description,Qty on hand,Unit cost\nBC-3030,Brake chamber,4,52\n"


def upload(
    client: TestClient, headers: dict[str, str], data: bytes, name: str = "receipt.jpg"
) -> Any:
    return client.post(URL, content=data, headers={**headers, "X-File-Name": quote(name)})


@pytest.fixture
def owner(company: Company) -> SignedIn:
    signed_in = owner_with_2fa(company)
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        conn.execute(
            text("INSERT INTO vendors (tenant_id, display_name) VALUES (:t, 'Axle World Inc')"),
            {"t": company.tenant_id},
        )
    return signed_in


def staff(app: FastAPI, owner: SignedIn, company: Company, role: str) -> tuple[TestClient, Any]:
    email = f"{role}@{company.slug}.example.com"
    client = invite_and_join(app, owner, company.slug, email, role)
    return client, login_ok(client, email)


# ---------------------------------------------------------------------------------------------
# Upload and read
# ---------------------------------------------------------------------------------------------


def test_a_receipt_photo_is_uploaded_read_and_guessed(owner: SignedIn, company: Company) -> None:
    r = upload(owner.client, owner.headers, receipt_jpeg(), "Esso/../IMG 2041.jpg")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["duplicate"] is False and body["status"] == "received"
    # The test client runs background work before returning, so it has been read by now.
    doc = owner.client.get(f"{URL}/{body['id']}").json()
    assert doc["status"] == "read" and doc["method"] == "ocr" and doc["pages"] == 1
    assert doc["filename"] == "IMG 2041.jpg"
    assert "TOTAL" in doc["text"] and doc["table"] is None
    assert doc["guess"] == "expense"
    assert "it names your supplier Axle World Inc" in doc["reasons"]
    assert doc["hints"]["totals"] == [{"label": "TOTAL", "amount": "$140.71"}]
    assert doc["uploaded_by_name"] == "Olive Owner" and doc["post_status"] is None


def test_stored_sealed_never_in_plain_text(owner: SignedIn, company: Company) -> None:
    data = receipt_jpeg()
    upload(owner.client, owner.headers, data, "secret-name.jpg")
    with company.admin.connect() as conn:
        row = conn.execute(
            text("SELECT filename_enc, content_enc, extracted_enc, guess FROM documents")
        ).one()
    assert b"secret-name" not in bytes(row.filename_enc)
    assert bytes(row.content_enc)[:16] != data[:16] and len(bytes(row.content_enc)) > len(data)
    assert b"TOTAL" not in bytes(row.extracted_enc)
    assert row.guess == "expense"


def test_a_stock_list_csv(owner: SignedIn) -> None:
    doc_id = upload(owner.client, owner.headers, STOCK_CSV, "stock count.csv").json()["id"]
    doc = owner.client.get(f"{URL}/{doc_id}").json()
    assert (doc["method"], doc["guess"], doc["table_rows"]) == ("csv", "inventory", 2)
    assert doc["table"][1] == ["BC-3030", "Brake chamber", "4", "52"]


def test_the_same_file_twice_is_one_document(owner: SignedIn) -> None:
    first = upload(owner.client, owner.headers, STOCK_CSV).json()
    second = upload(owner.client, owner.headers, STOCK_CSV, "again.csv").json()
    assert second == {"id": first["id"], "status": "read", "duplicate": True}
    assert len(owner.client.get(URL).json()) == 1


@pytest.mark.parametrize(
    ("data", "status", "message"),
    [
        (b"MZ\x90\x00\x03\x00\x00\x00program", 415, "Upload a photo"),
        (b"", 415, "empty"),
    ],
)
def test_files_that_cannot_be_used(owner: SignedIn, data: bytes, status: int, message: str) -> None:
    r = upload(owner.client, owner.headers, data, "x.exe")
    assert r.status_code == status and message in r.json()["detail"]


def test_too_large(owner: SignedIn, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api import documents

    monkeypatch.setattr(documents, "MAX_BYTES", 10)
    declared = upload(owner.client, owner.headers, b"x" * 11)
    assert declared.status_code == 413
    streamed = owner.client.post(
        URL, content=iter([b"12345678", b"90123"]), headers=owner.headers
    )  # no length given: counted as it arrives
    assert streamed.status_code == 413


def test_a_file_that_cannot_be_read_is_explained_and_can_be_retried(
    owner: SignedIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_a: object) -> None:
        raise ex.Unsupported("The PDF has a password. Send one without it.")

    monkeypatch.setattr(ex, "extract", unreadable)
    doc_id = upload(owner.client, owner.headers, STOCK_CSV).json()["id"]
    doc = owner.client.get(f"{URL}/{doc_id}").json()
    assert doc["status"] == "failed" and "password" in doc["error"]

    monkeypatch.undo()
    r = owner.client.post(f"{URL}/{doc_id}/read", headers=owner.headers)
    assert r.status_code == 200 and r.json()["status"] == "failed"
    assert owner.client.get(f"{URL}/{doc_id}").json()["status"] == "read"
    again = owner.client.post(f"{URL}/{doc_id}/read", headers=owner.headers)
    assert again.status_code == 409


@pytest.mark.parametrize(
    ("problem", "message"),
    [
        (ex.OcrUnavailable("no tesseract"), "isn't set up"),
        (RuntimeError("bug"), "Something went wrong"),
    ],
)
def test_server_problems_are_reported_kindly(
    owner: SignedIn, monkeypatch: pytest.MonkeyPatch, problem: Exception, message: str
) -> None:
    def broken(*_a: object) -> None:
        raise problem

    monkeypatch.setattr(ex, "extract", broken)
    doc_id = upload(owner.client, owner.headers, STOCK_CSV).json()["id"]
    assert message in owner.client.get(f"{URL}/{doc_id}").json()["error"]


def test_no_such_original(app: FastAPI, company: Company) -> None:
    from uuid import uuid4

    with tenant_transaction(company.engine, company.tenant_id) as conn:
        assert store.original(conn, app.state.cipher, company.tenant_id, uuid4()) is None


def test_reading_twice_at_once_is_prevented(
    app: FastAPI, owner: SignedIn, company: Company
) -> None:
    doc_id = upload(owner.client, owner.headers, STOCK_CSV).json()["id"]
    # Already read: a second reader finds nothing to do.
    assert store.read(company.engine, app.state.cipher, company.tenant_id, doc_id, "eng") == ""


# ---------------------------------------------------------------------------------------------
# Who sees what
# ---------------------------------------------------------------------------------------------


def test_sales_see_their_own_uploads_only(app: FastAPI, owner: SignedIn, company: Company) -> None:
    mine = upload(owner.client, owner.headers, STOCK_CSV, "owner.csv").json()["id"]
    sales, headers = staff(app, owner, company, "sales")
    theirs = upload(sales, headers, b"a,b\n1,2\n", "sales.csv").json()["id"]
    assert [d["filename"] for d in sales.get(URL).json()] == ["sales.csv"]
    assert sales.get(f"{URL}/{mine}").status_code == 404
    assert sales.get(f"{URL}/{mine}/file").status_code == 404
    assert sales.delete(f"{URL}/{mine}", headers=headers).status_code == 404
    assert {d["id"] for d in owner.client.get(URL).json()} == {mine, theirs}


def test_viewers_cannot_upload(app: FastAPI, owner: SignedIn, company: Company) -> None:
    viewer, headers = staff(app, owner, company, "viewer")
    assert upload(viewer, headers, STOCK_CSV).status_code == 403
    assert viewer.get(URL).status_code == 403


def test_unknown_document(owner: SignedIn) -> None:
    assert owner.client.get(f"{URL}/{'0' * 8}-0000-0000-0000-{'0' * 12}").status_code == 404


def test_uploads_need_the_security_token(owner: SignedIn) -> None:
    assert owner.client.post(URL, content=STOCK_CSV).status_code == 403


# ---------------------------------------------------------------------------------------------
# Download and delete
# ---------------------------------------------------------------------------------------------


def test_the_original_downloads_as_an_attachment(owner: SignedIn) -> None:
    data = receipt_jpeg()
    doc_id = upload(owner.client, owner.headers, data, "reçu été.jpg").json()["id"]
    r = owner.client.get(f"{URL}/{doc_id}/file")
    assert r.status_code == 200 and r.content == data
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''re%C3%A7u%20%C3%A9t%C3%A9.jpg"
    )
    assert r.headers["cache-control"] == "private, no-store"


def test_delete_is_audited(owner: SignedIn, company: Company) -> None:
    doc_id = upload(owner.client, owner.headers, STOCK_CSV).json()["id"]
    assert owner.client.delete(f"{URL}/{doc_id}", headers=owner.headers).status_code == 204
    assert owner.client.get(f"{URL}/{doc_id}").status_code == 404
    with tenant_transaction(company.engine, company.tenant_id) as conn:
        actions = (
            conn.execute(
                text("SELECT action FROM audit_log WHERE entity = 'document' ORDER BY seq")
            )
            .scalars()
            .all()
        )
    assert actions == ["document_uploaded", "document_deleted"]


def test_documents_survive_a_key_rotation(
    owner: SignedIn, company: Company, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc_id = upload(owner.client, owner.headers, STOCK_CSV, "count.csv").json()["id"]
    monkeypatch.setenv("PARTTRAIL_DATABASE_URL", DB_URL)
    assert cli_main(["rotate-key", "--slug", company.slug]) == 0
    with company.admin.connect() as conn:
        version = bytes(conn.execute(text("SELECT content_enc FROM documents")).scalar_one())[1:5]
    assert int.from_bytes(version, "big") == 2
    doc = owner.client.get(f"{URL}/{doc_id}").json()
    assert doc["filename"] == "count.csv" and doc["table_rows"] == 2
    assert owner.client.get(f"{URL}/{doc_id}/file").content == STOCK_CSV


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        (None, "upload"),
        ("", "upload"),
        ("C:%5Cfakepath%5Creceipt.jpg", "receipt.jpg"),
        ("../../etc/passwd", "passwd"),
        ("a%00b%0Ac.pdf", "abc.pdf"),
        ("  spaced   out  .pdf ", "spaced out .pdf"),
        ("x" * 300, "x" * 200),
        ("...", "upload"),
    ],
)
def test_file_names_are_cleaned(raw: str | None, clean: str) -> None:
    assert clean_filename(raw) == clean
