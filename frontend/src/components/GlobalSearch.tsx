/** The search bar: parts, customers and invoice numbers as you type. Arrow keys move through the
 * results, Enter opens one, Escape closes; Ctrl+K (⌘K on a Mac) jumps here from anywhere. */
import { useEffect, useMemo, useRef, useState } from "preact/hooks";
import { query } from "../lib/api";
import { money } from "../lib/format";
import { useApi, useDebounced } from "../lib/hooks";
import { navigate } from "../lib/router";
import { Icon } from "./ui";

interface SearchOut {
  parts: { id: string; part_number: string; name: string; qty_on_hand: string | null }[];
  customers: { id: string; display_name: string; city: string | null }[];
  invoices: {
    id: string;
    doc_number: string | null;
    total: string;
    customer_id: string | null;
    customer_name: string | null;
  }[];
}

interface Hit {
  key: string;
  group: "Parts" | "Customers" | "Invoices";
  title: string;
  detail: string;
  href: string | null;
}

export function hitsFrom(found: SearchOut | undefined): Hit[] {
  if (!found) return [];
  return [
    ...found.parts.map((p) => ({
      key: `p${p.id}`,
      group: "Parts" as const,
      title: p.part_number,
      detail: p.name,
      href: `/parts/${p.id}`,
    })),
    ...found.customers.map((c) => ({
      key: `c${c.id}`,
      group: "Customers" as const,
      title: c.display_name,
      detail: c.city ?? "",
      href: `/customers/${c.id}`,
    })),
    ...found.invoices.map((i) => ({
      key: `i${i.id}`,
      group: "Invoices" as const,
      title: i.doc_number ?? "Invoice",
      detail: [i.customer_name, money(i.total)].filter(Boolean).join(" · "),
      href: i.customer_id ? `/customers/${i.customer_id}` : null,
    })),
  ];
}

export function GlobalSearch() {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const typed = useDebounced(text.trim(), 200);
  const { data, loading } = useApi<SearchOut>(typed ? `/api/search${query({ q: typed })}` : null);
  const hits = useMemo(() => (typed ? hitsFrom(data) : []), [data, typed]);

  useEffect(() => {
    const focus = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        input.current?.focus();
      }
    };
    window.addEventListener("keydown", focus);
    return () => window.removeEventListener("keydown", focus);
  }, []);

  useEffect(() => setActive(0), [data]);

  const go = (hit: Hit | undefined) => {
    if (!hit?.href) return;
    setOpen(false);
    setText("");
    navigate(hit.href);
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setOpen(true);
      setActive((n) => Math.min(n + 1, hits.length - 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((n) => Math.max(n - 1, 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      go(hits[active]);
    } else if (event.key === "Escape") {
      setOpen(false);
    }
  };

  const showing = open && typed !== "";
  return (
    <div class="relative flex-1 min-w-0 max-w-[640px]">
      <label for="global-search" class="sr-only">
        Search parts, customers and invoices
      </label>
      <div class="flex items-center gap-2 bg-white border border-[#d1d5db] rounded-xl px-3 min-h-11 focus-within:border-accent">
        <Icon name="search" size={18} class="text-muted" />
        <input
          ref={input}
          id="global-search"
          type="search"
          role="combobox"
          aria-expanded={showing}
          aria-controls="global-search-results"
          aria-activedescendant={showing && hits[active] ? `hit-${hits[active].key}` : undefined}
          autocomplete="off"
          placeholder="Search parts, customers, invoices…"
          class="flex-1 min-w-0 bg-transparent text-base outline-none"
          value={text}
          onInput={(e) => {
            setText((e.target as HTMLInputElement).value);
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 150)}
          onKeyDown={onKeyDown}
        />
        <kbd class="hidden md:inline text-xs text-muted border border-line rounded px-1.5 py-0.5">
          Ctrl K
        </kbd>
      </div>
      {showing && (
        <ul
          id="global-search-results"
          role="listbox"
          aria-label="Search results"
          class="absolute left-0 right-0 mt-2 bg-white border border-line rounded-xl shadow-lg max-h-[70vh] overflow-auto z-30 py-1"
        >
          {hits.length === 0 && (
            <li role="option" aria-selected={false} aria-disabled="true" class="px-4 py-3 text-muted">
              {loading || typed !== text.trim() ? "Searching…" : `Nothing matches “${typed}”.`}
            </li>
          )}
          {hits.map((hit, index) => (
            <li
              key={hit.key}
              id={`hit-${hit.key}`}
              role="option"
              aria-selected={index === active}
              onMouseDown={(e) => {
                e.preventDefault();
                go(hit);
              }}
              onMouseEnter={() => setActive(index)}
              class={`px-4 py-2.5 cursor-pointer flex items-baseline justify-between gap-3 ${index === active ? "bg-accent-soft" : ""}`}
            >
              <span class="min-w-0 truncate">
                <span class="font-semibold">{hit.title}</span>{" "}
                <span class="text-muted text-sm">{hit.detail}</span>
              </span>
              <span class="text-xs text-muted shrink-0">{hit.group}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
