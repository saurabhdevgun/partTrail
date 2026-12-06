import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AreaChart, scale, Sparkline } from "../src/components/Chart";
import { greeting, Home, isoDaysAgo } from "../src/screens/Home";
import { callsTo, goTo, json, SALES, server, signedIn, VIEWER } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const WEEK = ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"].map(
  (d, i) => ({ day: d, money_in: String(i * 100), money_out: "50.00", expenses: "10.00", sales: String(i * 200) }),
);

export const DASHBOARD = {
  day: "2026-12-06",
  synced_up_to: null,
  today: {
    money_in: "4820.00",
    money_out: "1265.00",
    expenses: "310.00",
    average_in: "4300.00",
    change_in_pct: "12",
    last_7_days: WEEK,
  },
  bills: {
    total: "9410.00",
    count: 3,
    overdue_total: "2150.00",
    overdue_count: 1,
    bills: [
      { id: "b1", vendor: "Fleetline Supply", due_date: "2026-12-04", balance: "2150.00", days_overdue: 2 },
      { id: "b2", vendor: null, due_date: "2026-12-06", balance: "412.00", days_overdue: 0 },
      { id: "b3", vendor: "Northern Axle Co.", due_date: "2026-12-08", balance: "3880.00", days_overdue: -2 },
      { id: "b4", vendor: "Hydro One", due_date: "2026-12-05", balance: "10.00", days_overdue: 1 },
    ],
  },
  revenue: { this_month: "68900.00", last_month_to_date: "63800.00", change_pct: "8" },
  low_stock: [
    { id: "p-11", part_number: "BC-3030", name: "Brake chamber", qty_on_hand: "2.0000" },
    { id: "p-9", part_number: "AD-9", name: "Air dryer", qty_on_hand: "4.0000" },
  ],
  top_customers: [{ customer_id: "c-58", customer_name: "Ridgeway Haulage", sales: "9420.00" }],
};

const SYNC = { "/api/integrations/quickbooks/import": { synced_up_to: null } };

describe("Home", () => {
  it("shows today's numbers, bills, stock and customers", async () => {
    goTo("/");
    server({ ...SYNC, "/api/dashboard": DASHBOARD, "/api/money/daily": WEEK });
    render(signedIn(<Home />));
    expect(await screen.findByText("$4,820")).toBeTruthy();
    expect(screen.getByText("+12% vs daily average")).toBeTruthy();
    expect(screen.getByText("$1,265")).toBeTruthy();
    expect(screen.getByText("Expenses $310")).toBeTruthy();
    expect(screen.getByText("$9,410")).toBeTruthy();
    expect(screen.getByText("1 overdue")).toBeTruthy();
    expect(screen.getByText("Revenue, December")).toBeTruthy();
    expect(screen.getByText("+8% on last month so far")).toBeTruthy();
    expect(screen.getByText(/Sunday, December 6/)).toBeTruthy();

    const bills = screen.getByRole("region", { name: "Bills due" });
    expect(within(bills).getByText("Overdue 2 days")).toBeTruthy();
    expect(within(bills).getByText("Overdue 1 day")).toBeTruthy();
    expect(within(bills).getByText("Due today")).toBeTruthy();
    expect(within(bills).getByText("Unknown vendor")).toBeTruthy();
    expect(within(bills).getByText(/Due Dec\.? 8/)).toBeTruthy();

    const low = screen.getByRole("region", { name: "Running low" });
    expect(within(low).getByText("2 left")).toBeTruthy();
    expect(within(low).getAllByRole("link")[0].getAttribute("href")).toBe("/parts/p-11");
    const top = screen.getByRole("region", { name: "Top customers this month" });
    expect(within(top).getByText("$9,420.00")).toBeTruthy();
    expect(await screen.findByRole("table", { hidden: true })).toBeTruthy(); // the chart's numbers
  });

  it("switches the sales chart between days and months", async () => {
    goTo("/");
    const calls = server({
      ...SYNC,
      "/api/dashboard": DASHBOARD,
      "/api/money/daily": WEEK,
      "/api/money/revenue": { months: [{ month: "2026-11-01", revenue: "63800.00" }, { month: "2026-12-01", revenue: "68900.00" }] },
    });
    render(signedIn(<Home />));
    await screen.findByText("$4,820");
    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    await waitFor(() =>
      expect(callsTo(calls, "/api/money/daily").at(-1)?.url.searchParams.get("from")).toBe(isoDaysAgo(6)),
    );
    fireEvent.click(screen.getByRole("button", { name: "12 months" }));
    expect((await screen.findAllByText("Dec")).length).toBeGreaterThan(0);
    expect(callsTo(calls, "/api/money/revenue")).toHaveLength(1);
  });

  it("explains a chart that can't load", async () => {
    goTo("/");
    server({ ...SYNC, "/api/dashboard": DASHBOARD, "/api/money/daily": json({ detail: "Try later." }, 503) });
    render(signedIn(<Home />));
    expect((await screen.findByRole("alert")).textContent).toBe("Try later.");
  });

  it("handles quiet days and first months", async () => {
    goTo("/");
    server({
      ...SYNC,
      "/api/dashboard": {
        ...DASHBOARD,
        today: { ...DASHBOARD.today, change_in_pct: null, average_in: "0.00" },
        bills: { ...DASHBOARD.bills, bills: [], count: 1, overdue_count: 0 },
        revenue: { ...DASHBOARD.revenue, change_pct: null },
        low_stock: [],
        top_customers: [],
      },
      "/api/money/daily": [WEEK[0]],
    });
    render(signedIn(<Home />));
    expect(await screen.findByText("Daily average $0")).toBeTruthy();
    expect(screen.getByText("First month with sales")).toBeTruthy();
    expect(screen.getByText("Nothing due this week.")).toBeTruthy();
    expect(screen.getByText("1 bill")).toBeTruthy();
    expect(screen.getByText("Nothing is below its reorder point.")).toBeTruthy();
    expect(screen.getByText("No sales yet this month.")).toBeTruthy();
    expect(await screen.findByText("Not enough days to draw yet.")).toBeTruthy();
  });

  it("shows sales staff only what they may see", async () => {
    goTo("/");
    const calls = server({
      ...SYNC,
      "/api/dashboard": { ...DASHBOARD, today: null, bills: null, revenue: null, top_customers: null },
    });
    render(signedIn(<Home />, SALES));
    expect(await screen.findByRole("region", { name: "Running low" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Key numbers" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Sales" })).toBeNull();
    expect(callsTo(calls, "/api/money/daily")).toHaveLength(0);
  });

  it("hides money out when the role can't see expenses", async () => {
    goTo("/");
    server({
      ...SYNC,
      "/api/dashboard": { ...DASHBOARD, today: { ...DASHBOARD.today, money_out: null, expenses: null } },
      "/api/money/daily": WEEK,
    });
    render(signedIn(<Home />, { ...VIEWER, permissions: ["view_money", "view_inventory"] }));
    await screen.findByText("$4,820");
    expect(screen.queryByText("Money out today")).toBeNull();
  });

  it("explains a dashboard that can't load", async () => {
    goTo("/");
    server({ ...SYNC, "/api/dashboard": json({ detail: "Down for a moment." }, 503) });
    render(signedIn(<Home />, VIEWER));
    expect((await screen.findByRole("alert")).textContent).toBe("Down for a moment.");
  });
});

describe("greeting", () => {
  it.each([
    [3, "Good evening"],
    [9, "Good morning"],
    [14, "Good afternoon"],
    [21, "Good evening"],
    [24, "Hello"],
  ])("at %i:00 says %s", (hour, words) => {
    expect(greeting(hour)).toBe(words);
  });
});

describe("charts", () => {
  it("scales values into the box", () => {
    expect(scale([], 100, 10)).toEqual([]);
    expect(scale([0, 10], 100, 10, 0)).toEqual([
      [0, 10],
      [100, 0],
    ]);
    expect(scale([5], 100, 10, 0)).toEqual([[0, 0]]);
    expect(scale([0, 0], 100, 10, 0)).toEqual([
      [0, 10],
      [100, 10],
    ]);
  });

  it("draws nothing for a single point", () => {
    const { container } = render(<Sparkline values={[1]} color="red" label="x" />);
    expect(container.innerHTML).toBe("");
    render(<AreaChart points={[{ label: "a", value: 1 }]} label="x" format={String} />);
    expect(screen.getByText("Not enough days to draw yet.")).toBeTruthy();
  });

  it("counts days back on the device's calendar", () => {
    expect(isoDaysAgo(0, new Date(2026, 0, 3))).toBe("2026-01-03");
    expect(isoDaysAgo(6, new Date(2026, 0, 3))).toBe("2025-12-28");
    expect(isoDaysAgo(0)).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });
});
