/** The frame around every signed-in screen: sidebar (desktop), top bar with search, and a tab
 * bar along the bottom on phones. Only what the person's role may see is listed. */
import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { type Permission, useSession } from "../lib/auth";
import { ago } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link } from "../lib/router";
import { GlobalSearch } from "./GlobalSearch";
import { Icon, type IconName } from "./ui";

export type Section = "home" | "customers" | "parts" | "ask" | "documents" | "settings";

interface NavItem {
  section: Section;
  label: string;
  short?: string; // on the phone tab bar, where six labels share the width
  href: string;
  icon: IconName;
  needs?: Permission;
}

export const NAV: NavItem[] = [
  { section: "home", label: "Home", href: "/", icon: "home" },
  { section: "customers", label: "Customers", href: "/customers", icon: "customers", needs: "view_customers" },
  { section: "parts", label: "Parts", href: "/parts", icon: "parts", needs: "view_inventory" },
  { section: "ask", label: "Ask PartTrail", short: "Ask", href: "/ask", icon: "ask", needs: "use_assistant" },
  {
    section: "documents",
    label: "Receipts & bills",
    short: "Docs",
    href: "/documents",
    icon: "documents",
    needs: "upload_documents",
  },
  { section: "settings", label: "Settings", href: "/settings", icon: "settings" },
];

interface ImportStatus {
  synced_up_to: string | null;
}

function SyncPill() {
  const { data } = useApi<ImportStatus>("/api/integrations/quickbooks/import");
  // Re-render each minute so "4 min ago" keeps counting; the time itself is read at render.
  const [, setTick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => setTick((n) => n + 1), 60_000);
    return () => clearInterval(timer);
  }, []);
  if (!data) return null;
  const text = data.synced_up_to
    ? `Synced ${ago(data.synced_up_to)}`
    : "Not synced with QuickBooks yet";
  return (
    <span class="hidden md:inline-flex items-center gap-2 text-sm text-[#374151] bg-white border border-line rounded-full px-3 py-1.5 whitespace-nowrap">
      <span
        aria-hidden="true"
        class={`w-2 h-2 rounded-full ${data.synced_up_to ? "bg-[#16a34a]" : "bg-[#9ca3af]"}`}
      />
      {text}
    </span>
  );
}

function UserMenu() {
  const { me, signOut } = useSession();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (box.current && !box.current.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, [open]);
  return (
    <div class="relative" ref={box}>
      <button
        type="button"
        aria-expanded={open}
        aria-haspopup="menu"
        aria-label={`Account: ${me.full_name}`}
        onClick={() => setOpen(!open)}
        class="w-10 h-10 rounded-full bg-accent-soft text-accent font-bold text-sm grid place-items-center"
      >
        {me.full_name.slice(0, 1).toUpperCase()}
      </button>
      {open && (
        <div
          role="menu"
          class="absolute right-0 mt-2 w-60 bg-white border border-line rounded-xl shadow-lg p-2 z-30"
        >
          <p class="px-3 py-2 text-sm">
            <span class="font-semibold block">{me.full_name}</span>
            <span class="text-muted">{me.email}</span>
          </p>
          <button
            type="button"
            role="menuitem"
            onClick={signOut}
            class="w-full flex items-center gap-2 px-3 py-2.5 rounded-lg hover:bg-canvas text-left"
          >
            <Icon name="signOut" size={18} /> Sign out
          </button>
        </div>
      )}
    </div>
  );
}

export function Shell(props: { section: Section; children: ComponentChildren }) {
  const { can } = useSession();
  const items = NAV.filter((item) => !item.needs || can(item.needs));
  return (
    <div class="min-h-screen bg-canvas text-ink lg:flex">
      <a href="#main" class="sr-only focus:not-sr-only focus:absolute focus:m-2 focus:p-2 bg-white z-50">
        Skip to content
      </a>
      <nav
        aria-label="Main"
        class="hidden lg:flex flex-col w-62 shrink-0 bg-white border-r border-line px-4 py-5 gap-1 sticky top-0 h-screen"
      >
        <Link href="/" class="font-display text-xl font-bold px-3 pb-5 text-ink no-underline">
          PartTrail
        </Link>
        {items.map((item) => {
          const on = item.section === props.section;
          return (
            <Link
              key={item.section}
              href={item.href}
              aria-current={on ? "page" : undefined}
              class={`flex items-center gap-3 rounded-xl px-3 min-h-11 no-underline ${on ? "bg-accent-soft text-accent font-semibold" : "text-[#374151] hover:bg-canvas"}`}
            >
              <Icon name={item.icon} />
              {item.label}
            </Link>
          );
        })}
      </nav>

      <div class="flex-1 min-w-0 flex flex-col pb-20 lg:pb-0">
        <header class="sticky top-0 z-20 bg-canvas/95 backdrop-blur border-b border-line">
          <div class="flex items-center gap-3 px-4 lg:px-8 h-17">
            <Link href="/" class="lg:hidden font-display text-lg font-bold text-ink no-underline">
              PartTrail
            </Link>
            <GlobalSearch />
            <SyncPill />
            <UserMenu />
          </div>
        </header>
        <main id="main" class="flex-1 px-4 lg:px-8 py-6 flex flex-col gap-5 max-w-[1400px] w-full">
          {props.children}
        </main>
      </div>

      <nav
        aria-label="Main"
        class="lg:hidden fixed bottom-0 inset-x-0 z-20 bg-white border-t border-line grid pb-[env(safe-area-inset-bottom)]"
        style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}
      >
        {items.map((item) => {
          const on = item.section === props.section;
          return (
            <Link
              key={item.section}
              href={item.href}
              aria-current={on ? "page" : undefined}
              class={`flex flex-col items-center gap-1 py-2.5 text-xs no-underline ${on ? "text-accent font-semibold" : "text-muted"}`}
            >
              <Icon name={item.icon} size={22} />
              {item.short ?? item.label}
            </Link>
          );
        })}
      </nav>
    </div>
  );
}

/** A screen's title, with an optional line underneath and actions on the right. */
export function PageTitle(props: { title: string; detail?: ComponentChildren; children?: ComponentChildren }) {
  return (
    <div class="flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 class="font-display text-[28px] font-bold tracking-tight leading-tight">{props.title}</h1>
        {props.detail && <p class="text-muted mt-1">{props.detail}</p>}
      </div>
      {props.children}
    </div>
  );
}
