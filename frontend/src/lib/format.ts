/** How numbers and dates read on screen (Canadian English). */

const LOCALE = "en-CA";
const currencies = new Map<string, Intl.NumberFormat>();

function currencyFormat(currency: string, cents: boolean): Intl.NumberFormat {
  const key = `${currency}:${cents}`;
  let format = currencies.get(key);
  if (!format) {
    format = new Intl.NumberFormat(LOCALE, {
      style: "currency",
      currency,
      minimumFractionDigits: cents ? 2 : 0,
      maximumFractionDigits: cents ? 2 : 0,
    });
    currencies.set(key, format);
  }
  return format;
}

/** "$1,240.00"; "—" when the value is hidden or missing. */
export function money(value: string | null | undefined, currency = "CAD"): string {
  if (value === null || value === undefined) return "—";
  return currencyFormat(currency, true).format(Number(value));
}

/** "$4,820": for big numbers on the dashboard. */
export function moneyRound(value: string | null | undefined, currency = "CAD"): string {
  if (value === null || value === undefined) return "—";
  return currencyFormat(currency, false).format(Math.round(Number(value)));
}

const quantities = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 2 });

/** "2" for "2.0000", "1.5" for "1.5000". */
export function qty(value: string | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return quantities.format(Number(value));
}

const days = new Intl.DateTimeFormat(LOCALE, {
  month: "short",
  day: "numeric",
  year: "numeric",
  timeZone: "UTC",
});

/** "Nov 28, 2026" for "2026-11-28" (a calendar date, not a moment in time). */
export function day(value: string | null | undefined): string {
  if (!value) return "—";
  return days.format(new Date(`${value}T00:00:00Z`));
}

/** "−15%" or "+8%" (a real minus sign, which screen readers say as "minus"). */
export function percent(value: string | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const rounded = Math.round(Number(value));
  if (rounded === 0) return "0%";
  return rounded > 0 ? `+${rounded}%` : `−${Math.abs(rounded)}%`;
}

/** "just now", "4 min ago", "3 h ago", "2 days ago". */
export function ago(moment: string | null | undefined, now: number = Date.now()): string {
  if (!moment) return "never";
  const minutes = Math.max(0, Math.floor((now - new Date(moment).getTime()) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const daysAgo = Math.floor(hours / 24);
  return daysAgo === 1 ? "yesterday" : `${daysAgo} days ago`;
}

/** "RH" for "Ridgeway Haulage". */
export function initials(name: string): string {
  const words = name.split(/\s+/).filter((w) => /[A-Za-z0-9]/.test(w));
  return words
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("");
}
