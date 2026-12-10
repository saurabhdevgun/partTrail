import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Part } from "../src/screens/Part";
import { Parts, StockPill } from "../src/screens/Parts";
import { callsTo, goTo, json, OWNER, SALES, server, signedIn, VIEWER } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const BC = {
  id: "p-11",
  part_number: "BC-3030",
  name: "Brake chamber 30/30",
  description: "Long stroke",
  type: "inventory",
  active: true,
  qty_on_hand: "2.0000",
  reorder_point: "5.0000",
  low_stock: true,
  list_price: "100.0000",
  purchase_cost: "62.0000",
};

const LABOUR = { ...BC, id: "p-14", part_number: "Labour", name: "Labour", description: null, type: "service",
                 qty_on_hand: null, reorder_point: null, low_stock: false, active: false };
const AD = { ...BC, id: "p-9", part_number: "AD-9", name: "Air dryer", qty_on_hand: "20.0000", low_stock: false };

const SYNC = { "/api/integrations/quickbooks/import": { synced_up_to: null } };

describe("Parts", () => {
  it("lists parts with stock and prices", async () => {
    goTo("/parts");
    server({ ...SYNC, "/api/parts": { parts: [AD, BC, LABOUR], total: 3 } });
    render(signedIn(<Parts />));
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows[2].textContent).toContain("2 · low");
    expect(rows[2].textContent).toContain("$100.00");
    expect(rows[2].textContent).toContain("$62.00");
    expect(rows[1].textContent).toContain("20");
    expect(rows[3].textContent).toContain("Inactive");
    expect(screen.getByText("3 parts")).toBeTruthy();
  });

  it("searches and narrows to parts running low", async () => {
    goTo("/parts");
    const calls = server({ ...SYNC, "/api/parts": { parts: [BC], total: 1 } });
    render(signedIn(<Parts />));
    await screen.findByRole("table");
    fireEvent.input(screen.getByLabelText("Search parts by part number or name"), { target: { value: "bc 3030" } });
    await waitFor(() => expect(window.location.search).toBe("?q=bc+3030"));
    fireEvent.click(screen.getByRole("button", { name: "Running low only" }));
    await waitFor(() => expect(callsTo(calls, "/api/parts").at(-1)?.url.searchParams.get("low_stock")).toBe("true"));
    expect(screen.getByText("1 part")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Running low only" }));
    await waitFor(() => expect(window.location.search).toBe("?q=bc+3030"));
  });

  it("shows QuickBooks services only when asked", async () => {
    goTo("/parts");
    const LABOUR = { ...AD, id: "p-14", part_number: "Labour", name: "Labour", type: "service", qty_on_hand: null };
    const calls = server({ ...SYNC, "/api/parts": { parts: [LABOUR], total: 1 } });
    render(signedIn(<Parts />));
    await screen.findByRole("table");
    expect(callsTo(calls, "/api/parts").at(-1)?.url.searchParams.get("include_services")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show services" }));
    await waitFor(() =>
      expect(callsTo(calls, "/api/parts").at(-1)?.url.searchParams.get("include_services")).toBe("true"),
    );
    expect(window.location.search).toBe("?services=1");
    expect(screen.getByRole("button", { name: "Show services" }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getAllByText("Service").length).toBeGreaterThan(0);
  });

  it("hides prices and costs by role", async () => {
    goTo("/parts");
    server({ ...SYNC, "/api/parts": { parts: [{ ...BC, list_price: null, purchase_cost: null }], total: 1 } });
    render(signedIn(<Parts />, VIEWER));
    const table = await screen.findByRole("table");
    expect(table.textContent).not.toContain("List price");
    expect(table.textContent).not.toContain("Cost");
  });

  it.each([
    ["/parts?q=zzz", "No parts match “zzz”."],
    ["/parts?low=1", "Nothing is running low."],
    ["/parts", "No parts here yet."],
  ])("explains an empty list at %s", async (path, message) => {
    goTo(path);
    server({ ...SYNC, "/api/parts": { parts: [], total: 0 } });
    render(signedIn(<Parts />));
    expect(await screen.findByText(message)).toBeTruthy();
  });

  it("pages and shows errors", async () => {
    goTo("/parts");
    server({ ...SYNC, "/api/parts": { parts: [BC], total: 70 } });
    render(signedIn(<Parts />));
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await waitFor(() => expect(window.location.search).toBe("?offset=50"));
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(window.location.search).toBe(""));
    cleanup();
    server({ ...SYNC, "/api/parts": json({ detail: "Nope." }, 500) });
    render(signedIn(<Parts />));
    expect((await screen.findByRole("alert")).textContent).toBe("Nope.");
  });

  it("shows stock plainly", () => {
    render(
      <ul>
        <li><StockPill part={{ ...BC, qty_on_hand: "0.0000" }} /></li>
        <li><StockPill part={LABOUR} /></li>
      </ul>,
    );
    expect(screen.getByText("0 · low")).toBeTruthy();
    expect(screen.getByText("—")).toBeTruthy();
  });
});

const PRICES = [
  { customer_id: "c-58", customer_name: "Ridgeway Haulage", last_price: "85.0000", list_price: "100.0000",
    diff_from_list_pct: "-15.00", last_sold_on: "2026-11-28", doc_number: "INV-2041", times_bought: 8 },
  { customer_id: "c-61", customer_name: "Maple Freight", last_price: "100.0000", list_price: "100.0000",
    diff_from_list_pct: "0.00", last_sold_on: "2026-11-12", doc_number: null, times_bought: 1 },
  { customer_id: "c-70", customer_name: null, last_price: "110.0000", list_price: "100.0000",
    diff_from_list_pct: "10.00", last_sold_on: "2026-10-01", doc_number: null, times_bought: 1 },
  { customer_id: "c-71", customer_name: "Odd Co", last_price: null, list_price: null,
    diff_from_list_pct: null, last_sold_on: "2026-09-01", doc_number: null, times_bought: 1 },
];

const DETAIL = {
  ...BC,
  last_bought: { txn_date: "2026-11-18", vendor: "Fleetline Supply", qty: "10.0000", unit_cost: "62.0000" },
  customer_prices: { customers: 4, lowest: "85.0000", highest: "110.0000" },
};

function partRoutes(detail: unknown = DETAIL) {
  return {
    ...SYNC,
    "/api/parts/p-11": detail,
    "/api/parts/p-11/prices": (url: URL) => {
      const who = (url.searchParams.get("customer") ?? "").toLowerCase();
      const rows = PRICES.filter((p) => (p.customer_name ?? "").toLowerCase().includes(who));
      return rows.slice(0, Number(url.searchParams.get("limit") ?? 50));
    },
  };
}

describe("Part", () => {
  it("shows the part, stock, prices and where it was bought", async () => {
    goTo("/parts/p-11");
    server(partRoutes());
    render(signedIn(<Part id="p-11" />));
    expect(await screen.findByRole("heading", { name: "BC-3030" })).toBeTruthy();
    expect(screen.getByText("Brake chamber 30/30 · Stocked part")).toBeTruthy();
    expect(screen.getByText("Long stroke")).toBeTruthy();
    expect(screen.getByText("Reorder at 5")).toBeTruthy();
    expect(screen.getAllByText("$100.00").length).toBeGreaterThan(0);
    expect(screen.getByText("Fleetline Supply, 10 units, @ $62.00")).toBeTruthy();
    expect(screen.getByText(/From \$85\.00 to \$110\.00 · 4 customers/)).toBeTruthy();

    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows[1].textContent).toContain("−15%");
    expect(rows[2].textContent).toContain("List");
    expect(rows[3].textContent).toContain("+10%");
    expect(rows[3].textContent).toContain("—");
    expect(
      within(table).getByRole("link", { name: "Invoices with BC-3030 for Ridgeway Haulage" }).getAttribute("href"),
    ).toBe("/customers/c-58?part=BC-3030");
    expect(within(table).getByRole("link", { name: "Invoices with BC-3030 for this customer" })).toBeTruthy();
  });

  it("answers “what did I charge…”", async () => {
    goTo("/parts/p-11");
    server(partRoutes());
    render(signedIn(<Part id="p-11" />));
    await screen.findByRole("heading", { name: "BC-3030" });
    expect(screen.getByText("Type a customer to see the last price they paid.")).toBeTruthy();
    fireEvent.input(screen.getByLabelText("Customer name"), { target: { value: "ridge" } });
    expect(await screen.findByText("$85.00", { selector: "p" })).toBeTruthy();
    expect(screen.getByText(/−15% vs list · Nov\.? 28, 2026 · INV-2041/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Every invoice with BC-3030 for them →" }).getAttribute("href")).toBe(
      "/customers/c-58?part=BC-3030",
    );
    fireEvent.input(screen.getByLabelText("Customer name"), { target: { value: "maple" } });
    expect(await screen.findByText(/^List price ·/)).toBeTruthy();
    fireEvent.input(screen.getByLabelText("Customer name"), { target: { value: "nobody" } });
    expect(await screen.findByText("No customer matching “nobody” has bought BC-3030.")).toBeTruthy();
  });

  it("filters the price table", async () => {
    goTo("/parts/p-11");
    server(partRoutes());
    render(signedIn(<Part id="p-11" />));
    await screen.findByRole("table");
    fireEvent.input(screen.getByLabelText("Filter customers"), { target: { value: "zz" } });
    expect(await screen.findByText("No customer matching “zz” has bought it.")).toBeTruthy();
  });

  it("explains a part nobody bought, at one price, with no stock count", async () => {
    goTo("/parts/p-11");
    const detail = { ...DETAIL, type: "service", qty_on_hand: null, last_bought: null, description: null,
                     name: "BC-3030", active: false, customer_prices: { customers: 1, lowest: "90.0000", highest: "90.0000" } };
    server({ ...partRoutes(detail), "/api/parts/p-11/prices": [] });
    render(signedIn(<Part id="p-11" />));
    expect(await screen.findByText("Service · inactive in QuickBooks")).toBeTruthy();
    expect(screen.getByText(/\$90\.00 for everyone · 1 customer$/)).toBeTruthy();
    expect(await screen.findByText("No customer has bought this part yet.")).toBeTruthy();
    expect(screen.queryByText("In stock")).toBeNull();
  });

  it("shows stock at zero as a problem", async () => {
    goTo("/parts/p-11");
    server(partRoutes({ ...DETAIL, qty_on_hand: "0.0000", reorder_point: null, customer_prices: { customers: 0, lowest: null, highest: null },
                        last_bought: { txn_date: "2026-11-18", vendor: null, qty: null, unit_cost: null }, type: "custom" }));
    render(signedIn(<Part id="p-11" />, OWNER));
    expect(await screen.findByText("Brake chamber 30/30 · custom")).toBeTruthy();
  });

  it("shows viewers stock only", async () => {
    goTo("/parts/p-11");
    const calls = server(partRoutes({ ...DETAIL, list_price: null, purchase_cost: null, last_bought: null, customer_prices: null }));
    render(signedIn(<Part id="p-11" />, VIEWER));
    expect(await screen.findByText("In stock")).toBeTruthy();
    expect(screen.queryByText("What did I charge…")).toBeNull();
    expect(screen.queryByText("List price")).toBeNull();
    expect(callsTo(calls, "/api/parts/p-11/prices")).toHaveLength(0);
  });

  it("shows sales staff prices but not costs", async () => {
    goTo("/parts/p-11");
    server(partRoutes({ ...DETAIL, purchase_cost: null, last_bought: null }));
    render(signedIn(<Part id="p-11" />, SALES));
    expect(await screen.findByText("What did I charge…")).toBeTruthy();
    expect(screen.queryByText("Cost")).toBeNull();
    expect(screen.queryByText("Last bought")).toBeNull();
  });

  it("explains a part that isn't there, or prices that can't load", async () => {
    goTo("/parts/nope");
    server({ ...SYNC, "/api/parts/nope": json({ detail: "No such part." }, 404) });
    render(signedIn(<Part id="nope" />));
    expect((await screen.findByRole("alert")).textContent).toBe("No such part.");
    cleanup();
    server({ ...partRoutes(), "/api/parts/p-11/prices": json({ detail: "Busy." }, 503) });
    render(signedIn(<Part id="p-11" />));
    expect((await screen.findByRole("alert")).textContent).toBe("Busy.");
  });
});

describe("Part: average cost", () => {
  it("shows what each one cost on average to owners and managers", async () => {
    goTo("/parts/p-11");
    server(partRoutes({ ...DETAIL, average_cost: "61.5000", average_cost_purchases: 3 }));
    render(signedIn(<Part id="p-11" />));
    expect(await screen.findByText("Average cost")).toBeTruthy();
    expect(screen.getByText("$61.50")).toBeTruthy();
    expect(screen.getByText("Last 12 months · 3 purchases")).toBeTruthy();
    cleanup();
    server(partRoutes({ ...DETAIL, average_cost: "62.0000", average_cost_purchases: 1 }));
    render(signedIn(<Part id="p-11" />));
    expect(await screen.findByText("Last 12 months · 1 purchase")).toBeTruthy();
    cleanup();
    server(partRoutes({ ...DETAIL, average_cost: null, average_cost_purchases: null }));
    render(signedIn(<Part id="p-11" />));
    await screen.findByRole("heading", { name: "BC-3030" });
    expect(screen.queryByText("Average cost")).toBeNull();
  });
});
