import type { ComponentChildren } from "preact";
import { vi } from "vitest";
import { type Me, SessionProvider, sessionFor } from "../src/lib/auth";

export interface Call {
  method: string;
  url: URL;
  body: unknown;
  headers: Record<string, string>;
}

type Handler = unknown | ((url: URL, call: Call) => unknown);

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function readBody(body: BodyInit | null | undefined): unknown {
  return typeof body === "string" ? JSON.parse(body) : (body ?? undefined);
}

/** Stand in for the server. Routes are "METHOD /path" or "/path" (any method). A handler is a
 * value to send as JSON, a Response, or a function of the request returning either. */
export function server(routes: Record<string, Handler>): Call[] {
  const calls: Call[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), window.location.origin);
    const method = init?.method ?? "GET";
    const call: Call = {
      method,
      url,
      body: readBody(init?.body),
      headers: (init?.headers ?? {}) as Record<string, string>,
    };
    calls.push(call);
    if (init?.signal?.aborted) throw new DOMException("Aborted", "AbortError");
    const handler = routes[`${method} ${url.pathname}`] ?? routes[url.pathname];
    if (handler === undefined) return json({ detail: `not mocked: ${method} ${url.pathname}` }, 404);
    const result = await (typeof handler === "function" ? (handler as (u: URL, c: Call) => unknown)(url, call) : handler);
    return result instanceof Response ? result : json(result);
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

export const ALL = [
  "view_inventory",
  "view_customers",
  "view_prices",
  "view_costs",
  "view_money",
  "view_expenses",
  "use_assistant",
  "upload_documents",
  "post_to_quickbooks",
  "manage_users",
  "manage_company",
  "view_audit_log",
];

export const OWNER: Me = {
  email: "olive@acme.example",
  full_name: "Olive Grant",
  role: "owner",
  permissions: ALL,
  mfa_state: "complete",
  totp_enabled: true,
  tenant_slug: "acme",
};

export const SALES: Me = {
  ...OWNER,
  email: "sam@acme.example",
  full_name: "Sam Ruiz",
  role: "sales",
  permissions: ["view_inventory", "view_customers", "view_prices", "use_assistant", "upload_documents"],
};

export const VIEWER: Me = {
  ...OWNER,
  full_name: "Vic Viewer",
  role: "viewer",
  permissions: ["view_inventory"],
};

export function signedIn(node: ComponentChildren, me: Me = OWNER, signOut = () => {}) {
  return <SessionProvider session={sessionFor(me, signOut)}>{node}</SessionProvider>;
}

export function goTo(path: string): void {
  window.history.replaceState(null, "", path);
}

/** Calls to one path (any query string). */
export function callsTo(calls: Call[], path: string): Call[] {
  return calls.filter((c) => c.url.pathname === path);
}

export const AI_OFF = {
  enabled: false,
  provider: "anthropic",
  model: "claude-sonnet-5-5",
  key_source: "platform",
  own_key_provider: null,
  own_key_hint: null,
  monthly_limit_usd: "25.00",
  consented_at: null,
  usage_this_month: { calls: 0, cost_usd: "0", platform_cost_usd: "0" },
};

export const AI_MODELS = [
  {
    id: "anthropic",
    name: "Anthropic Claude",
    platform_key: true,
    models: [
      { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", input_per_million: "2.00", output_per_million: "10.00" },
      { id: "claude-haiku-5-5", label: "Claude Haiku 5.5", input_per_million: "1.00", output_per_million: "5.00" },
    ],
  },
  {
    id: "openai",
    name: "OpenAI",
    platform_key: false,
    models: [{ id: "gpt-5.4", label: "GPT-5.4", input_per_million: "2.50", output_per_million: "15.00" }],
  },
];


/** An answer the test releases when it chooses, to look at the page while it waits. */
export function later<T = unknown>(): { promise: Promise<T>; release: (value: T) => void } {
  let release!: (value: T) => void;
  const promise = new Promise<T>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

/** Let every pending promise and redraw finish. */
export function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

