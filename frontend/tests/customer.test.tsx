import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Customer, periodStart } from "../src/screens/Customer";
import { callsTo, goTo, json, SALES, server, signedIn, VIEWER } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const DETAIL = {
  id: "c-58",
  display_name: "Ridgeway Haulage",
  company_name: null,
  email: "ap@ridgewayhaul.ca",
  phone: "(905) 555-0142",
  city: "Mississauga",
  region: "ON",
  active: true,
  last_purchase: "2026-11-28",
  special_prices: 12,
  owes: "6120.00",
  sales_this_year: "84310.00",
  overdue_30: "2400.00",
  invoices_this_year: 142,
  average_discount_pct: "-9.0",
  parts_bought: 58,
};

const INVOICE = {
  id: "i-2041",
  doc_type: "invoice",
  doc_number: "INV-2041",
  txn_date: "2026-11-28",
  due_date: "2026-12-28",
  total: "1240.00",
  currency: "CAD",
  status: "unpaid",
  balance: "1240.00",
  overdue: false,
  matching_lines: null,
};

const ALL_INVOICES = {
  invoices: [
    INVOICE,
    { ...INVOICE, id: "i-2003", doc_number: "INV-2003", status: "unpaid", overdue: true },
    { ...INVOICE, id: "r-1", doc_type: "sales_receipt", doc_number: null, status: "paid", balance: "0.00", currency: "USD" },
  ],
  total: 3,
  all_total: 3,
  part_filter: null,
};

const WITH_PART = {
  invoices: [
    {
      ...INVOICE,
      matching_lines: [
        { line_num: 1, part_number: "BC-3030", qty: "2.0000", unit_price: "85.0000", amount: "170.00" },
      ],
    },
  ],
  total: 1,
  all_total: 3,
  part_filter: {
    query: "bc3030",
    parts: [{ id: "p-11", part_number: "BC-3030", name: "Brake chamber" }],
    summary: {
      invoices: 1,
      qty: "2.0000",
      average_price: "85.0000",
      last_price: "85.0000",
      list_price: "100.0000",
      diff_from_list_pct: "-15.00",
      last_sold_on: "2026-11-28",
      last_doc_number: "INV-2041",
    },
  },
};

function routes(invoices: (url: URL) => unknown = (url) => (url.searchParams.get("part") ? WITH_PART : ALL_INVOICES)) {
  return {
    "/api/integrations/quickbooks/import": { synced_up_to: null },
    "/api/customers/c-58": DETAIL,
    "/api/customers/c-58/invoices": invoices,
  };
}

describe("Customer", () => {
  it("shows the customer and their numbers", async () => {
    goTo("/customers/c-58");
    server(routes());
    render(signedIn(<Customer id="c-58" />));
    expect(await screen.findByRole("heading", { name: "Ridgeway Haulage" })).toBeTruthy();
    expect(screen.getByText("Mississauga, ON · (905) 555-0142 · ap@ridgewayhaul.ca")).toBeTruthy();
    expect(screen.getByText("$6,120.00")).toBeTruthy();
    expect(screen.getByText("$2,400.00 is 30+ days late")).toBeTruthy();
    expect(screen.getByText("12 parts")).toBeTruthy();
    expect(screen.getByText("average −9% vs list")).toBeTruthy();
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(4);
    expect(rows[1].textContent).toContain("Unpaid");
    expect(rows[2].textContent).toContain("Overdue");
    expect(rows[3].textContent).toContain("Receipt");
    expect(rows[3].textContent).toContain("US$");
    expect(screen.getByText("3 invoices")).toBeTruthy();
  });

  it("narrows invoices to a part number", async () => {
    goTo("/customers/c-58");
    const calls = server(routes());
    render(signedIn(<Customer id="c-58" />));
    await screen.findByRole("table");
    fireEvent.input(screen.getByLabelText("Show only invoices with this part number"), {
      target: { value: " bc3030 " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Show" }));
    expect(await screen.findByText("Last price for BC-3030")).toBeTruthy();
    expect(window.location.search).toBe("?part=bc3030");
    expect(callsTo(calls, "/api/customers/c-58/invoices").at(-1)?.url.searchParams.get("part")).toBe("bc3030");
    expect(screen.getAllByText("$85.00").length).toBeGreaterThan(0);
    expect(screen.getByText(/−15% vs list \(\$100\.00\)/)).toBeTruthy();
    expect(screen.getByText(/Bought 2 on 1 invoice · average \$85\.00/)).toBeTruthy();
    expect(screen.getByText("1 of 3 invoices include BC-3030")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "BC-3030 on this invoice" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Remove part filter bc3030" }));
    await waitFor(() => expect(window.location.search).toBe(""));
  });

  it("clears the part filter from the footer too", async () => {
    goTo("/customers/c-58?part=bc3030");
    server(routes());
    render(signedIn(<Customer id="c-58" />));
    fireEvent.click(await screen.findByRole("button", { name: "Clear part filter" }));
    await waitFor(() => expect(window.location.search).toBe(""));
  });

  it("says when no part has that number", async () => {
    goTo("/customers/c-58?part=zz-9");
    server(
      routes(() => ({
        invoices: [],
        total: 0,
        all_total: 3,
        part_filter: { query: "zz-9", parts: [], summary: null },
      })),
    );
    render(signedIn(<Customer id="c-58" />));
    expect(await screen.findByText(/No part is numbered “zz-9”/)).toBeTruthy();
    expect(screen.queryByText("No invoices match.")).toBeNull();
  });

  it("says when the customer never bought the part", async () => {
    goTo("/customers/c-58?part=sl-221");
    server(
      routes(() => ({
        invoices: [],
        total: 0,
        all_total: 3,
        part_filter: {
          query: "sl-221",
          parts: [{ id: "p-13", part_number: "SL-221", name: "Slack adjuster" }],
          summary: { invoices: 0, qty: "0", average_price: null, last_price: null, list_price: null,
                     diff_from_list_pct: null, last_sold_on: null, last_doc_number: null },
        },
      })),
    );
    render(signedIn(<Customer id="c-58" />));
    expect(await screen.findByText("This customer hasn't bought SL-221.")).toBeTruthy();
    expect(screen.getByText("No invoices match.")).toBeTruthy();
  });

  it("shows list price when they paid list", async () => {
    goTo("/customers/c-58?part=bc3030");
    server(
      routes(() => ({
        ...WITH_PART,
        part_filter: {
          ...WITH_PART.part_filter,
          summary: { ...WITH_PART.part_filter.summary, diff_from_list_pct: "0.00", average_price: null,
                     last_doc_number: null, invoices: 2 },
        },
      })),
    );
    render(signedIn(<Customer id="c-58" />));
    expect(await screen.findByText(/List price \$100\.00/)).toBeTruthy();
    expect(screen.getByText(/Bought 2 on 2 invoices$/)).toBeTruthy();
  });

  it("filters by paid or unpaid, and by dates", async () => {
    goTo("/customers/c-58");
    const calls = server(routes());
    render(signedIn(<Customer id="c-58" />));
    await screen.findByRole("table");
    fireEvent.click(screen.getByRole("button", { name: "Unpaid" }));
    await waitFor(() => expect(window.location.search).toBe("?status=unpaid"));
    fireEvent.change(screen.getByLabelText("Dates"), { target: { value: "year" } });
    await waitFor(() => expect(window.location.search).toBe("?status=unpaid&period=year"));
    const last = callsTo(calls, "/api/customers/c-58/invoices").at(-1);
    expect(last?.url.searchParams.get("status")).toBe("unpaid");
    expect(last?.url.searchParams.get("from")).toBe(`${new Date().getFullYear()}-01-01`);
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    fireEvent.change(screen.getByLabelText("Dates"), { target: { value: "all" } });
    await waitFor(() => expect(window.location.search).toBe(""));
  });

  it("works out where date ranges start", () => {
    const today = new Date(2026, 11, 6);
    expect(periodStart("all", today)).toBeNull();
    expect(periodStart("year", today)).toBe("2026-01-01");
    expect(periodStart("12m", today)).toBe("2025-12-06");
    expect(periodStart("12m")).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });

  it("pages through invoices", async () => {
    goTo("/customers/c-58");
    const calls = server(routes(() => ({ ...ALL_INVOICES, total: 75 })));
    render(signedIn(<Customer id="c-58" />));
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(callsTo(calls, "/api/customers/c-58/invoices").at(-1)?.url.searchParams.get("offset")).toBe("50"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(window.location.search).toBe(""));
  });

  it("hides balances from sales staff", async () => {
    goTo("/customers/c-58");
    const detail = { ...DETAIL, owes: null, sales_this_year: null, overdue_30: null };
    server({ ...routes(() => ({ ...ALL_INVOICES, invoices: [{ ...INVOICE, status: null }] })), "/api/customers/c-58": detail });
    render(signedIn(<Customer id="c-58" />, SALES));
    const table = await screen.findByRole("table");
    expect(table.textContent).not.toContain("Status");
    expect(screen.queryByText("Owes you")).toBeNull();
    expect(screen.queryByRole("group", { name: "Paid or not" })).toBeNull();
    expect(screen.getAllByText("Special prices").length).toBeGreaterThan(0);
    expect(screen.queryByRole("tab", { name: /Payments/ })).toBeNull(); // money: no
  });

  it("shows only the customer to roles without prices", async () => {
    goTo("/customers/c-58");
    const detail = { ...DETAIL, special_prices: null, owes: null, sales_this_year: null };
    const calls = server({ ...routes(), "/api/customers/c-58": detail });
    render(signedIn(<Customer id="c-58" />, { ...VIEWER, permissions: ["view_customers"] }));
    expect(await screen.findByRole("heading", { name: "Ridgeway Haulage" })).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
    expect(callsTo(calls, "/api/customers/c-58/invoices")).toHaveLength(0);
  });

  it("shows inactive customers and missing details plainly", async () => {
    goTo("/customers/c-58");
    server({
      ...routes(),
      "/api/customers/c-58": { ...DETAIL, active: false, city: null, region: null, phone: null, email: null,
                               overdue_30: "0.00", owes: "0.00", special_prices: 0, average_discount_pct: null,
                               invoices_this_year: null },
    });
    render(signedIn(<Customer id="c-58" />));
    expect(await screen.findByText("Inactive in QuickBooks")).toBeTruthy();
    expect(screen.getByText(/No contact details/)).toBeTruthy();
    expect(screen.getByText("0 parts")).toBeTruthy();
  });

  it("explains a customer that isn't there", async () => {
    goTo("/customers/nope");
    server({ "/api/customers/nope": json({ detail: "No such customer." }, 404) });
    render(signedIn(<Customer id="nope" />));
    expect((await screen.findByRole("alert")).textContent).toBe("No such customer.");
    expect(screen.getByRole("link", { name: "‹ Customers" })).toBeTruthy();
  });

  it("explains when invoices can't load", async () => {
    goTo("/customers/c-58");
    server(routes(() => json({ detail: "Try again later." }, 503)));
    render(signedIn(<Customer id="c-58" />));
    expect((await screen.findByRole("alert")).textContent).toBe("Try again later.");
  });
});
