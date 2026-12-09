/** Parts: search by part number (typed any way) or name, and see what is running low. */
import { useEffect, useState } from "preact/hooks";
import { NewEntryButton } from "../components/NewEntry";
import { PageTitle, Shell } from "../components/Shell";
import { Card, Empty, Icon, INPUT, Loading, Notice, Pager, Pill } from "../components/ui";
import { query } from "../lib/api";
import { useSession } from "../lib/auth";
import { money, qty } from "../lib/format";
import { useApi, useDebounced } from "../lib/hooks";
import { Link, navigate, useLocation, withParams } from "../lib/router";

export interface PartRow {
  id: string;
  part_number: string;
  name: string;
  description: string | null;
  type: string;
  active: boolean;
  qty_on_hand: string | null;
  reorder_point: string | null;
  low_stock: boolean;
  list_price: string | null;
  purchase_cost: string | null;
}

interface PartList {
  parts: PartRow[];
  total: number;
}

const PAGE = 50;

export function StockPill({ part }: { part: PartRow }) {
  if (part.type !== "inventory" || part.qty_on_hand === null) return <span class="text-muted">—</span>;
  if (!part.low_stock) return <span>{qty(part.qty_on_hand)}</span>;
  return <Pill tone={Number(part.qty_on_hand) <= 0 ? "danger" : "warn"}>{qty(part.qty_on_hand)} · low</Pill>;
}

export function Parts() {
  const location = useLocation();
  const { can } = useSession();
  const q = location.params.get("q") ?? "";
  const low = location.params.get("low") === "1";
  const services = location.params.get("services") === "1";
  const offset = Math.max(0, Number(location.params.get("offset")) || 0);
  const [text, setText] = useState(q);
  const typed = useDebounced(text.trim(), 250);

  useEffect(() => {
    if (typed !== q) navigate(withParams(location, { q: typed || null, offset: null }), { replace: true });
  }, [typed]);

  const { data, error, loading } = useApi<PartList>(
    `/api/parts${query({ q, low_stock: low, include_services: services, limit: PAGE, offset })}`,
  );
  const prices = can("view_prices");
  const costs = can("view_costs");

  return (
    <Shell section="parts">
      <PageTitle title="Parts" detail={data ? `${data.total} part${data.total === 1 ? "" : "s"}` : " "}>
        {can("upload_documents") && <NewEntryButton kind="inventory" />}
      </PageTitle>
      <Card class="overflow-hidden" label="Part list">
        <div class="p-4 flex flex-col sm:flex-row gap-3 border-b border-line">
          <label for="part-search" class="sr-only">Search parts by part number or name</label>
          <div class="relative flex-1">
            <span class="absolute left-3.5 top-1/2 -translate-y-1/2 text-muted">
              <Icon name="search" size={18} />
            </span>
            <input
              id="part-search"
              type="search"
              placeholder="Part number or name, e.g. BC-3030 or brake chamber"
              class={`${INPUT} pl-10`}
              value={text}
              onInput={(e) => setText((e.target as HTMLInputElement).value)}
            />
          </div>
          <button
            type="button"
            aria-pressed={low}
            onClick={() => navigate(withParams(location, { low: low ? null : "1", offset: null }))}
            class={`rounded-full px-4 min-h-11 text-sm border whitespace-nowrap ${low ? "bg-ink text-white border-ink" : "bg-white border-[#d1d5db] text-[#374151]"}`}
          >
            Running low only
          </button>
          <button
            type="button"
            aria-pressed={services}
            onClick={() => navigate(withParams(location, { services: services ? null : "1", offset: null }))}
            class={`rounded-full px-4 min-h-11 text-sm border whitespace-nowrap ${services ? "bg-ink text-white border-ink" : "bg-white border-[#d1d5db] text-[#374151]"}`}
          >
            Show services
          </button>
        </div>

        {error && (
          <div class="p-4">
            <Notice>{error.message}</Notice>
          </div>
        )}
        {!data && loading && <Loading />}
        {data && data.parts.length === 0 && (
          <Empty>{q ? `No parts match “${q}”.` : low ? "Nothing is running low." : "No parts here yet."}</Empty>
        )}
        {data && data.parts.length > 0 && (
          <>
            <table class="hidden md:table w-full text-[15px]" aria-busy={loading}>
              <thead>
                <tr class="text-left text-[13px] text-muted bg-[#fafafb] border-b border-line">
                  <th class="font-medium px-4 py-3">Part</th>
                  <th class="font-medium px-4 py-3">In stock</th>
                  {prices && <th class="font-medium px-4 py-3 text-right">List price</th>}
                  {costs && <th class="font-medium px-4 py-3 text-right">Cost</th>}
                </tr>
              </thead>
              <tbody>
                {data.parts.map((p) => (
                  <tr key={p.id} class="border-b border-[#f0f0f3] hover:bg-canvas">
                    <td class="px-4 py-3">
                      <Link href={`/parts/${p.id}`} class="text-ink no-underline">
                        <span class="font-semibold hover:underline">{p.part_number}</span>{" "}
                        <span class="text-muted">{p.name !== p.part_number ? p.name : ""}</span>
                        {p.type === "service" && <span class="ml-2"><Pill>Service</Pill></span>}
                        {!p.active && <span class="ml-2"><Pill>Inactive</Pill></span>}
                      </Link>
                    </td>
                    <td class="px-4 py-3">
                      <StockPill part={p} />
                    </td>
                    {prices && <td class="px-4 py-3 text-right">{money(p.list_price)}</td>}
                    {costs && <td class="px-4 py-3 text-right text-muted">{money(p.purchase_cost)}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
            <ul class="md:hidden divide-y divide-[#f0f0f3]" aria-busy={loading}>
              {data.parts.map((p) => (
                <li key={p.id}>
                  <Link href={`/parts/${p.id}`} class="flex items-center justify-between gap-3 px-4 py-3 text-ink no-underline">
                    <span class="min-w-0">
                      <span class="font-semibold block">{p.part_number}</span>
                      <span class="text-sm text-muted block truncate">
                        {p.type === "service" ? `Service · ${p.name}` : p.name}
                      </span>
                    </span>
                    <span class="text-right shrink-0">
                      <StockPill part={p} />
                      {prices && <span class="block text-sm text-muted">{money(p.list_price)}</span>}
                    </span>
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
