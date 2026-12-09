/** Customers: search by name, phone, email or city, with quick filters. The search and filter
 * live in the address bar, so a filtered list can be bookmarked or shared. */
import { useEffect, useState } from "preact/hooks";
import { PageTitle, Shell } from "../components/Shell";
import { Card, Empty, Icon, INPUT, Loading, Notice, Pager, Pill } from "../components/ui";
import { query } from "../lib/api";
import { useSession } from "../lib/auth";
import { day, initials, money } from "../lib/format";
import { useApi, useDebounced } from "../lib/hooks";
import { Link, navigate, useLocation, withParams } from "../lib/router";

export interface CustomerRow {
  id: string;
  display_name: string;
  company_name: string | null;
  email: string | null;
  phone: string | null;
  city: string | null;
  region: string | null;
  active: boolean;
  last_purchase: string | null;
  special_prices: number | null;
  owes: string | null;
  sales_this_year: string | null;
}

interface CustomerList {
  customers: CustomerRow[];
  total: number;
  counts: { all: number; owes: number | null; special_prices: number | null; quiet: number };
}

type Filter = "all" | "owes" | "special_prices" | "quiet";
const FILTERS: Filter[] = ["all", "owes", "special_prices", "quiet"];
const CHIP_LABEL: Record<Filter, string> = {
  all: "All",
  owes: "Owe money",
  special_prices: "Have special prices",
  quiet: "Quiet 90+ days",
};
export const PAGE = 50;

function place(c: CustomerRow): string {
  return [c.city, c.region].filter(Boolean).join(", ");
}

export function Customers() {
  const location = useLocation();
  const { can } = useSession();
  const q = location.params.get("q") ?? "";
  const filter = (FILTERS.find((f) => f === location.params.get("filter")) ?? "all") as Filter;
  const offset = Math.max(0, Number(location.params.get("offset")) || 0);
  const [text, setText] = useState(q);
  const typed = useDebounced(text.trim(), 250);

  // Typing updates the address (without a new history entry for each letter).
  useEffect(() => {
    if (typed !== q) navigate(withParams(location, { q: typed || null, offset: null }), { replace: true });
  }, [typed]);

  const path = `/api/customers${query({ q, filter: filter === "all" ? null : filter, limit: PAGE, offset })}`;
  const { data, error, loading } = useApi<CustomerList>(path);
  const showMoney = can("view_money");
  const prices = can("view_prices");

  return (
    <Shell section="customers">
      <PageTitle
        title="Customers"
        detail={data ? `${data.counts.all} customer${data.counts.all === 1 ? "" : "s"}` : " "}
      >
        <a
          href={`/api/customers/export${query({ q, filter: filter === "all" ? null : filter })}`}
          download="customers.csv"
          class="inline-flex items-center gap-2 rounded-xl px-4 min-h-11 font-semibold bg-white border border-[#d1d5db] text-ink no-underline hover:bg-canvas"
        >
          <Icon name="upload" size={18} class="rotate-180" />
          Export list
        </a>
      </PageTitle>
      <Card class="overflow-hidden" label="Customer list">
        <div class="p-4 flex flex-col gap-3 border-b border-line">
          <label for="customer-search" class="sr-only">
            Search customers by name, phone, email or city
          </label>
          <div class="relative">
            <span class="absolute left-3.5 top-1/2 -translate-y-1/2 text-muted">
              <Icon name="search" size={18} />
            </span>
            <input
              id="customer-search"
              type="search"
              placeholder="Search by name, phone, email or city"
              class={`${INPUT} pl-10`}
              value={text}
              onInput={(e) => setText((e.target as HTMLInputElement).value)}
            />
          </div>
          <div role="group" aria-label="Show" class="flex flex-wrap gap-2">
            {FILTERS.map((f) => {
              const count = data?.counts[f];
              if (count === null) return null; // the role can't see this
              const on = f === filter;
              return (
                <button
                  key={f}
                  type="button"
                  aria-pressed={on}
                  onClick={() =>
                    navigate(withParams(location, { filter: f === "all" ? null : f, offset: null }))
                  }
                  class={`rounded-full px-3.5 min-h-9 text-sm border ${on ? "bg-ink text-white border-ink" : "bg-white border-[#d1d5db] text-[#374151]"}`}
                >
                  {CHIP_LABEL[f]}
                  {count !== undefined && <span class="ml-1.5 opacity-75">{count}</span>}
                </button>
              );
            })}
          </div>
        </div>

        {error && (
          <div class="p-4">
            <Notice>{error.message}</Notice>
          </div>
        )}
        {!data && loading && <Loading />}
        {data && data.customers.length === 0 && (
          <Empty>{q ? `No customers match “${q}”.` : "No customers here yet."}</Empty>
        )}

        {data && data.customers.length > 0 && (
          <>
            <table class="hidden md:table w-full text-[15px]" aria-busy={loading}>
              <thead>
                <tr class="text-left text-[13px] text-muted bg-[#fafafb] border-b border-line">
                  <th class="font-medium px-4 py-3">Customer</th>
                  {showMoney && <th class="font-medium px-4 py-3 text-right">Owes you</th>}
                  <th class="font-medium px-4 py-3">Last purchase</th>
                  {prices && <th class="font-medium px-4 py-3">Special prices</th>}
                  {showMoney && <th class="font-medium px-4 py-3 text-right">Sales this year</th>}
                </tr>
              </thead>
              <tbody>
                {data.customers.map((c) => (
                  <tr key={c.id} class="border-b border-[#f0f0f3] hover:bg-canvas">
                    <td class="px-4 py-3">
                      <Link href={`/customers/${c.id}`} class="flex items-center gap-3 text-ink no-underline">
                        <span aria-hidden="true" class="w-9 h-9 rounded-xl bg-accent-soft text-accent text-xs font-bold grid place-items-center shrink-0">
                          {initials(c.display_name)}
                        </span>
                        <span>
                          <span class="font-semibold block hover:underline">{c.display_name}</span>
                          <span class="text-sm text-muted">{place(c) || c.phone || ""}</span>
                        </span>
                      </Link>
                    </td>
                    {showMoney && (
                      <td class={`px-4 py-3 text-right font-semibold ${Number(c.owes) > 0 ? "text-danger" : "text-muted"}`}>
                        {Number(c.owes) > 0 ? money(c.owes) : "—"}
                      </td>
                    )}
                    <td class="px-4 py-3">{c.last_purchase ? day(c.last_purchase) : <span class="text-muted">Never</span>}</td>
                    {prices && (
                      <td class="px-4 py-3">
                        {c.special_prices ? <Pill tone="warn">{c.special_prices} parts</Pill> : <span class="text-muted">—</span>}
                      </td>
                    )}
                    {showMoney && <td class="px-4 py-3 text-right">{money(c.sales_this_year)}</td>}
                  </tr>
                ))}
              </tbody>
            </table>

            <ul class="md:hidden divide-y divide-[#f0f0f3]" aria-busy={loading}>
              {data.customers.map((c) => (
                <li key={c.id}>
                  <Link href={`/customers/${c.id}`} class="flex items-center justify-between gap-3 px-4 py-3 text-ink no-underline">
                    <span class="min-w-0">
                      <span class="font-semibold block truncate">{c.display_name}</span>
                      <span class="text-sm text-muted">
                        {c.last_purchase ? `Last bought ${day(c.last_purchase)}` : "No purchases yet"}
                      </span>
                    </span>
                    {showMoney && Number(c.owes) > 0 && (
                      <span class="text-danger font-semibold shrink-0">{money(c.owes)}</span>
                    )}
                  </Link>
                </li>
              ))}
            </ul>
            <Pager
              offset={offset}
              limit={PAGE}
              total={data.total}
              onChange={(next) => navigate(withParams(location, { offset: next ? String(next) : null }))}
            />
          </>
        )}
      </Card>
    </Shell>
  );
}
