/** Home: today's money, bills due, revenue, a sales chart, parts running low and the best
 * customers this month. Each panel appears only for roles that may see it. */
import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { AreaChart, Sparkline } from "../components/Chart";
import { NeedsAttention, SnapReceipt } from "../components/NeedsAttention";
import { PageTitle, Shell } from "../components/Shell";
import { Card, Empty, Loading, Notice, Pill, Segments } from "../components/ui";
import { query } from "../lib/api";
import { useSession } from "../lib/auth";
import { day, money, moneyRound, percent, qty } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link } from "../lib/router";

interface DayRow {
  day: string;
  money_in: string;
  money_out: string | null;
  expenses: string | null;
  sales: string;
}

interface Dashboard {
  day: string;
  synced_up_to: string | null;
  today: {
    money_in: string;
    money_out: string | null;
    expenses: string | null;
    average_in: string;
    change_in_pct: string | null;
    last_7_days: DayRow[];
  } | null;
  bills: {
    total: string;
    count: number;
    overdue_total: string;
    overdue_count: number;
    bills: { id: string; vendor: string | null; due_date: string | null; balance: string; days_overdue: number }[];
  } | null;
  revenue: { this_month: string; last_month_to_date: string; change_pct: string | null } | null;
  low_stock: { id: string; part_number: string; name: string; qty_on_hand: string | null }[] | null;
  top_customers: { customer_id: string; customer_name: string; sales: string }[] | null;
  to_review?: number | null;
}

interface Revenue {
  months: { month: string; revenue: string }[];
}

type Period = "7" | "30" | "12m";

const GREETINGS: [number, string][] = [
  [5, "Good evening"],
  [12, "Good morning"],
  [18, "Good afternoon"],
  [24, "Good evening"],
];

export function greeting(hour: number): string {
  return GREETINGS.find(([until]) => hour < until)?.[1] ?? "Hello";
}

function longDay(iso: string): string {
  return new Intl.DateTimeFormat("en-CA", { weekday: "long", month: "long", day: "numeric", timeZone: "UTC" }).format(
    new Date(`${iso}T00:00:00Z`),
  );
}

function shortDay(iso: string): string {
  return new Intl.DateTimeFormat("en-CA", { month: "short", day: "numeric", timeZone: "UTC" }).format(
    new Date(`${iso}T00:00:00Z`),
  );
}

function shortMonth(iso: string): string {
  return new Intl.DateTimeFormat("en-CA", { month: "short", timeZone: "UTC" }).format(new Date(`${iso}T00:00:00Z`));
}

function Tile(props: { label: string; value: string; children?: ComponentChildren; dark?: boolean }) {
  return (
    <div
      class={`rounded-2xl p-4 flex flex-col gap-1 ${props.dark ? "bg-ink text-white" : "bg-white border border-line shadow-[0_1px_2px_rgba(16,24,40,0.05)]"}`}
    >
      <div class={`text-[13px] ${props.dark ? "text-[#d1d5db]" : "text-muted"}`}>{props.label}</div>
      <div class="font-display text-[28px] font-bold leading-tight">{props.value}</div>
      {props.children}
    </div>
  );
}

function SalesChart() {
  const [period, setPeriod] = useState<Period>("30");
  const days = period === "12m" ? null : Number(period);
  const daily = useApi<DayRow[]>(
    days ? `/api/money/daily${query({ from: isoDaysAgo(days - 1), to: isoDaysAgo(0) })}` : null,
  );
  const monthly = useApi<Revenue>(days ? null : "/api/money/revenue?months=12");
  const points = days
    ? (daily.data ?? []).map((d) => ({ label: shortDay(d.day), value: Number(d.sales) }))
    : (monthly.data?.months ?? []).map((m) => ({ label: shortMonth(m.month), value: Number(m.revenue) }));
  const error = days ? daily.error : monthly.error;
  return (
    <Card class="p-5 flex flex-col gap-3 flex-[2_1_460px] min-w-0" label="Sales">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h2 class="text-[17px] font-semibold">Sales</h2>
        <Segments<Period>
          label="Period"
          value={period}
          options={[
            { value: "7", label: "7 days" },
            { value: "30", label: "30 days" },
            { value: "12m", label: "12 months" },
          ]}
          onChange={setPeriod}
        />
      </div>
      {error ? (
        <Notice>{error.message}</Notice>
      ) : points.length === 0 ? (
        <Loading />
      ) : (
        <AreaChart points={points} label="Sales before tax" format={(n) => moneyRound(String(n))} />
      )}
    </Card>
  );
}

/** A date n days before today, on the device's calendar (the server's "today" may differ by
 * a few hours near midnight; a day's difference in a chart's range is harmless). */
export function isoDaysAgo(n: number, from: Date = new Date()): string {
  const d = new Date(from.getFullYear(), from.getMonth(), from.getDate() - n);
  const month = String(d.getMonth() + 1).padStart(2, "0");
  const date = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${month}-${date}`;
}

export function Home() {
  const { me, can } = useSession();
  const { data, error } = useApi<Dashboard>("/api/dashboard");
  const first = me.full_name.split(/\s+/)[0];

  return (
    <Shell section="home">
      <PageTitle
        title={`${greeting(new Date().getHours())}, ${first}`}
        detail={data ? `${longDay(data.day)} · here's your shop today` : " "}
      />
      {error && <Notice>{error.message}</Notice>}
      {!data && !error && <Loading />}
      {data && (
        <>
          {can("upload_documents") && <SnapReceipt />}
          <NeedsAttention data={{ bills: data.bills?.bills ?? null, low_stock: data.low_stock, to_review: data.to_review ?? null }} />
          {(data.today || data.bills || data.revenue) && (
            <section aria-label="Key numbers" class="grid gap-4 grid-cols-1 sm:grid-cols-2 xl:grid-cols-4">
              {data.today && (
                <Tile label="Money in today" value={moneyRound(data.today.money_in)}>
                  <div class="flex items-end justify-between gap-2">
                    <span class="text-[13px] text-muted">
                      {data.today.change_in_pct !== null
                        ? `${percent(data.today.change_in_pct)} vs daily average`
                        : `Daily average ${moneyRound(data.today.average_in)}`}
                    </span>
                    <Sparkline
                      values={data.today.last_7_days.map((d) => Number(d.money_in))}
                      color="#15803d"
                      label="Money in, last 7 days"
                    />
                  </div>
                </Tile>
              )}
              {data.today && data.today.money_out !== null && (
                <Tile label="Money out today" value={moneyRound(data.today.money_out)}>
                  <div class="flex items-end justify-between gap-2">
                    <span class="text-[13px] text-muted">Expenses {moneyRound(data.today.expenses)}</span>
                    <Sparkline
                      values={data.today.last_7_days.map((d) => Number(d.money_out))}
                      color="#9ca3af"
                      label="Money out, last 7 days"
                    />
                  </div>
                </Tile>
              )}
              {data.bills && (
                <Tile label="Bills due in 7 days" value={moneyRound(data.bills.total)}>
                  <span class="text-[13px]">
                    {data.bills.overdue_count > 0 && <Pill tone="danger">{data.bills.overdue_count} overdue</Pill>}{" "}
                    <span class="text-muted">
                      {data.bills.count} bill{data.bills.count === 1 ? "" : "s"}
                    </span>
                  </span>
                </Tile>
              )}
              {data.revenue && (
                <Tile dark label={`Revenue, ${new Intl.DateTimeFormat("en-CA", { month: "long", timeZone: "UTC" }).format(new Date(`${data.day}T00:00:00Z`))}`} value={moneyRound(data.revenue.this_month)}>
                  <span class="text-[13px] text-[#86efac] font-semibold">
                    {data.revenue.change_pct !== null
                      ? `${percent(data.revenue.change_pct)} on last month so far`
                      : "First month with sales"}
                  </span>
                </Tile>
              )}
            </section>
          )}

          <div class="flex flex-wrap gap-4">
            {can("view_money") && <SalesChart />}
            {data.bills && (
              <Card class="p-5 flex flex-col gap-1 flex-[1_1_280px] min-w-0" label="Bills due">
                <h2 class="text-[17px] font-semibold mb-2">Bills due</h2>
                {data.bills.bills.length === 0 && <Empty>Nothing due this week.</Empty>}
                <ul class="divide-y divide-[#f0f0f3]">
                  {data.bills.bills.map((b) => (
                    <li key={b.id} class="flex justify-between items-center gap-3 py-2.5">
                      <span class="min-w-0">
                        <span class="block truncate">{b.vendor ?? "Unknown vendor"}</span>
                        <span class={`text-[13px] ${b.days_overdue > 0 ? "text-danger" : "text-muted"}`}>
                          {b.days_overdue > 0
                            ? `Overdue ${b.days_overdue} day${b.days_overdue === 1 ? "" : "s"}`
                            : b.days_overdue === 0
                              ? "Due today"
                              : `Due ${day(b.due_date)}`}
                        </span>
                      </span>
                      <strong>{money(b.balance)}</strong>
                    </li>
                  ))}
                </ul>
              </Card>
            )}
          </div>

          <div class="flex flex-wrap gap-4">
            {data.low_stock && (
              <Card class="p-5 flex-[1_1_320px] min-w-0" label="Running low">
                <h2 class="text-[17px] font-semibold mb-2">Running low</h2>
                {data.low_stock.length === 0 && <Empty>Nothing is below its reorder point.</Empty>}
                <ul class="divide-y divide-[#f0f0f3]">
                  {data.low_stock.map((p) => (
                    <li key={p.id}>
                      <Link href={`/parts/${p.id}`} class="flex justify-between items-center gap-3 py-2.5 text-ink no-underline">
                        <span class="min-w-0 truncate">
                          <strong>{p.part_number}</strong> <span class="text-muted">{p.name}</span>
                        </span>
                        <Pill tone={Number(p.qty_on_hand) <= 2 ? "danger" : "warn"}>{qty(p.qty_on_hand)} left</Pill>
                      </Link>
                    </li>
                  ))}
                </ul>
              </Card>
            )}
            {data.top_customers && (
              <Card class="p-5 flex-[1_1_320px] min-w-0" label="Top customers this month">
                <div class="flex items-baseline justify-between mb-2">
                  <h2 class="text-[17px] font-semibold">Top customers this month</h2>
                  <Link href="/customers" class="text-sm no-underline">All customers</Link>
                </div>
                {data.top_customers.length === 0 && <Empty>No sales yet this month.</Empty>}
                <ul class="divide-y divide-[#f0f0f3]">
                  {data.top_customers.map((c) => (
                    <li key={c.customer_id}>
                      <Link href={`/customers/${c.customer_id}`} class="flex justify-between gap-3 py-2.5 text-ink no-underline">
                        <span class="truncate">{c.customer_name}</span>
                        <strong>{money(c.sales)}</strong>
                      </Link>
                    </li>
                  ))}
                </ul>
              </Card>
            )}
          </div>
        </>
      )}
    </Shell>
  );
}
