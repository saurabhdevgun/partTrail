/** Settings: the QuickBooks connection and import, the company's time zone, and the team.
 * Everyone can look; only owners change the QuickBooks link and time zone, and only owners and
 * managers manage people. */
import { useEffect, useState } from "preact/hooks";
import { PageTitle, Shell } from "../components/Shell";
import { Button, Card, Field, INPUT, Loading, Notice, Pill } from "../components/ui";
import { useOnce } from "../lib/once";
import { ApiError, api } from "../lib/api";
import { useSession } from "../lib/auth";
import { ago, day } from "../lib/format";
import { useApi } from "../lib/hooks";
import { navigate, useLocation } from "../lib/router";
import { AiSettings } from "./AiSettings";

interface Connection {
  status: "connected" | "needs_reauth" | "disconnected";
  company_name: string | null;
  environment: string | null;
  connected_at: string | null;
  data_deleted_after: string | null;
}

interface ImportStatus {
  running: boolean;
  synced_up_to: string | null;
  sync_error: string | null;
  entities: { entity: string; record_count: number | null; last_error: string | null }[];
}

interface Company {
  name: string;
  slug: string;
  home_currency: string;
  timezone: string;
}

interface Person {
  id: string;
  email: string;
  full_name: string;
  role: string;
  is_active: boolean;
  totp_enabled: boolean;
  last_login_at: string | null;
  last_active_at?: string | null;
}

/** What the QuickBooks sign-in page sent back (…/settings/quickbooks?connected=1 or ?error=…). */
export const CONNECT_RESULTS: Record<string, string> = {
  connected: "QuickBooks is connected. Run the import below to bring in your customers, parts and history.",
  denied: "QuickBooks wasn't connected: access was declined on the QuickBooks page.",
  expired: "That took too long. Please try connecting again.",
  wrong_user: "Please finish connecting while signed in as the person who started it.",
  other_account: "That QuickBooks company is already linked to another PartTrail account.",
  different_company: "This account is linked to a different QuickBooks company. Disconnect it first.",
  intuit_unavailable: "QuickBooks isn't answering right now. Please try again in a few minutes.",
  failed: "Connecting didn't work. Please try again.",
};

const ENTITY_NAMES: Record<string, string> = {
  accounts: "Accounts",
  tax_codes: "Tax codes",
  customers: "Customers",
  vendors: "Vendors",
  items: "Parts",
  invoices: "Invoices",
  sales_receipts: "Sales receipts",
  credit_memos: "Credit memos",
  bills: "Bills",
  expenses: "Expenses",
  vendor_credits: "Vendor credits",
  customer_payments: "Customer payments",
  bill_payments: "Bill payments",
};

export const TIME_ZONES = [
  ["America/St_Johns", "Newfoundland"],
  ["America/Halifax", "Atlantic (Halifax)"],
  ["America/Toronto", "Eastern (Toronto)"],
  ["America/Winnipeg", "Central (Winnipeg)"],
  ["America/Regina", "Saskatchewan"],
  ["America/Edmonton", "Mountain (Edmonton)"],
  ["America/Vancouver", "Pacific (Vancouver)"],
  ["America/Whitehorse", "Yukon"],
  ["America/New_York", "US Eastern (New York)"],
  ["America/Chicago", "US Central (Chicago)"],
  ["America/Denver", "US Mountain (Denver)"],
  ["America/Phoenix", "Arizona"],
  ["America/Los_Angeles", "US Pacific (Los Angeles)"],
  ["America/Anchorage", "Alaska"],
] as const;

/** Leaving PartTrail for the QuickBooks sign-in page (a function, so tests can watch it). */
export const browser = {
  go(url: string): void {
    window.location.assign(url);
  },
};

const ROLE_NAMES: Record<string, string> = { owner: "Owner", manager: "Manager", sales: "Sales", viewer: "Viewer" };
const INVITABLE: Record<string, string[]> = {
  owner: ["owner", "manager", "sales", "viewer"],
  manager: ["manager", "sales", "viewer"],
};

/** One action at a time per card; `doing` names it, so only its own button shows the spinner. */
function useAction() {
  const [doing, setDoing] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const once = useOnce();
  const run = (work: () => Promise<void>, name = "work") =>
    once(async () => {
      setDoing(name);
      setError(null);
      try {
        await work();
      } catch (reason) {
        setError(reason instanceof ApiError ? reason.message : "Something went wrong.");
      } finally {
        setDoing(null);
      }
    });
  return { busy: doing !== null, doing, error, run };
}

function QuickBooks() {
  const location = useLocation();
  const { can, me } = useSession();
  const owner = can("manage_company");
  const connection = useApi<Connection>("/api/integrations/quickbooks");
  const imports = useApi<ImportStatus>("/api/integrations/quickbooks/import");
  const action = useAction();
  const [confirming, setConfirming] = useState<"disconnect" | "delete" | null>(null);
  const [typed, setTyped] = useState("");
  const [deleted, setDeleted] = useState(false);

  const result = location.params.get("connected") ? "connected" : location.params.get("error");
  const running = imports.data?.running ?? false;

  // While an import runs, check on it every few seconds.
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(imports.reload, 3000);
    return () => clearInterval(timer);
  }, [running]);

  const connect = () =>
    action.run(async () => {
      const { authorize_url } = await api<{ authorize_url: string }>("/api/integrations/quickbooks/connect", {
        method: "POST",
      });
      browser.go(authorize_url);
    }, "connect");

  const startImport = () =>
    action.run(async () => {
      await api("/api/integrations/quickbooks/import", { method: "POST" });
      imports.reload();
    }, "import");

  const syncNow = () =>
    action.run(async () => {
      await api("/api/integrations/quickbooks/sync", { method: "POST" });
      setTimeout(imports.reload, 2000);
    }, "sync");

  const disconnect = () =>
    action.run(async () => {
      await api("/api/integrations/quickbooks/disconnect", { method: "POST" });
      setConfirming(null);
      connection.reload();
    }, "disconnect");

  const deleteData = () =>
    action.run(async () => {
      await api("/api/integrations/quickbooks/delete-data", { method: "POST", body: { confirm: typed } });
      setConfirming(null);
      setDeleted(true);
      connection.reload();
      imports.reload();
    }, "delete");

  const c = connection.data;
  const tone = c?.status === "connected" ? "ok" : c?.status === "needs_reauth" ? "danger" : "neutral";
  const label = c?.status === "connected" ? "Connected" : c?.status === "needs_reauth" ? "Needs reconnecting" : "Not connected";
  const imported = (imports.data?.entities ?? []).filter((e) => e.record_count !== null);
  const failed = (imports.data?.entities ?? []).filter((e) => e.last_error);

  return (
    <Card class="p-5 flex flex-col gap-4" label="QuickBooks">
      <div class="flex items-center justify-between gap-3">
        <h2 class="text-[17px] font-semibold">QuickBooks</h2>
        {c && <Pill tone={tone}>{label}</Pill>}
      </div>
      {result && CONNECT_RESULTS[result] && (
        <div class="flex items-start gap-3">
          <div class="flex-1">
            <Notice tone={result === "connected" ? "accent" : "danger"}>{CONNECT_RESULTS[result]}</Notice>
          </div>
          <button type="button" class="text-sm text-accent mt-3" onClick={() => navigate("/settings", { replace: true })}>
            Dismiss
          </button>
        </div>
      )}
      {deleted && <Notice tone="accent">Everything copied from QuickBooks has been deleted.</Notice>}
      {connection.error && <Notice>{connection.error.message}</Notice>}
      {!c && !connection.error && <Loading />}

      {c?.status === "connected" && (
        <div class="text-[15px] leading-relaxed">
          <p>
            <strong>{c.company_name ?? "Your QuickBooks company"}</strong>
            {c.environment === "sandbox" && <span class="ml-2"><Pill tone="warn">Sandbox</Pill></span>}
          </p>
          <p class="text-muted">
            Connected {day(c.connected_at?.slice(0, 10))}
            {imports.data && ` · ${imports.data.synced_up_to ? `synced ${ago(imports.data.synced_up_to)}` : "not imported yet"}`}
          </p>
        </div>
      )}
      {c?.status === "needs_reauth" && (
        <Notice tone="warn">
          QuickBooks stopped accepting PartTrail (it was disconnected from inside QuickBooks, or the link expired).
          Reconnect to keep your data up to date.
        </Notice>
      )}
      {c?.data_deleted_after && (
        <Notice tone="warn">
          The data copied from QuickBooks will be deleted on {day(c.data_deleted_after.slice(0, 10))} unless you
          reconnect before then.
        </Notice>
      )}
      {c?.status === "disconnected" && !c.data_deleted_after && (
        <p class="text-[15px]">
          Connect your QuickBooks Online company to bring in your customers, parts, invoices, bills and payments.
          PartTrail reads your books; it changes nothing in QuickBooks without you confirming.
        </p>
      )}

      {imports.data && (running || imported.length > 0 || failed.length > 0 || imports.data.sync_error) && (
        <div class="flex flex-col gap-2">
          {running && <p role="status" class="text-accent font-semibold">Importing from QuickBooks… this can take a few minutes.</p>}
          {imported.length > 0 && (
            <ul class="grid grid-cols-2 sm:grid-cols-3 gap-x-6 gap-y-1 text-sm">
              {imported.map((e) => (
                <li key={e.entity} class="flex justify-between gap-2">
                  <span class="text-muted">{ENTITY_NAMES[e.entity] ?? e.entity}</span>
                  <span>{(e.record_count ?? 0).toLocaleString("en-CA")}</span>
                </li>
              ))}
            </ul>
          )}
          {failed.map((e) => (
            <Notice key={e.entity}>
              {ENTITY_NAMES[e.entity] ?? e.entity}: {e.last_error}
            </Notice>
          ))}
          {imports.data.sync_error && <Notice>Keeping up to date: {imports.data.sync_error}</Notice>}
        </div>
      )}

      {action.error && <Notice>{action.error}</Notice>}

      {owner && c && confirming === null && (
        <div class="flex flex-wrap gap-2">
          {c.status !== "connected" && (
            <Button onClick={connect} disabled={action.busy} busy={action.doing === "connect"}>
              {c.status === "needs_reauth" ? "Reconnect QuickBooks" : "Connect to QuickBooks"}
            </Button>
          )}
          {c.status === "connected" && imported.length > 0 && (
            <Button onClick={syncNow} disabled={action.busy || running} busy={action.doing === "sync"}>
              {action.doing === "sync" ? "Syncing…" : "Sync now"}
            </Button>
          )}
          {c.status === "connected" && (
            <Button
              kind={imported.length > 0 ? "secondary" : "primary"}
              onClick={startImport}
              disabled={action.busy || running}
              busy={action.doing === "import"}
            >
              {imported.length > 0 ? "Import everything again" : "Import from QuickBooks"}
            </Button>
          )}
          {c.status !== "disconnected" && (
            <Button kind="secondary" class="text-danger" onClick={() => setConfirming("disconnect")}>
              Disconnect
            </Button>
          )}
          {c.status !== "connected" && c.data_deleted_after && (
            <Button kind="secondary" class="text-danger" onClick={() => setConfirming("delete")}>
              Delete the data now
            </Button>
          )}
        </div>
      )}

      {confirming === "disconnect" && (
        <div class="rounded-xl border border-[#fecaca] bg-danger-soft p-4 flex flex-col gap-3">
          <p>
            Disconnect QuickBooks? PartTrail stops updating. The data already copied stays for 30 days, then is
            deleted; reconnecting before then keeps it.
          </p>
          <div class="flex gap-2">
            <Button onClick={disconnect} busy={action.doing === "disconnect"} disabled={action.busy} class="bg-danger!">
              Disconnect
            </Button>
            <Button kind="secondary" onClick={() => setConfirming(null)}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      {confirming === "delete" && (
        <form
          class="rounded-xl border border-[#fecaca] bg-danger-soft p-4 flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            void deleteData();
          }}
        >
          <p>
            This deletes every customer, part, invoice, bill and payment copied from QuickBooks. It can't be undone.
            Your QuickBooks company itself is not touched.
          </p>
          <Field id="confirm-delete" label={`Type ${me.tenant_slug} to confirm`}>
            <input
              id="confirm-delete"
              class={INPUT}
              autocomplete="off"
              value={typed}
              onInput={(e) => setTyped((e.target as HTMLInputElement).value)}
            />
          </Field>
          <div class="flex gap-2">
            <Button
              type="submit"
              busy={action.doing === "delete"}
              disabled={action.busy || typed.trim().toLowerCase() !== me.tenant_slug}
              class="bg-danger!"
            >
              Delete everything
            </Button>
            <Button kind="secondary" onClick={() => setConfirming(null)}>
              Cancel
            </Button>
          </div>
        </form>
      )}
    </Card>
  );
}

function CompanySettings() {
  const { can } = useSession();
  const owner = can("manage_company");
  const company = useApi<Company>("/api/company");
  const action = useAction();
  const [saved, setSaved] = useState(false);
  const c = company.data;
  const zones: readonly (readonly [string, string])[] =
    c && !TIME_ZONES.some(([zone]) => zone === c.timezone) ? [[c.timezone, c.timezone], ...TIME_ZONES] : TIME_ZONES;

  const change = (timezone: string) =>
    action.run(async () => {
      setSaved(false);
      await api("/api/company", { method: "PATCH", body: { timezone } });
      company.reload();
      setSaved(true);
    });

  return (
    <Card class="p-5 flex flex-col gap-4" label="Company">
      <h2 class="text-[17px] font-semibold">Company</h2>
      {company.error && <Notice>{company.error.message}</Notice>}
      {!c && !company.error && <Loading />}
      {c && (
        <>
          <p class="text-[15px]">
            <strong>{c.name}</strong> · {c.slug}.parttrail.app · amounts in {c.home_currency}
          </p>
          <Field id="timezone" label="Time zone" hint="Decides when “today” starts on the dashboard.">
            <select
              id="timezone"
              class={INPUT}
              value={c.timezone}
              disabled={!owner || action.busy}
              onChange={(e) => void change((e.target as HTMLSelectElement).value)}
            >
              {zones.map(([zone, name]) => (
                <option key={zone} value={zone}>
                  {name}
                </option>
              ))}
            </select>
          </Field>
          {saved && <p role="status" class="text-ok text-sm">Saved.</p>}
          {action.error && <Notice>{action.error}</Notice>}
        </>
      )}
    </Card>
  );
}

function Team() {
  const { me } = useSession();
  const people = useApi<Person[]>("/api/users");
  const action = useAction();
  const roles = INVITABLE[me.role] ?? [];
  const [email, setEmail] = useState("");
  const [role, setRole] = useState(roles.includes("sales") ? "sales" : roles[0] ?? "viewer");
  const [invite, setInvite] = useState<{ email: string; url: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const resetting = useAction();
  const [confirming, setConfirming] = useState<Person | null>(null);
  const [reset, setReset] = useState<Person | null>(null);

  // Someone lost the phone with their authenticator app (and their recovery codes).
  const resetTwoStep = (person: Person) =>
    void resetting.run(async () => {
      await api(`/api/users/${person.id}/reset-2fa`, { method: "POST" });
      setConfirming(null);
      setReset(person);
      people.reload();
    });
  const canReset = (p: Person) => p.totp_enabled && p.email !== me.email && roles.includes(p.role);

  const send = (event: Event) => {
    event.preventDefault();
    void action.run(async () => {
      const result = await api<{ invite_url: string }>("/api/users/invites", {
        method: "POST",
        body: { email: email.trim(), role },
      });
      setInvite({ email: email.trim(), url: result.invite_url });
      setCopied(false);
      setEmail("");
      people.reload();
    });
  };

  const copy = async () => {
    if (!invite) return;
    try {
      await navigator.clipboard.writeText(invite.url);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  return (
    <Card class="overflow-hidden" label="Team">
      <div class="p-5 border-b border-line">
        <h2 class="text-[17px] font-semibold">Team</h2>
        <p class="text-sm text-muted">
          Sales can see prices and invoices, not what customers owe, costs or bills. Viewers see parts and stock.
          Owners must use 2-step sign-in.
        </p>
      </div>
      {people.error && (
        <div class="p-4">
          <Notice>{people.error.message}</Notice>
        </div>
      )}
      {!people.data && !people.error && <Loading />}
      {people.data && (
        <ul class="divide-y divide-[#f0f0f3]">
          {people.data.map((p) => (
            <li key={p.id} class="px-5 py-3 flex flex-wrap items-center justify-between gap-2">
              <span class="min-w-0">
                <span class="font-semibold block">
                  {p.full_name}
                  {!p.is_active && <span class="ml-2"><Pill>Removed</Pill></span>}
                </span>
                <span class="text-sm text-muted break-all">{p.email}</span>
              </span>
              <span class="flex items-center gap-3 text-sm">
                <Pill tone={p.role === "owner" ? "accent" : "neutral"}>{ROLE_NAMES[p.role] ?? p.role}</Pill>
                <span class={p.totp_enabled ? "text-ok" : "text-muted"}>
                  {p.totp_enabled ? "2-step on" : "2-step off"}
                </span>
                <span class="text-muted">{(p.last_active_at ?? p.last_login_at) ? `Active ${ago(p.last_active_at ?? p.last_login_at)}` : "Never signed in"}</span>
                {canReset(p) && confirming?.id !== p.id && (
                  <Button
                    kind="quiet"
                    class="min-h-0 px-0"
                    onClick={() => {
                      setConfirming(p);
                      setReset(null);
                    }}
                  >
                    Reset 2-step
                  </Button>
                )}
              </span>
              {confirming?.id === p.id && (
                <div class="basis-full rounded-xl bg-warn-soft p-4 flex flex-col gap-3 text-[15px]">
                  <p>
                    Reset 2-step sign-in for <strong>{p.full_name}</strong>? Do this only after checking it's really
                    them, for example by calling them. They'll be signed out everywhere
                    {p.role === "owner" ? " and asked to set up their new phone when they next sign in." : "."}
                  </p>
                  {resetting.error && <Notice>{resetting.error}</Notice>}
                  <div class="flex gap-3">
                    <Button busy={resetting.busy} onClick={() => resetTwoStep(p)}>
                      {resetting.busy ? "Resetting…" : "Reset 2-step sign-in"}
                    </Button>
                    <Button kind="secondary" onClick={() => setConfirming(null)}>
                      Cancel
                    </Button>
                  </div>
                </div>
              )}
              {reset?.id === p.id && (
                <div class="basis-full">
                  <Notice tone="ok">
                    Done. {p.full_name} can sign in again with their password
                    {p.role === "owner" ? ", then set up 2-step sign-in on their new phone." : "."}
                  </Notice>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      <form class="p-5 border-t border-line flex flex-col gap-3" onSubmit={send}>
        <h3 class="font-semibold">Invite someone</h3>
        <div class="flex flex-col sm:flex-row gap-3">
          <div class="flex-1">
            <Field id="invite-email" label="Email">
              <input
                id="invite-email"
                type="email"
                required
                autocomplete="off"
                class={INPUT}
                value={email}
                onInput={(e) => setEmail((e.target as HTMLInputElement).value)}
              />
            </Field>
          </div>
          <Field id="invite-role" label="Role">
            <select
              id="invite-role"
              class={INPUT}
              value={role}
              onChange={(e) => setRole((e.target as HTMLSelectElement).value)}
            >
              {roles.map((r) => (
                <option key={r} value={r}>
                  {ROLE_NAMES[r]}
                </option>
              ))}
            </select>
          </Field>
        </div>
        {action.error && <Notice>{action.error}</Notice>}
        <div>
          <Button type="submit" busy={action.busy}>
            {action.busy ? "Creating…" : "Create invitation"}
          </Button>
        </div>
        {invite && (
          <div class="rounded-xl bg-accent-soft p-4 flex flex-col gap-2 text-[15px]">
            <p>
              Send this link to <strong>{invite.email}</strong> (by text or email). It works once and expires in a few days.
            </p>
            <code class="break-all bg-white rounded-lg px-3 py-2 text-sm">{invite.url}</code>
            <div>
              <Button kind="secondary" onClick={() => void copy()}>
                {copied ? "Copied" : "Copy link"}
              </Button>
            </div>
          </div>
        )}
      </form>
    </Card>
  );
}

export function Settings() {
  const { can } = useSession();
  return (
    <Shell section="settings">
      <PageTitle title="Settings" />
      <div class="grid gap-4 lg:grid-cols-2 items-start">
        <QuickBooks />
        <div class="flex flex-col gap-4">
          <CompanySettings />
          <AiSettings />
          <Card class="p-5 flex flex-col gap-2 text-[15px]" label="Security">
            <h2 class="text-[17px] font-semibold">Security</h2>
            <p>
              <strong>Data region:</strong> Canada (Montreal)
            </p>
            <p>
              <strong>Encryption:</strong> post-quantum (ML-KEM-1024) for QuickBooks keys and sign-in secrets
            </p>
            <p>
              <strong>Activity log:</strong> every sign-in and change is recorded and can't be altered
            </p>
          </Card>
        </div>
      </div>
      {can("manage_users") && <Team />}
    </Shell>
  );
}
