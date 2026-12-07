import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Review } from "../src/screens/Review";
import { type Call, callsTo, goTo, json, OWNER, SALES, server, signedIn } from "./helpers";

beforeEach(() => {
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: vi.fn(() => "blob:preview"), revokeObjectURL: vi.fn() }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  goTo("/");
});

const DOC = {
  id: "d-1",
  filename: "petro-canada-dec04.jpg",
  file_type: "jpeg",
  size_bytes: 1_250_000,
  status: "read",
  guess: "expense",
  uploaded_by_name: "Olive Grant",
  created_at: "2026-12-04T12:42:00Z",
  error: null,
  post_status: null,
  method: "ocr",
  pages: 1,
  read_at: "2026-12-04T12:42:05Z",
  text: "PETRO-CANADA\nTOTAL 269.62",
  table: null,
  table_rows: null,
  notes: ["The photo was a little blurry."],
  confidence: "high",
  reasons: ["it names your supplier Petro-Canada"],
  hints: {},
};

const REFERENCE = {
  expense_accounts: [{ id: "a-fuel", name: "Fuel", type: "Expense" }],
  payment_accounts: [{ id: "a-visa", name: "Visa", type: "Credit Card" }],
  income_accounts: [{ id: "a-sales", name: "Sales", type: "Income" }],
  cogs_accounts: [{ id: "a-cogs", name: "Cost of parts", type: "Cost of Goods Sold" }],
  asset_accounts: [{ id: "a-stock", name: "Inventory", type: "Other Current Asset" }],
  tax_codes: [{ id: "t-hst", name: "HST ON" }],
  vendors: [{ id: "v-petro", name: "Petro-Canada" }],
};

const EXPENSE = {
  kind: "expense",
  date: "2026-12-04",
  doc_number: "",
  memo: "",
  tax_inclusive: true,
  total: "269.62",
  vendor: { id: "v-petro", name: "Petro-Canada", create: false },
  payment_type: "CreditCard",
  payment_account_id: "a-visa",
  lines: [{ description: "Diesel", account_id: "a-fuel", amount: "269.62", tax_code_id: "t-hst" }],
};

const EMPTY = {
  draft: null,
  problems: [],
  warnings: [],
  post_status: null,
  qbo_type: null,
  qbo_ids: null,
  posted_at: null,
  post_error: null,
};

const DRAFTED = { ...EMPTY, draft: EXPENSE, warnings: ["The category was guessed."] };

function routes(extra: Record<string, unknown> = {}) {
  return server({
    "/api/documents/d-1": DOC,
    "/api/documents/d-1/file": () => new Response(new Blob(["img"], { type: "image/jpeg" })),
    "/api/documents/reference": REFERENCE,
    "GET /api/documents/d-1/draft": DRAFTED,
    "PUT /api/documents/d-1/draft": (_u: URL, call: Call) => ({ ...EMPTY, draft: call.body }),
    ...extra,
  });
}

const draftCard = () => screen.findByRole("region", { name: "Draft" });

describe("the review page", () => {
  it("shows the file beside the draft, with what to check", async () => {
    routes();
    render(signedIn(<Review id="d-1" />));
    expect(await screen.findByRole("heading", { name: "Check this draft" })).toBeTruthy();
    const file = screen.getByRole("region", { name: "Uploaded file" });
    expect((await within(file).findByRole("img")).getAttribute("src")).toBe("blob:preview");
    expect(within(file).getByText("it names your supplier Petro-Canada")).toBeTruthy();
    expect(within(file).getByText("The photo was a little blurry.")).toBeTruthy();
    expect(within(file).getByText("Text we read")).toBeTruthy();
    expect(within(file).getByRole("link", { name: "Download the original" }).getAttribute("href")).toBe("/api/documents/d-1/file");

    const card = await draftCard();
    expect(await within(card).findByText("The category was guessed.")).toBeTruthy();
    expect((within(card).getByLabelText("Paid to") as HTMLSelectElement).value).toBe("v-petro");
    expect((within(card).getByLabelText("Line 1 amount") as HTMLInputElement).value).toBe("269.62");
    expect(within(card).getByText("The lines add up to $269.62.")).toBeTruthy();
    expect(within(card).getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(true);
  });

  it("the AI fills in a first draft of the chosen kind", async () => {
    const calls = routes({
      "GET /api/documents/d-1/draft": EMPTY,
      "POST /api/documents/d-1/draft": { ...DRAFTED, draft: { ...EXPENSE, kind: "expense" } },
    });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    expect(await within(card).findByText(/We read this as expense \(high confidence\)/)).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Fill it in with AI" }));
    expect(await within(card).findByLabelText("Paid to")).toBeTruthy();
    expect((callsTo(calls, "/api/documents/d-1/draft").find((c) => c.method === "POST") as Call).body).toEqual({ kind: "expense" });
  });

  it("or someone fills it in by hand, as another kind", async () => {
    const calls = routes({ "GET /api/documents/d-1/draft": EMPTY });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    fireEvent.click(await within(card).findByRole("button", { name: "Bill" }));
    fireEvent.click(within(card).getByRole("button", { name: "I'll fill it in myself" }));
    expect(await within(card).findByLabelText("Due")).toBeTruthy();
    const put = callsTo(calls, "/api/documents/d-1/draft").find((c) => c.method === "PUT") as Call;
    expect(put.body).toMatchObject({ kind: "bill", item_lines: [], lines: [{ amount: "" }] });
  });

  it("an AI failure is explained", async () => {
    routes({
      "GET /api/documents/d-1/draft": EMPTY,
      "POST /api/documents/d-1/draft": json({ detail: "The AI assistant is off." }, 409),
    });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    fireEvent.click(await within(card).findByRole("button", { name: "Fill it in with AI" }));
    expect((await within(card).findByRole("alert")).textContent).toBe("The AI assistant is off.");
  });

  it("changes are saved, then confirmed into QuickBooks", async () => {
    const calls = routes({
      "POST /api/documents/d-1/post": (_u: URL, call: Call) => {
        expect(call.body).toEqual({ confirm: true });
        return { ...DRAFTED, draft: { ...EXPENSE, doc_number: "4417" }, post_status: "posted", qbo_type: "Purchase", qbo_ids: ["301"] };
      },
    });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    const number = await within(card).findByLabelText("Reference number");
    fireEvent.input(number, { target: { value: "4417" } });
    expect(within(card).getByText("You have changes that aren't saved.")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));
    expect(await within(card).findByText("Saved.")).toBeTruthy();

    fireEvent.input(within(card).getByLabelText("Note"), { target: { value: "Run to Milton" } });
    fireEvent.click(within(card).getByRole("button", { name: "Confirm and add to QuickBooks" }));
    expect(await within(card).findByText("Added to QuickBooks as an expense (number 301).")).toBeTruthy();
    const puts = callsTo(calls, "/api/documents/d-1/draft").filter((c) => c.method === "PUT");
    expect(puts.map((c) => (c.body as { memo: string }).memo)).toEqual(["", "Run to Milton"]);
    expect((within(card).getByLabelText("Reference number") as HTMLInputElement).disabled).toBe(true);
    expect(within(card).queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
  });

  it("a saved draft that isn't ready stays out of QuickBooks", async () => {
    const calls = routes({
      "PUT /api/documents/d-1/draft": { ...DRAFTED, problems: ["Choose a category for line 1."] },
    });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    fireEvent.change(await within(card).findByLabelText("Line 1 category"), { target: { value: "" } });
    fireEvent.click(within(card).getByRole("button", { name: "Confirm and add to QuickBooks" }));
    expect(await within(card).findByText("Choose a category for line 1.")).toBeTruthy();
    expect(callsTo(calls, "/api/documents/d-1/post")).toHaveLength(0);
    expect(within(card).getByRole("button", { name: "Confirm and add to QuickBooks" }).hasAttribute("disabled")).toBe(true);
  });

  it("problems found at posting are listed", async () => {
    routes({
      "POST /api/documents/d-1/post": json({ detail: "This draft isn't ready.", problems: ["The vendor is inactive."] }, 422),
    });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    fireEvent.click(await within(card).findByRole("button", { name: "Confirm and add to QuickBooks" }));
    expect(await within(card).findByText("The vendor is inactive.")).toBeTruthy();
    expect(within(card).getByText("This draft isn't ready.")).toBeTruthy();
  });

  it("a refusal from QuickBooks is shown", async () => {
    routes({ "GET /api/documents/d-1/draft": { ...DRAFTED, post_status: "failed", post_error: "Account is inactive" } });
    render(signedIn(<Review id="d-1" />));
    expect(await screen.findByText("QuickBooks said: Account is inactive")).toBeTruthy();
  });

  it("sales can check a draft but an owner or manager confirms it", async () => {
    routes();
    render(signedIn(<Review id="d-1" />, SALES));
    const card = await draftCard();
    expect(await within(card).findByText("An owner or manager confirms drafts before they go to QuickBooks.")).toBeTruthy();
    expect(within(card).queryByRole("button", { name: /Confirm/ })).toBeNull();
  });

  it("switching kind starts a new draft with what still fits", async () => {
    routes();
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    await within(card).findByLabelText("Paid to");
    fireEvent.click(within(card).getByRole("button", { name: "Invoice" }));
    expect(within(card).getByLabelText("Invoice number")).toBeTruthy();
    expect((within(card).getByLabelText("Date") as HTMLInputElement).value).toBe("2026-12-04");
    expect(within(card).getByText("You have changes that aren't saved.")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Invoice" }));
    expect(within(card).getByLabelText("Invoice number")).toBeTruthy();
  });

  it("waits while the file is read, then shows the draft", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let n = 0;
    routes({ "/api/documents/d-1": () => (n++ === 0 ? { ...DOC, status: "reading" } : DOC) });
    render(signedIn(<Review id="d-1" />));
    expect(await screen.findByText("Reading the file… this takes a few seconds.")).toBeTruthy();
    await vi.advanceTimersByTimeAsync(2100);
    expect(await within(await draftCard()).findByLabelText("Paid to")).toBeTruthy();
  });

  it("a file that couldn't be read can be tried again", async () => {
    const calls = routes({
      "/api/documents/d-1": { ...DOC, status: "failed", error: "The photo is too dark to read." },
      "POST /api/documents/d-1/read": { id: "d-1", status: "reading", duplicate: false },
    });
    render(signedIn(<Review id="d-1" />));
    expect(await screen.findByText(/The photo is too dark to read\./)).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Draft" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Try reading it again" }));
    await waitFor(() => expect(callsTo(calls, "/api/documents/d-1/read")).toHaveLength(1));
  });

  it("an upload can be discarded, after a second thought", async () => {
    const calls = routes({ "DELETE /api/documents/d-1": new Response(null, { status: 204 }) });
    render(signedIn(<Review id="d-1" />));
    fireEvent.click(await screen.findByRole("button", { name: "Discard" }));
    fireEvent.click(screen.getByRole("button", { name: "Keep it" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByText("Discard this upload and its draft?")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Yes, discard" }));
    await waitFor(() => expect(window.location.pathname).toBe("/documents"));
    expect(callsTo(calls, "/api/documents/d-1").some((c) => c.method === "DELETE")).toBe(true);
  });

  it("failures to discard or read again are explained", async () => {
    routes({
      "/api/documents/d-1": { ...DOC, status: "failed", error: null },
      "POST /api/documents/d-1/read": json({ detail: "Already being read." }, 409),
      "DELETE /api/documents/d-1": json({ detail: "Already in QuickBooks." }, 409),
    });
    render(signedIn(<Review id="d-1" />));
    expect(await screen.findByText(/We couldn't read this file\./)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Try reading it again" }));
    expect(await screen.findByText("Already being read.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    fireEvent.click(screen.getByRole("button", { name: "Yes, discard" }));
    expect(await screen.findByText("Already in QuickBooks.")).toBeTruthy();
  });

  it("a missing upload, or reference lists that won't load", async () => {
    server({ "/api/documents/nope": json({ detail: "No such document." }, 404) });
    render(signedIn(<Review id="nope" />));
    expect((await screen.findByRole("alert")).textContent).toBe("No such document.");
    cleanup();
    routes({ "/api/documents/reference": json({ detail: "Your role can't see this." }, 403) });
    render(signedIn(<Review id="d-1" />));
    expect(await within(await draftCard()).findByText("Your role can't see this.")).toBeTruthy();
    cleanup();
    routes({ "GET /api/documents/d-1/draft": json({ detail: "Draft is unreadable." }, 500) });
    render(signedIn(<Review id="d-1" />));
    expect(await within(await draftCard()).findByText("Draft is unreadable.")).toBeTruthy();
  });

  it("spreadsheets show their first rows, and PDFs their pages", async () => {
    const table = [["Part", "Qty"], ...Array.from({ length: 20 }, (_, i) => [`P-${i}`, "1"])];
    routes({ "/api/documents/d-1": { ...DOC, file_type: "csv", table, table_rows: 20, text: null, reasons: [] } });
    render(signedIn(<Review id="d-1" />));
    const file = await screen.findByRole("region", { name: "Uploaded file" });
    expect(within(file).getByRole("columnheader", { name: "Qty" })).toBeTruthy();
    expect(within(file).getByText("First 12 of 20 rows.")).toBeTruthy();
    cleanup();
    routes({ "/api/documents/d-1": { ...DOC, file_type: "pdf", pages: 2 } });
    render(signedIn(<Review id="d-1" />));
    expect(await screen.findByText("PDF · 2 pages")).toBeTruthy();
    cleanup();
    routes({ "/api/documents/d-1": { ...DOC, file_type: "tiff", pages: null, table: [] } });
    render(signedIn(<Review id="d-1" />));
    expect(await screen.findByText("TIFF")).toBeTruthy();
  });

  it("a picture that won't load falls back to the file type", async () => {
    routes({ "/api/documents/d-1/file": json({ detail: "gone" }, 404) });
    render(signedIn(<Review id="d-1" />));
    expect(await screen.findByText("JPEG · 1 page")).toBeTruthy();
  });
});

describe("the draft form", () => {
  it("a new vendor, cash payment, more lines and tax", async () => {
    const calls = routes();
    render(signedIn(<Review id="d-1" />, OWNER));
    const card = await draftCard();
    const vendor = await within(card).findByLabelText("Paid to");
    fireEvent.change(vendor, { target: { value: "__new__" } });
    fireEvent.input(within(card).getByLabelText("New vendor's name"), { target: { value: "Husky Milton" } });
    fireEvent.change(within(card).getByLabelText("Paid by"), { target: { value: "Cash" } });
    fireEvent.change(within(card).getByLabelText("Paid from"), { target: { value: "" } });
    fireEvent.click(within(card).getByRole("button", { name: /Add a line/ }));
    fireEvent.input(within(card).getByLabelText("Line 2 description"), { target: { value: "Washer fluid" } });
    fireEvent.input(within(card).getByLabelText("Line 2 amount"), { target: { value: "8.99" } });
    fireEvent.change(within(card).getByLabelText("Line 2 tax"), { target: { value: "t-hst" } });
    expect(within(card).getByText("The lines add up to $278.61.")).toBeTruthy();
    fireEvent.click(within(card).getByRole("checkbox", { name: "Amounts include tax" }));
    fireEvent.input(within(card).getByLabelText("Total on the document"), { target: { value: "" } });
    fireEvent.input(within(card).getByLabelText("Date"), { target: { value: "" } });
    fireEvent.click(within(card).getByRole("button", { name: "Remove line 1" }));
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));
    await within(card).findByText("Saved.");
    const put = callsTo(calls, "/api/documents/d-1/draft").find((c) => c.method === "PUT") as Call;
    expect(put.body).toMatchObject({
      vendor: { id: null, name: "Husky Milton", create: true },
      payment_type: "Cash",
      payment_account_id: null,
      tax_inclusive: false,
      total: null,
      date: null,
      lines: [{ description: "Washer fluid", amount: "8.99", tax_code_id: "t-hst" }],
    });
    fireEvent.change(within(card).getByLabelText("Paid to"), { target: { value: "v-petro" } });
    fireEvent.change(within(card).getByLabelText("Paid to"), { target: { value: "" } });
    expect(within(card).queryByLabelText("New vendor's name")).toBeNull();
  });

  it("an invoice: find the customer and the parts", async () => {
    const calls = routes({
      "GET /api/documents/d-1/draft": {
        ...EMPTY,
        draft: {
          kind: "invoice",
          date: "2026-12-04",
          doc_number: "1042",
          memo: "",
          tax_inclusive: false,
          total: null,
          customer: { id: null, name: "Ridgeway", create: false },
          due_date: null,
          item_lines: [{ item_id: null, part_number: "BC-3030", description: "", qty: "2", unit_price: "89.50", tax_code_id: null }],
        },
      },
      "/api/customers": { customers: [{ id: "c-58", display_name: "Ridgeway Haulage" }], total: 1 },
      "/api/parts": { parts: [{ id: "p-11", part_number: "BC-3030", name: "Brake chamber" }], total: 1 },
    });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    const customers = await within(card).findByLabelText("Matching customer");
    fireEvent.change(customers, { target: { value: "c-58" } });
    expect(within(card).getByText("Ridgeway Haulage")).toBeTruthy();
    const parts = await within(card).findByLabelText("Matching part for line 1");
    fireEvent.change(parts, { target: { value: "p-11" } });
    expect(within(card).getByText("BC-3030")).toBeTruthy();
    fireEvent.input(within(card).getByLabelText("Line 1 quantity"), { target: { value: "3" } });
    fireEvent.input(within(card).getByLabelText("Line 1 unit price"), { target: { value: "90" } });
    fireEvent.input(within(card).getByLabelText("Line 1 description"), { target: { value: "Brake chamber" } });
    fireEvent.change(within(card).getByLabelText("Line 1 tax"), { target: { value: "t-hst" } });
    fireEvent.input(within(card).getByLabelText("Due"), { target: { value: "2027-01-03" } });
    expect(within(card).getByText("The lines add up to $270.00.")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));
    await within(card).findByText("Saved.");
    const put = callsTo(calls, "/api/documents/d-1/draft").find((c) => c.method === "PUT") as Call;
    expect(put.body).toMatchObject({
      customer: { id: "c-58", name: "Ridgeway Haulage" },
      due_date: "2027-01-03",
      item_lines: [{ item_id: "p-11", part_number: "BC-3030", qty: "3", unit_price: "90", tax_code_id: "t-hst" }],
    });
    expect(callsTo(calls, "/api/customers")[0]?.url.searchParams.get("q")).toBe("Ridgeway");

    fireEvent.click(within(card).getByRole("button", { name: "Change customer" }));
    fireEvent.click(within(card).getByRole("button", { name: "Change part for line 1" }));
    fireEvent.change(await within(card).findByLabelText("Matching customer"), { target: { value: "" } });
    fireEvent.input(within(card).getByLabelText("Search customer"), { target: { value: "x" } });
    fireEvent.click(within(card).getByRole("button", { name: /Add a part line/ }));
    fireEvent.click(within(card).getByRole("button", { name: "Remove line 2" }));
    expect(within(card).queryByLabelText("Line 2 quantity")).toBeNull();
  });

  it("a bill can mix account lines and part lines", async () => {
    routes({ "GET /api/documents/d-1/draft": { ...EMPTY, draft: { ...EXPENSE, kind: "bill", due_date: null, item_lines: [] } } });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    expect(await within(card).findByText("Parts bought")).toBeTruthy();
    expect(within(card).getByText("What it was for")).toBeTruthy();
    expect(within(card).getByLabelText("Vendor")).toBeTruthy();
  });

  it("a stock list: accounts and new parts", async () => {
    const calls = routes({
      "GET /api/documents/d-1/draft": {
        ...EMPTY,
        draft: {
          kind: "inventory",
          date: null,
          income_account_id: null,
          expense_account_id: null,
          asset_account_id: null,
          parts: [{ existing_item_id: null, part_number: "BC-3030", name: "Brake chamber", description: "", type: "inventory", qty_on_hand: "4", unit_cost: null, list_price: null }],
        },
      },
    });
    render(signedIn(<Review id="d-1" />));
    const card = await draftCard();
    fireEvent.change(await within(card).findByLabelText("Sales go to"), { target: { value: "a-sales" } });
    fireEvent.change(within(card).getByLabelText("Cost of goods sold"), { target: { value: "a-cogs" } });
    fireEvent.change(within(card).getByLabelText("Inventory asset"), { target: { value: "a-stock" } });
    fireEvent.input(within(card).getByLabelText("Counted on"), { target: { value: "2026-11-30" } });
    fireEvent.click(within(card).getByRole("button", { name: /Add a part/ }));
    fireEvent.input(within(card).getByLabelText("Part 2 number"), { target: { value: "AF-11" } });
    fireEvent.input(within(card).getByLabelText("Part 2 name"), { target: { value: "Air filter" } });
    fireEvent.input(within(card).getByLabelText("Part 2 quantity on hand"), { target: { value: "6" } });
    fireEvent.input(within(card).getByLabelText("Part 2 cost"), { target: { value: "12" } });
    fireEvent.input(within(card).getByLabelText("Part 2 price"), { target: { value: "" } });
    fireEvent.click(within(card).getByRole("button", { name: "Remove part 1" }));
    fireEvent.input(within(card).getByLabelText("Counted on"), { target: { value: "" } });
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));
    await within(card).findByText("Saved.");
    const put = callsTo(calls, "/api/documents/d-1/draft").find((c) => c.method === "PUT") as Call;
    expect(put.body).toEqual({
      kind: "inventory",
      date: null,
      income_account_id: "a-sales",
      expense_account_id: "a-cogs",
      asset_account_id: "a-stock",
      parts: [{ existing_item_id: null, part_number: "AF-11", name: "Air filter", description: "", type: "inventory", qty_on_hand: "6", unit_cost: "12", list_price: null }],
    });
    expect(within(card).queryByRole("button", { name: "Remove part 1" })).toBeNull();
  });
});
