import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NewEntryButton } from "../src/components/NewEntry";
import { Documents } from "../src/screens/Documents";
import { Review } from "../src/screens/Review";
import { callsTo, goTo, json, later, SALES, server, signedIn, VIEWER } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  goTo("/");
});

const REFERENCE = {
  expense_accounts: [{ id: "a-fuel", name: "Fuel", type: "Expense" }],
  payment_accounts: [{ id: "a-visa", name: "Visa", type: "Credit Card" }],
  income_accounts: [{ id: "a-sales", name: "Sales", type: "Income" }],
  cogs_accounts: [{ id: "a-cogs", name: "Cost of parts", type: "Cost of Goods Sold" }],
  asset_accounts: [{ id: "a-stock", name: "Inventory", type: "Other Current Asset" }],
  tax_codes: [{ id: "t-hst", name: "HST ON" }],
  vendors: [],
};

const TYPED = {
  id: "t-1",
  filename: "Invoice",
  file_type: null,
  size_bytes: null,
  status: "read",
  guess: "invoice",
  uploaded_by_name: "Sam Ruiz",
  created_at: "2026-12-09T15:00:00Z",
  error: null,
  post_status: null,
  source: "typed",
  method: null,
  pages: null,
  read_at: "2026-12-09T15:00:00Z",
  text: null,
  table: null,
  table_rows: null,
  notes: [],
  confidence: null,
  reasons: [],
  hints: {},
};

const INVOICE = {
  kind: "invoice",
  date: "2026-12-09",
  doc_number: "",
  memo: "",
  tax_inclusive: false,
  total: null,
  customer: { id: "c-ridge", name: "Ridgeway Haulage", create: false },
  due_date: null,
  item_lines: [{ item_id: null, part_number: "", description: "", qty: "1", unit_price: "0", tax_code_id: null }],
};

const DRAFT_OUT = {
  draft: INVOICE,
  problems: ["Line 1 part: choose one."],
  warnings: [],
  post_status: null,
  qbo_type: null,
  qbo_ids: null,
  posted_at: null,
  post_error: null,
};

describe("starting an entry by hand", () => {
  it("makes the entry once, however often it is pressed, and opens it", async () => {
    const answer = later<Response>();
    const calls = server({ "POST /api/documents/new": () => answer.promise });
    render(signedIn(<NewEntryButton kind="invoice" customerId="c-ridge" />, SALES));
    const button = screen.getByRole("button", { name: "New invoice" });
    fireEvent.click(button);
    fireEvent.click(button);
    fireEvent.click(button);
    const working = await screen.findByRole("button", { name: "Starting…" });
    expect(working.getAttribute("aria-busy")).toBe("true");
    expect((working as HTMLButtonElement).disabled).toBe(true);
    answer.release(json({ id: "t-1" }, 201));
    await waitFor(() => expect(window.location.pathname).toBe("/documents/t-1"));
    const made = callsTo(calls, "/api/documents/new");
    expect(made).toHaveLength(1);
    expect(made[0]!.body).toEqual({ kind: "invoice", customer_id: "c-ridge" });
  });

  it("sends the part it was started from", async () => {
    const calls = server({ "POST /api/documents/new": json({ id: "t-2" }, 201) });
    render(signedIn(<NewEntryButton kind="invoice" label="Sell this part" itemId="i-bc" />));
    fireEvent.click(screen.getByRole("button", { name: "Sell this part" }));
    await waitFor(() => expect(window.location.pathname).toBe("/documents/t-2"));
    expect(callsTo(calls, "/api/documents/new")[0]!.body).toEqual({ kind: "invoice", item_id: "i-bc" });
  });

  it("says why it couldn't start, and can be tried again", async () => {
    let tries = 0;
    server({
      "POST /api/documents/new": () => (++tries === 1 ? json({ detail: "Your role can't do this." }, 403) : json({ id: "t-3" }, 201)),
    });
    render(signedIn(<NewEntryButton kind="inventory" />));
    fireEvent.click(screen.getByRole("button", { name: "New part" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Your role can't do this.");
    expect(window.location.pathname).toBe("/");
    fireEvent.click(screen.getByRole("button", { name: "New part" }));
    await waitFor(() => expect(window.location.pathname).toBe("/documents/t-3"));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("a network failure is explained", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))));
    render(signedIn(<NewEntryButton kind="bill" />));
    fireEvent.click(screen.getByRole("button", { name: "New bill" }));
    expect((await screen.findByRole("alert")).textContent).not.toBe("");
  });

  it("the receipts page offers all four, and lists typed entries without a size", async () => {
    server({ "/api/documents": [{ ...TYPED }] });
    render(signedIn(<Documents />, SALES));
    const offer = await screen.findByRole("region", { name: "Type one in" });
    for (const name of ["New invoice", "New part", "New bill", "New expense"]) {
      expect(within(offer).getByRole("button", { name })).toBeTruthy();
    }
    const row = await within(screen.getByRole("region", { name: "Uploads" })).findByRole("link", { name: /Invoice/ });
    expect(row.textContent).toContain("Invoice · Typed in · Sam Ruiz");
  });
});

describe("reviewing a typed entry", () => {
  it("shows only the draft: no file, no AI, its own title", async () => {
    server({
      "/api/documents/t-1": TYPED,
      "/api/documents/t-1/draft": DRAFT_OUT,
      "/api/documents/reference": REFERENCE,
    });
    render(signedIn(<Review id="t-1" />, SALES));
    expect(await screen.findByRole("heading", { name: "New invoice" })).toBeTruthy();
    await screen.findByText("Line 1 part: choose one.");
    expect(screen.queryByRole("region", { name: "Uploaded file" })).toBeNull();
    expect(screen.queryByText("Download the original")).toBeNull();
    expect(screen.queryByRole("button", { name: "Fill it in with AI" })).toBeNull();
    expect(screen.getByText("An owner or manager confirms drafts before they go to QuickBooks.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByText("Discard this draft?")).toBeTruthy();
  });

  it("a typed entry without its draft yet can be filled in by hand only", async () => {
    server({
      "/api/documents/t-1": TYPED,
      "/api/documents/t-1/draft": { ...DRAFT_OUT, draft: null, problems: [] },
      "/api/documents/reference": REFERENCE,
    });
    render(signedIn(<Review id="t-1" />, SALES));
    await screen.findByText("Start filling it in.");
    expect(screen.getByRole("button", { name: "I'll fill it in myself" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Fill it in with AI" })).toBeNull();
  });
});

describe("who sees the buttons", () => {
  it("viewers, who can't make drafts, don't get them on the parts page", async () => {
    const { Parts } = await import("../src/screens/Parts");
    server({ "/api/integrations/quickbooks/import": { synced_up_to: null }, "/api/parts": { parts: [], total: 0 } });
    render(signedIn(<Parts />, VIEWER));
    await screen.findByRole("heading", { name: "Parts" });
    expect(screen.queryByRole("button", { name: "New part" })).toBeNull();
    cleanup();
    render(signedIn(<Parts />, SALES));
    expect(await screen.findByRole("button", { name: "New part" })).toBeTruthy();
  });
});

describe("after sending to QuickBooks", () => {
  const POSTED = { ...DRAFT_OUT, problems: [], post_status: "posted", qbo_type: "Invoice", qbo_ids: ["9001"] };

  it("says when it was read back from QuickBooks and saved here", async () => {
    server({
      "/api/documents/t-1": { ...TYPED, post_status: "posted" },
      "/api/documents/t-1/draft": { ...POSTED, verified_at: "2026-12-09T15:01:00Z", verify_note: null },
      "/api/documents/reference": REFERENCE,
    });
    render(signedIn(<Review id="t-1" />));
    expect(
      await screen.findByText("Added to QuickBooks as an invoice (number 9001). Checked in QuickBooks and saved in PartTrail."),
    ).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
  });

  it("when the check couldn't finish, it can be checked again", async () => {
    const answer = later<Response>();
    const calls = server({
      "/api/documents/t-1": { ...TYPED, post_status: "posted" },
      "/api/documents/t-1/draft": { ...POSTED, verified_at: null, verify_note: "QuickBooks accepted it, but we couldn't read it back to check yet." },
      "/api/documents/reference": REFERENCE,
      "POST /api/documents/t-1/check": () => answer.promise,
    });
    render(signedIn(<Review id="t-1" />));
    const again = await screen.findByRole("button", { name: "Check again" });
    expect(screen.getByText(/couldn't read it back/)).toBeTruthy();
    fireEvent.click(again);
    fireEvent.click(again);
    expect(await screen.findByRole("button", { name: "Checking…" })).toBeTruthy();
    answer.release(json({ ...POSTED, verified_at: "2026-12-09T15:20:00Z", verify_note: null }));
    expect(await screen.findByText(/Checked in QuickBooks and saved in PartTrail/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Check again" })).toBeNull();
    expect(callsTo(calls, "/api/documents/t-1/check")).toHaveLength(1);
  });
});
