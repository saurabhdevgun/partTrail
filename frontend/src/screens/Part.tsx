/** One part: stock, prices, where it was last bought, and what each customer last paid. */
import { useState } from "preact/hooks";
import { NewEntryButton } from "../components/NewEntry";
import { PageTitle, Shell } from "../components/Shell";
import { Card, Empty, Icon, INPUT, Loading, Notice, Pill } from "../components/ui";
import { query } from "../lib/api";
import { useSession } from "../lib/auth";
import { day, money, percent, qty } from "../lib/format";
import { useApi, useDebounced } from "../lib/hooks";
import { Link } from "../lib/router";
import type { PartRow } from "./Parts";

interface PartDetail extends PartRow {
  last_bought: { txn_date: string; vendor: string | null; qty: string | null; unit_cost: string | null } | null;
  customer_prices: { customers: number; lowest: string | null; highest: string | null } | null;
  /** Owners and managers: what each one cost on average over 12 months, by quantity. */
  average_cost?: string | null;
  average_cost_purchases?: number | null;
}

interface CustomerPrice {
  customer_id: string;
  customer_name: string | null;
  last_price: string | null;
  list_price: string | null;
  diff_from_list_pct: string | null;
  last_sold_on: string;
  doc_number: string | null;
  times_bought: number;
}

const TYPES: Record<string, string> = {
  inventory: "Stocked part",
  non_inventory: "Not stocked",
  service: "Service",
  other: "Other",
};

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

function diffPill(price: CustomerPrice) {
  if (price.diff_from_list_pct === null) return <span class="text-muted">—</span>;
  const diff = Number(price.diff_from_list_pct);
  if (Math.round(diff) === 0) return <Pill>List</Pill>;
  return <Pill tone={diff < 0 ? "warn" : "neutral"}>{percent(price.diff_from_list_pct)}</Pill>;
}

function PriceCheck({ part }: { part: PartDetail }) {
  const [who, setWho] = useState("");
  const typed = useDebounced(who.trim(), 250);
  const { data, loading } = useApi<CustomerPrice[]>(
    typed ? `/api/parts/${part.id}/prices${query({ customer: typed, limit: 1 })}` : null,
  );
  const found = typed && data ? data[0] : undefined;
  return (
    <Card class="p-5 flex flex-col gap-3 flex-[2_1_300px] bg-[#fffbeb]! border-[#fde68a]!" label="Price check">
      <h2 class="text-[17px] font-semibold text-[#78350f]">What did I charge…</h2>
      <label for="price-check" class="sr-only">Customer name</label>
      <div class="relative">
        <span class="absolute left-3.5 top-1/2 -translate-y-1/2 text-warn">
          <Icon name="search" size={18} />
        </span>
        <input
          id="price-check"
          type="search"
          placeholder="Customer name"
          class={`${INPUT} pl-10 border-[#fcd34d]!`}
          value={who}
          onInput={(e) => setWho((e.target as HTMLInputElement).value)}
        />
      </div>
      <div aria-live="polite">
        {!typed && <p class="text-sm text-[#78350f]">Type a customer to see the last price they paid.</p>}
        {typed && loading && !found && <p class="text-sm text-[#78350f]">Looking…</p>}
        {typed && !loading && !found && (
          <p class="text-sm text-[#78350f]">No customer matching “{typed}” has bought {part.part_number}.</p>
        )}
        {found && (
          <div class="flex flex-col gap-1">
            <p class="text-sm text-[#78350f] font-semibold">{found.customer_name}</p>
            <p class="font-display text-[40px] font-bold text-warn leading-none">{money(found.last_price)}</p>
            <p class="text-sm text-[#78350f]">
              {found.diff_from_list_pct !== null && Math.round(Number(found.diff_from_list_pct)) !== 0
                ? `${percent(found.diff_from_list_pct)} vs list`
                : "List price"}{" "}
              · {day(found.last_sold_on)}
              {found.doc_number ? ` · ${found.doc_number}` : ""}
            </p>
            <Link
              href={`/customers/${found.customer_id}${query({ part: part.part_number })}`}
              class="text-sm font-semibold text-warn"
            >
              Every invoice with {part.part_number} for them →
            </Link>
          </div>
        )}
      </div>
    </Card>
  );
}

function PricesByCustomer({ part }: { part: PartDetail }) {
  const [filter, setFilter] = useState("");
  const typed = useDebounced(filter.trim(), 250);
  const { data, error, loading } = useApi<CustomerPrice[]>(
    `/api/parts/${part.id}/prices${query({ customer: typed, limit: 100 })}`,
  );
  const range = part.customer_prices;
  return (
    <Card class="overflow-hidden" label="Prices by customer">
      <div class="p-4 flex flex-wrap gap-3 justify-between items-center border-b border-line">
        <div>
          <h2 class="text-[17px] font-semibold">Prices by customer</h2>
          {range && range.customers > 0 && (
            <p class="text-sm text-muted">
              {range.lowest === range.highest
                ? `${money(range.lowest)} for everyone`
                : `From ${money(range.lowest)} to ${money(range.highest)}`}{" "}
              · {range.customers} customer{range.customers === 1 ? "" : "s"}
            </p>
          )}
        </div>
        <label for="price-filter" class="sr-only">Filter customers</label>
        <input
          id="price-filter"
          type="search"
          placeholder="Filter customers"
          class="rounded-xl border border-[#d1d5db] bg-white px-3 min-h-10 text-sm w-full sm:w-56"
          value={filter}
          onInput={(e) => setFilter((e.target as HTMLInputElement).value)}
        />
      </div>
      {error && (
        <div class="p-4">
          <Notice>{error.message}</Notice>
        </div>
      )}
      {!data && loading && <Loading />}
      {data && data.length === 0 && (
        <Empty>{typed ? `No customer matching “${typed}” has bought it.` : "No customer has bought this part yet."}</Empty>
      )}
      {data && data.length > 0 && (
        <div class="overflow-x-auto relative" tabIndex={0} role="region" aria-label="Prices table">
          <table class="w-full text-[15px] min-w-[600px]" aria-busy={loading}>
            <thead>
              <tr class="text-left text-[13px] text-muted bg-[#fafafb] border-b border-line">
                <th class="font-medium px-4 py-3">Customer</th>
                <th class="font-medium px-4 py-3">Last price</th>
                <th class="font-medium px-4 py-3">vs list</th>
                <th class="font-medium px-4 py-3">Last sold</th>
                <th class="font-medium px-4 py-3">Times bought</th>
                <th class="px-4 py-3"><span class="sr-only">Invoices</span></th>
              </tr>
            </thead>
            <tbody>
              {data.map((p) => (
                <tr key={p.customer_id} class="border-b border-[#f0f0f3]">
                  <td class="px-4 py-3 font-semibold">{p.customer_name ?? "—"}</td>
                  <td class="px-4 py-3 font-semibold">{money(p.last_price)}</td>
                  <td class="px-4 py-3">{diffPill(p)}</td>
                  <td class="px-4 py-3">
                    {day(p.last_sold_on)}
                    {p.doc_number && <span class="text-muted"> · {p.doc_number}</span>}
                  </td>
                  <td class="px-4 py-3">{p.times_bought}</td>
                  <td class="px-4 py-3 text-right">
                    <Link
                      href={`/customers/${p.customer_id}${query({ part: part.part_number })}`}
                      class="text-sm no-underline"
                      aria-label={`Invoices with ${part.part_number} for ${p.customer_name ?? "this customer"}`}
                    >
                      Invoices →
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

export function Part({ id }: { id: string }) {
  const { can } = useSession();
  const { data: part, error } = useApi<PartDetail>(`/api/parts/${encodeURIComponent(id)}`);
  if (error) {
    return (
      <Shell section="parts">
        <Link href="/parts" class="text-sm no-underline">‹ Parts</Link>
        <Notice>{error.message}</Notice>
      </Shell>
    );
  }
  if (!part) {
    return (
      <Shell section="parts">
        <Loading />
      </Shell>
    );
  }
  const stocked = part.type === "inventory" && part.qty_on_hand !== null;
  const seesPrices = can("view_prices") && can("view_customers");
  return (
    <Shell section="parts">
      <nav aria-label="Breadcrumb" class="text-sm text-muted">
        <Link href="/parts" class="underline underline-offset-2">Parts</Link> / {part.part_number}
      </nav>
      <div class="flex flex-wrap gap-4">
        <Card class="p-5 flex flex-col gap-4 flex-[3_1_460px] min-w-0" label="Part">
          <div class="flex gap-4 items-center">
            <span aria-hidden="true" class="w-14 h-14 rounded-2xl bg-[#f4f4f6] grid place-items-center shrink-0 text-[#374151]">
              <Icon name="parts" size={28} />
            </span>
            <div class="min-w-0">
              <PageTitle title={part.part_number} />
              <p class="text-muted mt-0.5">
                {[part.name !== part.part_number ? part.name : null, TYPES[part.type] ?? part.type]
                  .filter(Boolean)
                  .join(" · ")}
                {!part.active && " · inactive in QuickBooks"}
              </p>
            </div>
          </div>
          {part.description && <p class="text-[15px]">{part.description}</p>}
          {can("upload_documents") && part.active && (
            <div>
              <NewEntryButton kind="invoice" label="Sell this part" itemId={part.id} />
            </div>
          )}
          <div class="grid gap-3 grid-cols-2 lg:grid-cols-4">
            {stocked && (
              <Stat
                label="In stock"
                value={qty(part.qty_on_hand)}
                detail={part.reorder_point !== null ? `Reorder at ${qty(part.reorder_point)}` : undefined}
                tone={part.low_stock ? (Number(part.qty_on_hand) <= 0 ? "danger" : "warn") : undefined}
              />
            )}
            {part.list_price !== null && <Stat label="List price" value={money(part.list_price)} />}
            {part.purchase_cost !== null && <Stat label="Cost" value={money(part.purchase_cost)} />}
            {part.average_cost != null && (
              <Stat
                label="Average cost"
                value={money(part.average_cost)}
                detail={`Last 12 months · ${part.average_cost_purchases ?? 0} purchase${part.average_cost_purchases === 1 ? "" : "s"}`}
              />
            )}
            {part.last_bought && (
              <Stat
                label="Last bought"
                value={day(part.last_bought.txn_date).replace(/, \d{4}$/, "")}
                detail={[part.last_bought.vendor, part.last_bought.qty ? `${qty(part.last_bought.qty)} units` : null,
                  part.last_bought.unit_cost ? `@ ${money(part.last_bought.unit_cost)}` : null]
                  .filter(Boolean)
                  .join(", ")}
              />
            )}
          </div>
        </Card>
        {seesPrices && <PriceCheck part={part} />}
      </div>
      {seesPrices && <PricesByCustomer part={part} />}
    </Shell>
  );
}
