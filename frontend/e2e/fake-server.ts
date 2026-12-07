/** Answers the app's API calls in the browser tests, so the screens can be checked without a
 * database. Each test can change what the fake server says. */
import type { Page, Route } from "@playwright/test";

export const OWNER = {
  email: "olive@acme.example",
  full_name: "Olive Grant",
  role: "owner",
  permissions: [
    "view_inventory", "view_customers", "view_prices", "view_costs", "view_money",
    "view_expenses", "use_assistant", "upload_documents", "post_to_quickbooks",
    "manage_users", "manage_company",
    "view_audit_log",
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

const BC3030 = {
  id: "p-11", part_number: "BC-3030", name: "Brake chamber 30/30", description: null, type: "inventory",
  active: true, qty_on_hand: "2.0000", reorder_point: "5.0000", low_stock: true, list_price: "100.0000",
  purchase_cost: "62.0000",
};
const AD9 = { ...BC3030, id: "p-9", part_number: "AD-9", name: "Air dryer cartridge", qty_on_hand: "20.0000",
              low_stock: false, list_price: "50.0000" };

const PRICES = [
  { customer_id: "c-58", customer_name: "Ridgeway Haulage", last_price: "85.0000", list_price: "100.0000",
    diff_from_list_pct: "-15.00", last_sold_on: "2026-11-28", doc_number: "INV-2041", times_bought: 8 },
  { customer_id: "c-61", customer_name: "Maple Freight", last_price: "92.0000", list_price: "100.0000",
    diff_from_list_pct: "-8.00", last_sold_on: "2026-11-12", doc_number: "INV-2016", times_bought: 3 },
];

const WEEK = Array.from({ length: 30 }, (_, i) => ({
  day: new Date(Date.UTC(2026, 10, 7 + i)).toISOString().slice(0, 10),
  money_in: String(3000 + ((i * 37) % 11) * 200), money_out: "900.00", expenses: "200.00",
  sales: String(2000 + ((i * 53) % 13) * 150),
}));

const DASHBOARD = {
  day: "2026-12-06",
  synced_up_to: new Date().toISOString(),
  today: { money_in: "4820.00", money_out: "1265.00", expenses: "310.00", average_in: "4300.00", change_in_pct: "12",
           last_7_days: WEEK.slice(-7) },
  bills: { total: "9410.00", count: 3, overdue_total: "2150.00", overdue_count: 1,
           bills: [{ id: "b1", vendor: "Fleetline Supply", due_date: "2026-12-04", balance: "2150.00", days_overdue: 2 },
                   { id: "b2", vendor: "Northern Axle Co.", due_date: "2026-12-08", balance: "3880.00", days_overdue: -2 }] },
  revenue: { this_month: "68900.00", last_month_to_date: "63800.00", change_pct: "8" },
  low_stock: [{ id: "p-11", part_number: "BC-3030", name: "Brake chamber 30/30", qty_on_hand: "2.0000" }],
  top_customers: [{ customer_id: "c-58", customer_name: "Ridgeway Haulage", sales: "9420.00" }],
};

export interface FakeState {
  signedIn: boolean;
  mfaRequired: boolean;
}

const RECEIPT_DOC = {
  id: "d-1",
  filename: "petro-canada-dec04.png",
  file_type: "png",
  size_bytes: 120_000,
  status: "read",
  guess: "expense",
  uploaded_by_name: "Olive Grant",
  created_at: "2026-12-04T12:42:00Z",
  error: null,
  post_status: null as string | null,
};

const RECEIPT_DETAIL = {
  method: "ocr",
  pages: 1,
  read_at: "2026-12-04T12:42:05Z",
  text: "PETRO-CANADA\nDIESEL 148.2L 238.60\nHST 13% 31.02\nTOTAL 269.62",
  table: null,
  table_rows: null,
  notes: [],
  confidence: "high",
  reasons: ["it names your supplier Petro-Canada", "it has a total"],
  hints: {},
};

const REFERENCE = {
  expense_accounts: [{ id: "a-fuel", name: "Fuel", type: "Expense" }],
  payment_accounts: [{ id: "a-visa", name: "Visa", type: "Credit Card" }],
  income_accounts: [],
  cogs_accounts: [],
  asset_accounts: [],
  tax_codes: [{ id: "t-hst", name: "HST ON" }],
  vendors: [{ id: "v-petro", name: "Petro-Canada" }],
};

const FIRST_DRAFT = {
  draft: {
    kind: "expense",
    date: "2026-12-04",
    doc_number: "",
    memo: "",
    tax_inclusive: true,
    total: "269.62",
    vendor: { id: "v-petro", name: "Petro-Canada", create: false },
    payment_type: "CreditCard",
    payment_account_id: "a-visa",
    lines: [{ description: "Diesel, 148.2 L", account_id: "a-fuel", amount: "269.62", tax_code_id: "t-hst" }],
  },
  problems: [],
  warnings: ["The category was guessed from earlier Petro-Canada expenses."],
  post_status: null,
  qbo_type: null,
  qbo_ids: null,
  posted_at: null,
  post_error: null,
};

// A 1×1 white PNG.
const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=";

export async function fakeServer(page: Page, state: FakeState = { signedIn: true, mfaRequired: false }) {
  const documents = [{ ...RECEIPT_DOC }];
  let draft: Record<string, unknown> = structuredClone(FIRST_DRAFT);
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
    if (path === "/api/dashboard") return fulfil(route, DASHBOARD);
    if (path === "/api/money/daily") return fulfil(route, WEEK);
    if (path === "/api/money/revenue") {
      return fulfil(route, { months: [{ month: "2026-11-01", revenue: "63800.00" }, { month: "2026-12-01", revenue: "68900.00" }] });
    }
    if (path === "/api/parts") {
      const q = (url.searchParams.get("q") ?? "").toLowerCase().replace(/[^a-z0-9]/g, "");
      const parts = [AD9, BC3030].filter((p) => p.part_number.toLowerCase().replace(/[^a-z0-9]/g, "").includes(q));
      return fulfil(route, { parts, total: parts.length });
    }
    if (path === "/api/parts/p-11") {
      return fulfil(route, { ...BC3030, last_bought: { txn_date: "2026-11-18", vendor: "Fleetline Supply", qty: "10.0000",
                                                       unit_cost: "62.0000" },
                             customer_prices: { customers: 2, lowest: "85.0000", highest: "92.0000" } });
    }
    if (path === "/api/parts/p-11/prices") {
      const who = (url.searchParams.get("customer") ?? "").toLowerCase();
      const rows = PRICES.filter((p) => p.customer_name.toLowerCase().includes(who));
      return fulfil(route, rows.slice(0, Number(url.searchParams.get("limit") ?? 50)));
    }
    if (path === "/api/integrations/quickbooks") {
      return fulfil(route, { status: "connected", company_name: "Sandbox Trucks Ltd", environment: "sandbox",
                             connected_at: "2026-12-05T15:00:00Z", data_deleted_after: null });
    }
    if (path === "/api/company") {
      return fulfil(route, { name: "Acme Truck Parts", slug: "acme", home_currency: "CAD", timezone: "America/Toronto" });
    }
    if (path === "/api/users") {
      return fulfil(route, [{ id: "u1", email: OWNER.email, full_name: OWNER.full_name, role: "owner", is_active: true,
                              totp_enabled: true, last_login_at: new Date().toISOString() }]);
    }
    if (path === "/api/ai/settings") {
      return fulfil(route, { enabled: false, provider: "anthropic", model: "claude-sonnet-5-5", key_source: "platform",
                             own_key_provider: null, own_key_hint: null, monthly_limit_usd: "25.00", consented_at: null,
                             usage_this_month: { calls: 0, cost_usd: "0", platform_cost_usd: "0" } });
    }
    if (path === "/api/ai/models") {
      return fulfil(route, [{ id: "anthropic", name: "Anthropic Claude", platform_key: true,
                              models: [{ id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", input_per_million: "2.00",
                                         output_per_million: "10.00" }] }]);
    }
    if (path === "/api/ai/ask" && method === "POST") {
      return fulfil(route, {
        route: "data",
        answer: "Two customers owe you $8,400 in total. Ridgeway Haulage owes the most.",
        sql: "SELECT customer, balance FROM ai.open_invoices",
        table: { columns: ["customer", "balance"], rows: [["Ridgeway Haulage", "6120.00"], ["Maple Freight", "2280.00"]], truncated: false },
      });
    }
    if (path === "/api/documents" && method === "POST") {
      documents.unshift({ ...RECEIPT_DOC, id: "d-2", filename: decodeURIComponent(route.request().headers()["x-file-name"] ?? "upload"),
                          status: "read", guess: "bill", file_type: "csv" });
      return fulfil(route, { id: "d-2", status: "received", duplicate: false }, 201);
    }
    if (path === "/api/documents") return fulfil(route, documents);
    if (path === "/api/documents/reference") return fulfil(route, REFERENCE);
    if (path === "/api/documents/d-1/draft" && method === "PUT") {
      draft = { ...draft, draft: route.request().postDataJSON() };
      return fulfil(route, draft);
    }
    if (path === "/api/documents/d-1/draft") return fulfil(route, draft);
    if (path === "/api/documents/d-1/post" && method === "POST") {
      draft = { ...draft, post_status: "posted", qbo_type: "Purchase", qbo_ids: ["301"], posted_at: new Date().toISOString() };
      documents[documents.length - 1] = { ...RECEIPT_DOC, post_status: "posted" };
      return fulfil(route, draft);
    }
    if (path === "/api/documents/d-1/file") {
      return route.fulfill({ status: 200, contentType: "image/png", body: Buffer.from(PNG, "base64") });
    }
    if (path === "/api/documents/d-1") return fulfil(route, { ...RECEIPT_DOC, ...RECEIPT_DETAIL });
    return fulfil(route, { detail: "Not in the fake server" }, 404);
  });
  return state;
}
