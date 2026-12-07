/** Small building blocks shared by every screen, in the look of the approved wireframes. */
import type { ComponentChildren, JSX } from "preact";

export const ICONS = {
  home: "M3 11l9-8 9 8v10H3z",
  customers: "M16 19c0-2.5-2-4-4-4s-4 1.5-4 4M12 12a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
  parts: "M21 8l-9-5-9 5v8l9 5 9-5zM3 8l9 5 9-5M12 13v8",
  money: "M3 6h18v12H3zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  settings: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19 12a7 7 0 0 0-.1-1.2l2-1.6-2-3.4-2.4 1a7 7 0 0 0-2-1.2L14 3h-4l-.5 2.6a7 7 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.6a7 7 0 0 0 0 2.4l-2 1.6 2 3.4 2.4-1a7 7 0 0 0 2 1.2L10 21h4l.5-2.6a7 7 0 0 0 2-1.2l2.4 1 2-3.4-2-1.6c.1-.4.1-.8.1-1.2z",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
  close: "M6 6l12 12M18 6L6 18",
  back: "M15 18l-6-6 6-6",
  signOut: "M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10",
  ask: "M21 12a8 8 0 0 1-11.6 7.1L4 21l1.9-5.4A8 8 0 1 1 21 12z",
  documents: "M14 3H6v18h12V7zM14 3v4h4M9 13h6M9 17h6",
  attach: "M21 12.5l-8.5 8.5a6 6 0 0 1-8.5-8.5l9-9a4 4 0 0 1 5.7 5.7l-9 9a2 2 0 0 1-2.8-2.8l8.3-8.3",
  send: "M12 19V5M5 12l7-7 7 7",
  upload: "M12 16V4M7 9l5-5 5 5M4 20h16",
  plus: "M12 5v14M5 12h14",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13",
} as const;

export type IconName = keyof typeof ICONS;

export function Icon({ name, size = 20, class: extra = "" }: {
  name: IconName;
  size?: number;
  class?: string;
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-linejoin="round"
      aria-hidden="true"
      class={`shrink-0 ${extra}`}
    >
      <path d={ICONS[name]} />
    </svg>
  );
}

/** A white panel. It is `relative` so text kept only for screen readers (positioned out of the
 * way) stays inside it instead of widening the page on phones. */
export function Card(props: { children: ComponentChildren; class?: string; label?: string }) {
  return (
    <section
      aria-label={props.label}
      class={`relative bg-white border border-line rounded-2xl shadow-[0_1px_2px_rgba(16,24,40,0.05)] ${props.class ?? ""}`}
    >
      {props.children}
    </section>
  );
}

export type Tone = "neutral" | "accent" | "warn" | "danger" | "ok";

const TONES: Record<Tone, string> = {
  neutral: "bg-[#f4f4f6] text-[#374151]",
  accent: "bg-accent-soft text-accent",
  warn: "bg-warn-soft text-warn",
  danger: "bg-danger-soft text-danger",
  ok: "bg-ok-soft text-ok",
};

export function Pill(props: { tone?: Tone; children: ComponentChildren }) {
  return (
    <span
      class={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[13px] font-medium whitespace-nowrap ${TONES[props.tone ?? "neutral"]}`}
    >
      {props.children}
    </span>
  );
}

export function Notice(props: { tone?: "danger" | "warn" | "accent" | "ok"; children: ComponentChildren }) {
  const tone = props.tone ?? "danger";
  return (
    <p role={tone === "danger" ? "alert" : "status"} class={`rounded-xl px-4 py-3 ${TONES[tone]}`}>
      {props.children}
    </p>
  );
}

export function Loading(props: { label?: string }) {
  return (
    <p role="status" class="text-muted py-6 text-center">
      {props.label ?? "Loading…"}
    </p>
  );
}

export function Empty(props: { children: ComponentChildren }) {
  return <p class="text-muted py-8 text-center">{props.children}</p>;
}

type ButtonProps = JSX.HTMLAttributes<HTMLButtonElement> & {
  kind?: "primary" | "secondary" | "quiet";
  type?: "button" | "submit";
  disabled?: boolean;
  /** Working on it: shows a spinner, and the button can't be pressed again until done. */
  busy?: boolean;
};

/** A small turning circle for "this is taking a moment". Hidden from screen readers: the
 * button's own text ("Saving…") and aria-busy say it. */
export function Spinner(props: { size?: number }) {
  const size = props.size ?? 18;
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      aria-hidden="true"
      data-testid="spinner"
      class="shrink-0 animate-spin motion-reduce:animate-none"
    >
      <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="3" opacity="0.25" />
      <path d="M21 12a9 9 0 0 0-9-9" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" />
    </svg>
  );
}

const BUTTONS = {
  primary: "bg-ink text-white hover:bg-black disabled:opacity-60",
  secondary: "bg-white border border-[#d1d5db] text-ink hover:bg-canvas disabled:opacity-60",
  quiet: "bg-transparent text-accent hover:underline",
};

export function Button({ kind = "primary", type = "button", class: extra, busy = false, disabled, children, ...rest }: ButtonProps) {
  return (
    <button
      {...rest}
      type={type}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      class={`inline-flex items-center justify-center gap-2 rounded-xl px-4 min-h-11 font-semibold ${BUTTONS[kind]} ${extra ?? ""}`}
    >
      {busy && <Spinner />}
      {children}
    </button>
  );
}

/** A segmented control: one choice of a few, like All / Unpaid / Paid. */
export function Segments<T extends string>(props: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <div role="group" aria-label={props.label} class="inline-flex flex-wrap max-w-full bg-[#f4f4f6] rounded-xl p-1">
      {props.options.map((option) => {
        const on = option.value === props.value;
        return (
          <button
            key={option.value}
            type="button"
            aria-pressed={on}
            onClick={() => props.onChange(option.value)}
            class={`rounded-lg px-3.5 min-h-9 text-sm ${on ? "bg-white shadow-sm font-semibold text-ink" : "text-[#374151]"}`}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

/** Previous / next for long lists. */
export function Pager(props: {
  offset: number;
  limit: number;
  total: number;
  onChange: (offset: number) => void;
}) {
  if (props.total <= props.limit) return null;
  const first = props.offset + 1;
  const last = Math.min(props.offset + props.limit, props.total);
  return (
    <nav aria-label="Pages" class="flex items-center justify-between gap-3 px-4 py-3 text-sm">
      <span class="text-muted">
        {first}–{last} of {props.total}
      </span>
      <span class="flex gap-2">
        <Button
          kind="secondary"
          disabled={props.offset === 0}
          onClick={() => props.onChange(Math.max(0, props.offset - props.limit))}
        >
          Previous
        </Button>
        <Button
          kind="secondary"
          disabled={last >= props.total}
          onClick={() => props.onChange(props.offset + props.limit)}
        >
          Next
        </Button>
      </span>
    </nav>
  );
}

export function Field(props: {
  id: string;
  label: string;
  children: ComponentChildren;
  hint?: string;
}) {
  return (
    <div class="flex flex-col gap-1.5">
      <label for={props.id} class="text-sm font-medium text-[#374151]">
        {props.label}
      </label>
      {props.children}
      {props.hint && <p class="text-sm text-muted">{props.hint}</p>}
    </div>
  );
}

export const INPUT =
  "w-full rounded-xl border border-[#d1d5db] bg-white px-3.5 min-h-12 text-base text-ink placeholder:text-[#9ca3af]";
