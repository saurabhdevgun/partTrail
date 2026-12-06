import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Customers } from "../src/screens/Customers";
import { callsTo, goTo, json, SALES, server, signedIn } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const RIDGEWAY = {
  id: "c-58",
  display_name: "Ridgeway Haulage",
  company_name: "Ridgeway Haulage Inc.",
  email: "ap@ridgewayhaul.ca",
  phone: "(905) 555-0142",
  city: "Mississauga",
  region: "ON",
  active: true,
  last_purchase: "2026-11-28",
  special_prices: 12,
  owes: "6120.00",
  sales_this_year: "84310.00",
};

const NORTHLINE = {
  ...RIDGEWAY,
  id: "c-62",
  display_name: "Northline Transport",
  city: null,
  region: null,
  phone: null,
  last_purchase: null,
  special_prices: 0,
  owes: "0.00",
  sales_this_year: "0.00",
};

const LIST = {
  customers: [NORTHLINE, RIDGEWAY],
  total: 2,
  counts: { all: 2, owes: 1, special_prices: 1, quiet: 1 },
};

const SYNC = { "/api/integrations/quickbooks/import": { synced_up_to: null } };

describe("Customers", () => {
  it("lists customers with what they owe", async () => {
    goTo("/customers");
    server({ ...SYNC, "/api/customers": LIST });
    render(signedIn(<Customers />));
    const table = await screen.findByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[2].textContent).toContain("Ridgeway Haulage");
    expect(rows[2].textContent).toContain("$6,120.00");
    expect(rows[2].textContent).toContain("12 parts");
    expect(rows[1].textContent).toContain("Never");
    expect(screen.getByText("2 customers")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Owe money\s*1/ })).toBeTruthy();
    const links = screen.getAllByRole("link", { name: /Ridgeway Haulage/ });
    expect(links[0].getAttribute("href")).toBe("/customers/c-58");
  });

  it("searches as you type and keeps the search in the address", async () => {
    goTo("/customers");
    const calls = server({ ...SYNC, "/api/customers": LIST });
    render(signedIn(<Customers />));
    await screen.findByRole("table");
    fireEvent.input(screen.getByLabelText(/Search customers/), { target: { value: "ridge" } });
    await waitFor(() =>
      expect(callsTo(calls, "/api/customers").some((c) => c.url.searchParams.get("q") === "ridge")).toBe(true),
    );
    expect(window.location.search).toBe("?q=ridge");
  });

  it("filters with the chips", async () => {
    goTo("/customers?offset=50");
    const calls = server({ ...SYNC, "/api/customers": LIST });
    render(signedIn(<Customers />));
    fireEvent.click(await screen.findByRole("button", { name: /Owe money/ }));
    await waitFor(() =>
      expect(callsTo(calls, "/api/customers").at(-1)?.url.searchParams.get("filter")).toBe("owes"),
    );
    expect(window.location.search).toBe("?filter=owes");
    expect(screen.getByRole("button", { name: /Owe money/ }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: /^All/ }));
    await waitFor(() => expect(window.location.search).toBe(""));
  });

  it("hides money from sales staff", async () => {
    goTo("/customers");
    server({
      ...SYNC,
      "/api/customers": {
        ...LIST,
        customers: LIST.customers.map((c) => ({ ...c, owes: null, sales_this_year: null })),
        counts: { ...LIST.counts, owes: null },
      },
    });
    render(signedIn(<Customers />, SALES));
    const table = await screen.findByRole("table");
    expect(table.textContent).not.toContain("Owes you");
    expect(table.textContent).not.toContain("Sales this year");
    expect(screen.queryByRole("button", { name: /Owe money/ })).toBeNull();
  });

  it("says when nothing matches", async () => {
    goTo("/customers?q=zzz");
    server({ ...SYNC, "/api/customers": { ...LIST, customers: [], total: 0 } });
    render(signedIn(<Customers />));
    expect(await screen.findByText("No customers match “zzz”.")).toBeTruthy();
  });

  it("says when there are no customers yet", async () => {
    goTo("/customers");
    server({ ...SYNC, "/api/customers": { customers: [], total: 0, counts: { all: 0, owes: 0, special_prices: 0, quiet: 0 } } });
    render(signedIn(<Customers />));
    expect(await screen.findByText("No customers here yet.")).toBeTruthy();
    expect(screen.getByText("0 customers")).toBeTruthy();
  });

  it("pages through long lists", async () => {
    goTo("/customers");
    const calls = server({ ...SYNC, "/api/customers": { ...LIST, total: 120 } });
    render(signedIn(<Customers />));
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(callsTo(calls, "/api/customers").at(-1)?.url.searchParams.get("offset")).toBe("50"),
    );
    expect(screen.getByText("51–100 of 120")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(window.location.search).toBe(""));
  });

  it("shows a problem loading", async () => {
    goTo("/customers");
    server({ ...SYNC, "/api/customers": json({ detail: "Your role can't do that." }, 403) });
    render(signedIn(<Customers />));
    expect((await screen.findByRole("alert")).textContent).toBe("Your role can't do that.");
  });

  it("names a single customer in the singular", async () => {
    goTo("/customers");
    server({ ...SYNC, "/api/customers": { ...LIST, customers: [RIDGEWAY], total: 1, counts: { ...LIST.counts, all: 1 } } });
    render(signedIn(<Customers />));
    expect(await screen.findByText("1 customer")).toBeTruthy();
  });
});
