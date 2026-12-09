import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NeedsAttention, SnapReceipt } from "../src/components/NeedsAttention";
import { Customer } from "../src/screens/Customer";
import { Customers } from "../src/screens/Customers";
import { Review } from "../src/screens/Review";
import { callsTo, goTo, json, later, OWNER, SALES, server, signedIn } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  goTo("/");
});

const DETAIL = {
  id: "c-58",
  display_name: "Ridgeway Haulage",
  company_name: null,
  email: null,
  phone: "(905) 555-0142",
  city: "Mississauga",
  region: "ON",
  active: true,
  last_purchase: "2026-11-28",
  special_prices: 1,
  owes: "6120.00",
  sales_this_year: "84310.00",
  overdue_30: "0.00",
  invoices_this_year: 2,
  average_discount_pct: "-15.0",
  parts_bought: 3,
};

const NO_INVOICES = { invoices: [], total: 0, all_total: 0, part_filter: null };

const BC = {
  id: "p-11",
  part_number: "BC-3030",
  name: "Brake chamber 30/30",
  invoices: 2,
  qty: "3.0000",
  last_price: "85.0000",
  list_price: "100.0000",
  diff_from_list_pct: "-15.00",
  last_sold_on: "2026-11-28",
  last_doc_number: "INV-2041",
  last_document_id: "d-2041",
};

function customerServer(extra: Record<string, unknown> = {}) {
  return server({
    "/api/customers/c-58": DETAIL,
    "/api/customers/c-58/invoices": NO_INVOICES,
    "/api/customers/c-58/parts": (url: URL) =>
      url.searchParams.get("special") === "true"
        ? { parts: [BC], total: 1 }
        : { parts: [BC, { ...BC, id: "p-12", part_number: "AD-9", name: "AD-9", diff_from_list_pct: "0.00", last_doc_number: null }], total: 2 },
    "/api/customers/c-58/payments": {
      payments: [
        { id: "pay-2", txn_date: "2026-12-01", total: "610.00", currency: "CAD", method: null },
        { id: "pay-1", txn_date: "2026-10-28", total: "455.00", currency: "CAD", method: "Cheque" },
      ],
      total: 2,
    },
    ...extra,
  });
}

describe("a customer's tabs", () => {
  it("shows invoices first, then special prices, parts bought and payments", async () => {
    goTo("/customers/c-58");
    const calls = customerServer();
    render(signedIn(<Customer id="c-58" />));
    const tabs = await screen.findByRole("tablist", { name: "About this customer" });
    expect(within(tabs).getAllByRole("tab").map((t) => t.textContent)).toEqual([
      "Invoices",
      "Special prices1",
      "Parts bought3",
      "Payments",
    ]);
    expect(within(tabs).getByRole("tab", { name: "Invoices" }).getAttribute("aria-selected")).toBe("true");

    fireEvent.click(within(tabs).getByRole("tab", { name: /Special prices/ }));
    await waitFor(() => expect(window.location.search).toBe("?tab=special"));
    const special = await screen.findByRole("region", { name: "Special prices table" });
    expect(within(special).getByText("−15%")).toBeTruthy();
    expect(within(special).getByRole("link", { name: "BC-3030" }).getAttribute("href")).toBe("/parts/p-11");
    expect(screen.getByText("1 part last sold below list")).toBeTruthy();
    expect(callsTo(calls, "/api/customers/c-58/parts")[0]!.url.searchParams.get("special")).toBe("true");

    fireEvent.click(within(special).getByRole("button", { name: "Invoices →" }));
    await waitFor(() => expect(window.location.search).toBe("?part=BC-3030"));
  });

  it("parts bought and payments", async () => {
    goTo("/customers/c-58?tab=parts");
    customerServer();
    render(signedIn(<Customer id="c-58" />));
    const parts = await screen.findByRole("region", { name: "Parts bought table" });
    expect(within(parts).getByText("List")).toBeTruthy();
    expect(within(parts).getAllByRole("row")).toHaveLength(3);
    cleanup();

    goTo("/customers/c-58?tab=payments");
    customerServer();
    render(signedIn(<Customer id="c-58" />));
    const payments = await screen.findByRole("region", { name: "Payments" });
    expect(await within(payments).findByText("· Cheque", { exact: false })).toBeTruthy();
    expect(within(payments).getByText("2 in total")).toBeTruthy();
  });

  it("empty tabs and failures say so", async () => {
    goTo("/customers/c-58?tab=special");
    customerServer({ "/api/customers/c-58/parts": { parts: [], total: 0 } });
    render(signedIn(<Customer id="c-58" />));
    expect(await screen.findByText("They pay list prices: no special prices.")).toBeTruthy();
    cleanup();
    goTo("/customers/c-58?tab=parts");
    customerServer({ "/api/customers/c-58/parts": { parts: [], total: 0 } });
    render(signedIn(<Customer id="c-58" />));
    expect(await screen.findByText("No parts bought yet.")).toBeTruthy();
    cleanup();
    goTo("/customers/c-58?tab=payments");
    customerServer({ "/api/customers/c-58/payments": json({ detail: "Your role can't see this." }, 403) });
    render(signedIn(<Customer id="c-58" />));
    expect((await screen.findByRole("alert")).textContent).toBe("Your role can't see this.");
    cleanup();
    goTo("/customers/c-58?tab=payments");
    customerServer({ "/api/customers/c-58/payments": { payments: [], total: 0 } });
    render(signedIn(<Customer id="c-58" />));
    expect(await screen.findByText("No payments received yet.")).toBeTruthy();
  });

  it("a tab the role can't see falls back to invoices; the phone number can be called", async () => {
    goTo("/customers/c-58?tab=payments");
    const calls = customerServer();
    render(signedIn(<Customer id="c-58" />, SALES));
    const tabs = await screen.findByRole("tablist");
    expect(within(tabs).queryByRole("tab", { name: /Payments/ })).toBeNull();
    expect(within(tabs).getByRole("tab", { name: "Invoices" }).getAttribute("aria-selected")).toBe("true");
    expect(callsTo(calls, "/api/customers/c-58/payments")).toHaveLength(0);
    expect(screen.getByRole("link", { name: "Call" }).getAttribute("href")).toBe("tel:9055550142");
  });

  it("the parts pages move with the pager", async () => {
    goTo("/customers/c-58?tab=parts");
    const calls = customerServer({ "/api/customers/c-58/parts": { parts: [BC], total: 60 } });
    render(signedIn(<Customer id="c-58" />));
    await screen.findByRole("region", { name: "Parts bought table" });
    fireEvent.click(screen.getByRole("button", { name: /Next/ }));
    await waitFor(() => expect(window.location.search).toContain("offset=25"));
    await waitFor(() => expect(callsTo(calls, "/api/customers/c-58/parts").at(-1)!.url.searchParams.get("offset")).toBe("25"));
  });
});

describe("export list", () => {
  it("downloads the list as filtered on screen", async () => {
    goTo("/customers?filter=owes&q=ridge");
    server({
      "/api/customers": { customers: [], total: 0, counts: { all: 0, owes: 0, special_prices: 0, quiet: 0 } },
    });
    render(signedIn(<Customers />));
    const link = await screen.findByRole("link", { name: "Export list" });
    expect(link.getAttribute("href")).toBe("/api/customers/export?q=ridge&filter=owes");
    expect(link.getAttribute("download")).toBe("customers.csv");
  });
});

describe("needs attention (phone home)", () => {
  it("lists overdue bills, parts running low and what waits for review", () => {
    render(
      signedIn(
        <NeedsAttention
          data={{
            bills: [
              { id: "b-1", vendor: "Fleetline Supply", balance: "2150.00", days_overdue: 2 },
              { id: "b-2", vendor: "Hydro One", balance: "412.00", days_overdue: -5 },
            ],
            low_stock: [{ id: "p-11", part_number: "BC-3030", qty_on_hand: "2.0000" }],
            to_review: 3,
          }}
        />,
      ),
    );
    const card = screen.getByRole("region", { name: "Needs attention" });
    expect(within(card).getByText("Fleetline Supply bill overdue")).toBeTruthy();
    expect(within(card).queryByText(/Hydro One/)).toBeNull();
    expect(within(card).getByText("BC-3030 running low")).toBeTruthy();
    expect(within(card).getByRole("link", { name: /3 uploads to review/ }).getAttribute("href")).toBe("/documents");
  });

  it("shows nothing when nothing needs attention", () => {
    render(signedIn(<NeedsAttention data={{ bills: null, low_stock: [], to_review: 0 }} />));
    expect(screen.queryByRole("region", { name: "Needs attention" })).toBeNull();
  });
});

describe("snap a receipt", () => {
  it("uploads the photo once and opens it", async () => {
    const answer = later<Response>();
    const calls = server({ "POST /api/documents": () => answer.promise });
    render(signedIn(<SnapReceipt />));
    const input = screen.getByLabelText("Snap a receipt") as HTMLInputElement;
    expect(input.getAttribute("capture")).toBe("environment");
    const photo = new File(["jpeg"], "IMG_2041.jpg", { type: "image/jpeg" });
    fireEvent.change(input, { target: { files: [photo] } });
    fireEvent.change(input, { target: { files: [photo] } });
    expect(await screen.findByText("Uploading…")).toBeTruthy();
    answer.release(json({ id: "d-9", status: "received", duplicate: false }, 201));
    await waitFor(() => expect(window.location.pathname).toBe("/documents/d-9"));
    expect(callsTo(calls, "/api/documents")).toHaveLength(1);
  });

  it("refuses what can't be used, and explains a failed upload", async () => {
    server({ "POST /api/documents": json({ detail: "Files can be up to 15 MB." }, 413) });
    render(signedIn(<SnapReceipt />));
    const input = screen.getByLabelText("Snap a receipt") as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File([""], "empty.jpg", { type: "image/jpeg" })] } });
    expect((await screen.findByRole("alert")).textContent).not.toBe("");
    fireEvent.change(input, { target: { files: [new File(["x"], "r.jpg", { type: "image/jpeg" })] } });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Files can be up to 15 MB."));
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))));
    fireEvent.change(input, { target: { files: [new File(["x"], "r.jpg", { type: "image/jpeg" })] } });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Can't reach PartTrail. Check your internet connection."));
    fireEvent.change(input, { target: { files: [] } });
  });
});

describe("waiting for review, beside a draft", () => {
  it("lists the others still waiting, linking to each", async () => {
    const doc = {
      id: "d-1", filename: "petro.jpg", file_type: "jpeg", size_bytes: 100, status: "read", guess: "expense",
      uploaded_by_name: null, created_at: "2026-12-04T12:42:00Z", error: null, post_status: null, source: "upload",
      method: "ocr", pages: 1, read_at: null, text: null, table: null, table_rows: null, notes: [], confidence: null,
      reasons: [], hints: {},
    };
    const others = Array.from({ length: 7 }, (_, n) => ({ ...doc, id: `d-${n + 2}`, filename: `bill-${n + 2}.pdf`, guess: "bill" }));
    server({
      "/api/documents/d-1": doc,
      "/api/documents/d-1/draft": { draft: null, problems: [], warnings: [], post_status: null, qbo_type: null, qbo_ids: null, posted_at: null, post_error: null },
      "/api/documents/reference": { expense_accounts: [], payment_accounts: [], income_accounts: [], cogs_accounts: [], asset_accounts: [], tax_codes: [], vendors: [] },
      "/api/documents": [doc, ...others, { ...doc, id: "d-sent", post_status: "posted" }],
    });
    render(signedIn(<Review id="d-1" />, OWNER));
    const card = await screen.findByRole("region", { name: "Waiting for review" });
    const links = within(card).getAllByRole("link");
    expect(links[0]!.getAttribute("href")).toBe("/documents/d-2");
    expect(within(card).getByRole("link", { name: "2 more" })).toBeTruthy();
    expect(within(card).queryByText("petro.jpg")).toBeNull();
  });
});
