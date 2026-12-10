/** A customer's page beyond invoices: the parts they buy (with their special prices) and the
 * payments they made. Each tab loads its own page of rows from the server. */
import { query } from "../lib/api";
import { day, money, qty } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link, navigate, useLocation, withParams } from "../lib/router";
import { Card, Empty, Loading, Notice, Pager, Pill } from "./ui";

export const TAB_PAGE = 25;

export interface CustomerPart {
  id: string;
  part_number: string;
  name: string;
  invoices: number;
  qty: string;
  last_price: string | null;
  list_price: string | null;
  diff_from_list_pct: string | null;
  last_sold_on: string;
  last_doc_number: string | null;
  last_document_id: string;
}

interface PartsList {
  parts: CustomerPart[];
  total: number;
}

interface Payment {
  id: string;
  txn_date: string;
  total: string;
  currency: string;
  method: string | null;
}

interface PaymentsList {
  payments: Payment[];
  total: number;
}

function vsList(pct: string | null): { label: string; tone?: "ok" | "warn" } {
  const n = Number(pct);
  if (pct === null || !Number.isFinite(n)) return { label: "—" };
  if (n === 0) return { label: "List" };
  return { label: `${n > 0 ? "+" : "−"}${Math.abs(n).toFixed(n % 1 === 0 ? 0 : 1)}%`, tone: n < 0 ? "ok" : "warn" };
}

/** Parts bought; with `special`, only those last sold below the list price. */
export function CustomerParts({ customerId, special }: { customerId: string; special: boolean }) {
  const location = useLocation();
  const offset = Math.max(0, Number(location.params.get("offset")) || 0);
  const parts = useApi<PartsList>(
    `/api/customers/${encodeURIComponent(customerId)}/parts${query({ special: special ? "true" : null, limit: TAB_PAGE, offset })}`,
  );
  const label = special ? "Special prices" : "Parts bought";
  const list = parts.data;
  return (
    <Card class="overflow-hidden" label={label}>
      <div class="px-4 pt-4 pb-3 flex items-baseline justify-between gap-3">
        <h2 class="text-[17px] font-semibold">{label}</h2>
        {list && (
          <span class="text-sm text-muted">
            {special
              ? `${list.total} part${list.total === 1 ? "" : "s"} last sold below list`
              : `${list.total} part${list.total === 1 ? "" : "s"}`}
          </span>
        )}
      </div>
      {parts.error && (
        <div class="px-4 pb-4">
          <Notice>{parts.error.message}</Notice>
        </div>
      )}
      {!list && parts.loading && <Loading />}
      {list && list.parts.length === 0 && (
        <Empty>{special ? "They pay list prices: no special prices." : "No parts bought yet."}</Empty>
      )}
      {list && list.parts.length > 0 && (
        <div class="overflow-x-auto" aria-busy={parts.loading} tabIndex={0} role="region" aria-label={`${label} table`}>
          <table class="w-full text-[15px] min-w-[680px]">
            <thead>
              <tr class="text-left text-[13px] text-muted bg-[#fafafb] border-y border-line">
                <th class="font-medium px-4 py-3">Part</th>
                <th class="font-medium px-4 py-3 text-right">Last price</th>
                <th class="font-medium px-4 py-3">vs list</th>
                <th class="font-medium px-4 py-3">Last sold</th>
                <th class="font-medium px-4 py-3 text-right">Times bought</th>
                <th class="font-medium px-4 py-3">
                  <span class="sr-only">Invoices</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {list.parts.map((p) => {
                const diff = vsList(p.diff_from_list_pct);
                return (
                  <tr key={p.id} class="border-b border-[#f0f0f3]">
                    <td class="px-4 py-3">
                      <Link href={`/parts/${p.id}`} class="font-semibold">
                        {p.part_number}
                      </Link>
                      {p.name !== p.part_number && <span class="block text-sm text-muted">{p.name}</span>}
                    </td>
                    <td class="px-4 py-3 text-right font-semibold">{p.last_price === null ? "—" : money(p.last_price)}</td>
                    <td class="px-4 py-3">{diff.tone ? <Pill tone={diff.tone}>{diff.label}</Pill> : diff.label}</td>
                    <td class="px-4 py-3">
                      {day(p.last_sold_on)}
                      {p.last_doc_number ? ` · ${p.last_doc_number}` : ""}
                    </td>
                    <td class="px-4 py-3 text-right">
                      {p.invoices} <span class="text-sm text-muted">({qty(p.qty)})</span>
                    </td>
                    <td class="px-4 py-3">
                      <button
                        type="button"
                        class="text-accent font-semibold whitespace-nowrap"
                        onClick={() => navigate(withParams(location, { tab: null, part: p.part_number, offset: null }))}
                      >
                        Invoices →
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {list && (
        <Pager
          offset={offset}
          limit={TAB_PAGE}
          total={list.total}
          onChange={(next) => navigate(withParams(location, { offset: next ? String(next) : null }))}
        />
      )}
    </Card>
  );
}

export function CustomerPayments({ customerId }: { customerId: string }) {
  const location = useLocation();
  const offset = Math.max(0, Number(location.params.get("offset")) || 0);
  const payments = useApi<PaymentsList>(
    `/api/customers/${encodeURIComponent(customerId)}/payments${query({ limit: TAB_PAGE, offset })}`,
  );
  const list = payments.data;
  return (
    <Card class="overflow-hidden" label="Payments">
      <div class="px-4 pt-4 pb-3 flex items-baseline justify-between gap-3">
        <h2 class="text-[17px] font-semibold">Payments</h2>
        {list && <span class="text-sm text-muted">{list.total} in total</span>}
      </div>
      {payments.error && (
        <div class="px-4 pb-4">
          <Notice>{payments.error.message}</Notice>
        </div>
      )}
      {!list && payments.loading && <Loading />}
      {list && list.payments.length === 0 && <Empty>No payments received yet.</Empty>}
      {list && list.payments.length > 0 && (
        <ul class="divide-y divide-[#f0f0f3] border-t border-line" aria-busy={payments.loading}>
          {list.payments.map((p) => (
            <li key={p.id} class="flex items-center justify-between gap-4 px-4 py-3">
              <span>
                {day(p.txn_date)}
                {p.method && <span class="text-sm text-muted"> · {p.method}</span>}
              </span>
              <strong>{money(p.total, p.currency)}</strong>
            </li>
          ))}
        </ul>
      )}
      {list && (
        <Pager
          offset={offset}
          limit={TAB_PAGE}
          total={list.total}
          onChange={(next) => navigate(withParams(location, { offset: next ? String(next) : null }))}
        />
      )}
    </Card>
  );
}
