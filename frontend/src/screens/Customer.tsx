/** One customer: who they are, what they owe, and their invoices, which can be narrowed to the
 * ones with a given part number (typed any way: BC-3030, bc3030, bc 3030). */
import { useEffect, useState } from "preact/hooks";
import { CustomerParts, CustomerPayments } from "../components/CustomerTabs";
import { NewEntryButton } from "../components/NewEntry";
import { PageTitle, Shell } from "../components/Shell";
import { Card, Empty, Icon, Loading, Notice, Pager, Pill, Segments } from "../components/ui";
import { query } from "../lib/api";
import { type Permission, useSession } from "../lib/auth";
import { day, initials, money, percent, qty } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link, navigate, useLocation, withParams } from "../lib/router";
import type { CustomerRow } from "./Customers";

interface CustomerDetail extends CustomerRow {
  overdue_30: string | null;
  invoices_this_year: number | null;
  average_discount_pct: string | null;
  parts_bought: number;
}

interface Invoice {
  id: string;
  doc_type: "invoice" | "sales_receipt";
  doc_number: string | null;
  txn_date: string;
  due_date: string | null;
  total: string;
  currency: string;
  status: "paid" | "unpaid" | null;
  balance: string | null;
  overdue: boolean | null;
  matching_lines: { line_num: number; part_number: string; qty: string | null; unit_price: string | null; amount: string }[] | null;
}

interface PartFilter {
  query: string;
  parts: { id: string; part_number: string; name: string }[];
  summary: {
    invoices: number;
    qty: string;
    average_price: string | null;
    last_price: string | null;
    list_price: string | null;
    diff_from_list_pct: string | null;
    last_sold_on: string | null;
    last_doc_number: string | null;
  } | null;
}

interface InvoiceList {
  invoices: Invoice[];
  total: number;
  all_total: number;
  part_filter: PartFilter | null;
}

type Status = "all" | "unpaid" | "paid";
type Period = "all" | "12m" | "year";
const PAGE = 50;

export function periodStart(period: Period, today: Date = new Date()): string | null {
  if (period === "all") return null;
  const start =
    period === "year"
      ? new Date(Date.UTC(today.getFullYear(), 0, 1))
      : new Date(Date.UTC(today.getFullYear() - 1, today.getMonth(), today.getDate()));
  return start.toISOString().slice(0, 10);
}

function Stat(props: { label: string; value: string; detail?: string; tone?: "danger" | "warn" }) {
  const colors =
    props.tone === "danger" ? "bg-danger-soft text-danger" : props.tone === "warn" ? "bg-warn-soft text-warn" : "bg-canvas";
  return (
    <div class={`rounded-xl px-4 py-3 ${colors}`}>
      <div class="text-[13px]">{props.label}</div>
      <div class="font-display text-2xl font-bold">{props.value}</div>
      {props.detail && <div class="text-xs">{props.detail}</div>}
    </div>
  );
}

function PartSummary({ filter }: { filter: PartFilter }) {
  if (filter.parts.length === 0) {
    return <Notice tone="warn">No part is numbered “{filter.query}”. Check the number and try again.</Notice>;
  }
  const s = filter.summary;
  const number = filter.parts[0].part_number;
  if (!s || s.invoices === 0 || s.last_price === null) {
    return <Notice tone="accent">This customer hasn't bought {number}.</Notice>;
  }
  return (
    <div class="rounded-xl bg-[#fffbeb] border border-[#fde68a] px-4 py-3.5 flex flex-wrap gap-x-8 gap-y-2 items-center text-[#78350f]">
      <div>
        <div class="text-[13px] text-warn">Last price for {number}</div>
        <div class="font-display text-[28px] font-bold text-warn leading-tight">{money(s.last_price)}</div>
      </div>
      <div class="text-sm leading-relaxed">
        {s.diff_from_list_pct !== null && Number(s.diff_from_list_pct) !== 0
          ? `${percent(s.diff_from_list_pct)} vs list (${money(s.list_price)})`
          : `List price ${money(s.list_price)}`}
        {" · "}
        {day(s.last_sold_on)}
        {s.last_doc_number ? `, ${s.last_doc_number}` : ""}
        <br />
        Bought {qty(s.qty)} on {s.invoices} invoice{s.invoices === 1 ? "" : "s"}
        {s.average_price ? ` · average ${money(s.average_price)}` : ""}
      </div>
    </div>
  );
}

function statusPill(invoice: Invoice) {
  if (invoice.status === null) return null;
  if (invoice.status === "paid") return <Pill tone="ok">Paid</Pill>;
  return <Pill tone="danger">{invoice.overdue ? "Overdue" : "Unpaid"}</Pill>;
}

type Tab = "invoices" | "special" | "parts" | "payments";
const TABS: { id: Tab; label: string; needs: Permission; count: (c: CustomerDetail) => number | null }[] = [
  { id: "invoices", label: "Invoices", needs: "view_prices", count: () => null },
  { id: "special", label: "Special prices", needs: "view_prices", count: (c) => c.special_prices },
  { id: "parts", label: "Parts bought", needs: "view_prices", count: (c) => c.parts_bought },
  { id: "payments", label: "Payments", needs: "view_money", count: () => null },
];

export function Customer({ id }: { id: string }) {
  const location = useLocation();
  const { can } = useSession();
  const part = location.params.get("part") ?? "";
  const status = (["unpaid", "paid"].find((s) => s === location.params.get("status")) ?? "all") as Status;
  const period = (["12m", "year"].find((p) => p === location.params.get("period")) ?? "all") as Period;
  const offset = Math.max(0, Number(location.params.get("offset")) || 0);
  const tabs = TABS.filter((t) => can(t.needs));
  const tab = tabs.find((t) => t.id === location.params.get("tab"))?.id ?? "invoices";
  const [partText, setPartText] = useState(part);
  useEffect(() => setPartText(part), [part]);

  const customer = useApi<CustomerDetail>(`/api/customers/${encodeURIComponent(id)}`);
  const invoices = useApi<InvoiceList>(
    can("view_prices") && tab === "invoices"
      ? `/api/customers/${encodeURIComponent(id)}/invoices${query({
          part,
          status: status === "all" ? null : status,
          from: periodStart(period),
          limit: PAGE,
          offset,
        })}`
      : null,
  );

  const applyPart = (event: Event) => {
    event.preventDefault();
    navigate(withParams(location, { part: partText.trim() || null, offset: null }));
  };
  const set = (changes: Record<string, string | null>) =>
    navigate(withParams(location, { ...changes, offset: null }));

  const c = customer.data;
  if (customer.error) {
    return (
      <Shell section="customers">
        <Link href="/customers" class="text-sm no-underline text-accent">‹ Customers</Link>
        <Notice>{customer.error.message}</Notice>
      </Shell>
    );
  }
  if (!c) {
    return (
      <Shell section="customers">
        <Loading />
      </Shell>
    );
  }
  const place = [c.city, c.region].filter(Boolean).join(", ");
  const contact = [place, c.phone, c.email].filter(Boolean).join(" · ");
  const list = invoices.data;

  return (
    <Shell section="customers">
      <nav aria-label="Breadcrumb" class="text-sm text-muted">
        <Link href="/customers" class="text-accent underline underline-offset-2">Customers</Link> / {c.display_name}
      </nav>
      <Card class="p-5 flex flex-wrap gap-6 items-center" label="Customer">
        <div class="flex gap-4 items-center flex-[1_1_320px] min-w-0">
          <span aria-hidden="true" class="w-14 h-14 rounded-2xl bg-accent-soft text-accent font-bold text-lg grid place-items-center shrink-0">
            {initials(c.display_name)}
          </span>
          <div class="min-w-0">
            <PageTitle title={c.display_name} />
            <p class="text-sm text-muted mt-1 break-words">
              {contact || "No contact details"}
              {!c.active && <> · <Pill>Inactive in QuickBooks</Pill></>}
            </p>
            <div class="mt-3 flex flex-wrap gap-2 empty:hidden">
              {c.phone && (
                <a
                  href={`tel:${c.phone.replace(/[^\d+]/g, "")}`}
                  class="lg:hidden inline-flex items-center gap-2 rounded-xl px-4 min-h-11 font-semibold bg-white border border-[#d1d5db] text-ink no-underline"
                >
                  Call
                </a>
              )}
              {can("upload_documents") && c.active && <NewEntryButton kind="invoice" customerId={c.id} />}
            </div>
          </div>
        </div>
        <div class="grid grid-cols-1 sm:grid-cols-3 gap-3 flex-[1_1_440px]">
          {c.owes !== null && (
            <Stat
              label="Owes you"
              value={money(c.owes)}
              detail={Number(c.overdue_30) > 0 ? `${money(c.overdue_30)} is 30+ days late` : undefined}
              tone={Number(c.owes) > 0 ? "danger" : undefined}
            />
          )}
          {c.sales_this_year !== null && (
            <Stat
              label="Sales this year"
              value={money(c.sales_this_year)}
              detail={c.invoices_this_year !== null ? `${c.invoices_this_year} invoices` : undefined}
            />
          )}
          {c.special_prices !== null && (
            <Stat
              label="Special prices"
              value={`${c.special_prices} part${c.special_prices === 1 ? "" : "s"}`}
              detail={c.average_discount_pct ? `average ${percent(c.average_discount_pct)} vs list` : undefined}
              tone={c.special_prices > 0 ? "warn" : undefined}
            />
          )}
        </div>
      </Card>

      {tabs.length > 1 && (
        <div role="tablist" aria-label="About this customer" class="flex flex-wrap gap-1 border-b border-line">
          {tabs.map((t) => {
            const count = t.count(c);
            return (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={tab === t.id}
                onClick={() => navigate(withParams(location, { tab: t.id === "invoices" ? null : t.id, offset: null }))}
                class={`px-4 min-h-11 -mb-px border-b-2 font-semibold text-[15px] ${tab === t.id ? "border-ink text-ink" : "border-transparent text-muted hover:text-ink"}`}
              >
                {t.label}
                {count !== null && <span class="ml-1.5 text-sm font-normal text-muted">{count}</span>}
              </button>
            );
          })}
        </div>
      )}
      {tab === "special" && <CustomerParts customerId={c.id} special />}
      {tab === "parts" && <CustomerParts customerId={c.id} special={false} />}
      {tab === "payments" && <CustomerPayments customerId={c.id} />}

      {can("view_prices") && tab === "invoices" && (
        <Card class="overflow-hidden" label="Invoices">
          <div class="px-4 pt-4 flex items-baseline justify-between">
            <h2 class="text-[17px] font-semibold">Invoices</h2>
            {list && <span class="text-sm text-muted">{list.all_total} in total</span>}
          </div>
          <div class="p-4 flex flex-wrap gap-3 items-center">
            <form role="search" onSubmit={applyPart} class="flex-[1_1_320px] flex items-center gap-2 border-2 border-accent rounded-xl pl-3 pr-1 min-h-12 bg-white">
              <Icon name="parts" size={18} class="text-accent" />
              <label for="part-filter" class="sr-only">Show only invoices with this part number</label>
              <input
                id="part-filter"
                type="search"
                placeholder="Filter by part number, e.g. BC-3030"
                class="flex-1 min-w-0 bg-transparent text-base outline-none"
                value={partText}
                onInput={(e) => setPartText((e.target as HTMLInputElement).value)}
                autocomplete="off"
              />
              {part ? (
                <button
                  type="button"
                  aria-label={`Remove part filter ${part}`}
                  onClick={() => set({ part: null })}
                  class="w-10 h-10 grid place-items-center rounded-lg text-accent hover:bg-accent-soft"
                >
                  <Icon name="close" size={16} />
                </button>
              ) : (
                <button type="submit" class="rounded-lg px-3 min-h-10 text-sm font-semibold text-accent hover:bg-accent-soft">
                  Show
                </button>
              )}
            </form>
            <label for="period" class="sr-only">Dates</label>
            <select
              id="period"
              value={period}
              onChange={(e) => set({ period: (e.target as HTMLSelectElement).value === "all" ? null : (e.target as HTMLSelectElement).value })}
              class="rounded-xl border border-[#d1d5db] bg-white px-3 min-h-11 text-sm"
            >
              <option value="all">All time</option>
              <option value="12m">Last 12 months</option>
              <option value="year">This year</option>
            </select>
            {can("view_money") && (
              <Segments<Status>
                label="Paid or not"
                value={status}
                options={[
                  { value: "all", label: "All" },
                  { value: "unpaid", label: "Unpaid" },
                  { value: "paid", label: "Paid" },
                ]}
                onChange={(next) => set({ status: next === "all" ? null : next })}
              />
            )}
          </div>

          {list?.part_filter && (
            <div class="px-4 pb-4">
              <PartSummary filter={list.part_filter} />
            </div>
          )}
          {invoices.error && (
            <div class="px-4 pb-4">
              <Notice>{invoices.error.message}</Notice>
            </div>
          )}
          {!list && invoices.loading && <Loading />}
          {list && list.invoices.length === 0 && (list.part_filter === null || list.part_filter.parts.length > 0) && (
            <Empty>No invoices match.</Empty>
          )}
          {list && list.invoices.length > 0 && (
            <div class="overflow-x-auto" aria-busy={invoices.loading} tabIndex={0} role="region" aria-label="Invoices table">
              <table class="w-full text-[15px] min-w-[640px]">
                <thead>
                  <tr class="text-left text-[13px] text-muted bg-[#fafafb] border-y border-line">
                    <th class="font-medium px-4 py-3">Invoice</th>
                    <th class="font-medium px-4 py-3">Date</th>
                    {can("view_money") && <th class="font-medium px-4 py-3">Status</th>}
                    {part && <th class="font-medium px-4 py-3">{list.part_filter?.parts[0]?.part_number ?? part} on this invoice</th>}
                    <th class="font-medium px-4 py-3 text-right">Total</th>
                  </tr>
                </thead>
                <tbody>
                  {list.invoices.map((inv) => (
                    <tr key={inv.id} class="border-b border-[#f0f0f3]">
                      <td class="px-4 py-3 font-semibold">
                        {inv.doc_number ?? "—"}
                        {inv.doc_type === "sales_receipt" && <span class="ml-2 text-xs text-muted font-normal">Receipt</span>}
                      </td>
                      <td class="px-4 py-3">{day(inv.txn_date)}</td>
                      {can("view_money") && <td class="px-4 py-3">{statusPill(inv)}</td>}
                      {part && (
                        <td class="px-4 py-3">
                          {(inv.matching_lines ?? []).map((l) => (
                            <span key={l.line_num} class="block">
                              {qty(l.qty)} × <strong>{money(l.unit_price)}</strong>
                            </span>
                          ))}
                        </td>
                      )}
                      <td class="px-4 py-3 text-right font-semibold">{money(inv.total, inv.currency)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {list && (
            <div class="flex flex-wrap items-center justify-between gap-2 px-4 py-3 text-sm text-muted">
              <span>
                {part
                  ? `${list.total} of ${list.all_total} invoices include ${list.part_filter?.parts[0]?.part_number ?? part}`
                  : `${list.total} invoice${list.total === 1 ? "" : "s"}`}
              </span>
              {part && (
                <button type="button" class="text-accent font-semibold" onClick={() => set({ part: null })}>
                  Clear part filter
                </button>
              )}
            </div>
          )}
          {list && (
            <Pager offset={offset} limit={PAGE} total={list.total} onChange={(next) => navigate(withParams(location, { offset: next ? String(next) : null }))} />
          )}
        </Card>
      )}
    </Shell>
  );
}
