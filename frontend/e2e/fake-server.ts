/** Answers the app's API calls in the browser tests, so the screens can be checked without a
 * database. Each test can change what the fake server says. */
import type { Page, Route } from "@playwright/test";

export const OWNER = {
  email: "olive@acme.example",
  full_name: "Olive Grant",
  role: "owner",
  permissions: [
    "view_inventory", "view_customers", "view_prices", "view_costs", "view_money",
    "view_expenses", "use_assistant", "manage_users", "manage_company", "view_audit_log",
  ],
  mfa_state: "complete",
  totp_enabled: true,
  tenant_slug: "acme",
};

const RIDGEWAY = {
  id: "c-58", display_name: "Ridgeway Haulage", company_name: null, email: "ap@ridgewayhaul.ca",
  phone: "(905) 555-0142", city: "Mississauga", region: "ON", active: true,
  last_purchase: "2026-11-28", special_prices: 12, owes: "6120.00", sales_this_year: "84310.00",
};

const MAPLE = {
  ...RIDGEWAY, id: "c-61", display_name: "Maple Freight", city: "Brampton", phone: "416-555-0199",
  email: null, last_purchase: "2026-11-12", special_prices: 3, owes: "0.00", sales_this_year: "7115.00",
};

const INVOICE = {
  id: "i-2041", doc_type: "invoice", doc_number: "INV-2041", txn_date: "2026-11-28",
  due_date: "2026-12-28", total: "1240.00", currency: "CAD", status: "unpaid", balance: "1240.00",
  overdue: false, matching_lines: null,
};

export interface FakeState {
  signedIn: boolean;
  mfaRequired: boolean;
}

export async function fakeServer(page: Page, state: FakeState = { signedIn: true, mfaRequired: false }) {
  const fulfil = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();
    const path = url.pathname;

    if (path === "/api/auth/me") {
      if (!state.signedIn) return fulfil(route, { detail: "Sign in" }, 401);
      return fulfil(route, state.mfaRequired ? { ...OWNER, mfa_state: "pending", permissions: [] } : OWNER);
    }
    if (path === "/api/auth/login" && method === "POST") {
      const { password } = route.request().postDataJSON() as { password: string };
      if (password !== "correct horse battery") {
        return fulfil(route, { detail: "Wrong email or password." }, 401);
      }
      state.signedIn = true;
      return fulfil(route, { status: state.mfaRequired ? "mfa_required" : "ok", csrf_token: "t" });
    }
    if (path === "/api/auth/login/verify" && method === "POST") {
      state.mfaRequired = false;
      return fulfil(route, { status: "ok", csrf_token: "t" });
    }
    if (path === "/api/auth/logout") {
      state.signedIn = false;
      return route.fulfill({ status: 204 });
    }
    if (!state.signedIn) return fulfil(route, { detail: "Sign in" }, 401);

    if (path === "/api/integrations/quickbooks/import") {
      return fulfil(route, { running: false, synced_up_to: new Date(Date.now() - 4 * 60000).toISOString(),
                             sync_error: null, entities: [] });
    }
    if (path === "/api/search") {
      const q = (url.searchParams.get("q") ?? "").toLowerCase();
      const customers = [RIDGEWAY, MAPLE].filter((c) => c.display_name.toLowerCase().includes(q));
      return fulfil(route, { parts: [], customers, invoices: [] });
    }
    if (path === "/api/customers") {
      const q = (url.searchParams.get("q") ?? "").toLowerCase();
      const filter = url.searchParams.get("filter");
      let customers = [MAPLE, RIDGEWAY].filter((c) => c.display_name.toLowerCase().includes(q));
      if (filter === "owes") customers = customers.filter((c) => Number(c.owes) > 0);
      return fulfil(route, { customers, total: customers.length,
                             counts: { all: 2, owes: 1, special_prices: 2, quiet: 0 } });
    }
    if (path === "/api/customers/c-58") {
      return fulfil(route, { ...RIDGEWAY, overdue_30: "2400.00", invoices_this_year: 142,
                             average_discount_pct: "-9.0", parts_bought: 58 });
    }
    if (path === "/api/customers/c-58/invoices") {
      const part = url.searchParams.get("part");
      if (!part) {
        return fulfil(route, {
          invoices: [INVOICE, { ...INVOICE, id: "i-2003", doc_number: "INV-2003", txn_date: "2026-10-15",
                                total: "610.00", status: "paid", balance: "0.00" }],
          total: 2, all_total: 2, part_filter: null,
        });
      }
      return fulfil(route, {
        invoices: [{ ...INVOICE, matching_lines: [{ line_num: 1, part_number: "BC-3030", qty: "2.0000",
                                                    unit_price: "85.0000", amount: "170.00" }] }],
        total: 1, all_total: 2,
        part_filter: {
          query: part, parts: [{ id: "p-11", part_number: "BC-3030", name: "Brake chamber" }],
          summary: { invoices: 1, qty: "2.0000", average_price: "85.0000", last_price: "85.0000",
                     list_price: "100.0000", diff_from_list_pct: "-15.00", last_sold_on: "2026-11-28",
                     last_doc_number: "INV-2041" },
        },
      });
    }
    return fulfil(route, { detail: "Not in the fake server" }, 404);
  });
  return state;
}
