import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { browser, CONNECT_RESULTS, Settings } from "../src/screens/Settings";
import { AI_MODELS, AI_OFF, callsTo, goTo, json, later, OWNER, SALES, server, signedIn } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const CONNECTED = {
  status: "connected",
  company_name: "Sandbox Trucks Ltd",
  environment: "sandbox",
  connected_at: "2026-12-05T15:00:00Z",
  data_deleted_after: null,
};

const IMPORTED = {
  running: false,
  synced_up_to: new Date().toISOString(),
  sync_error: null,
  entities: [
    { entity: "customers", record_count: 214, last_error: null },
    { entity: "items", record_count: 1830, last_error: null },
    { entity: "bills", record_count: null, last_error: "QuickBooks error 400: Something odd" },
    { entity: "mystery", record_count: 3, last_error: null },
  ],
};

const COMPANY = { name: "Acme Truck Parts", slug: "acme", home_currency: "CAD", timezone: "America/Toronto" };

const PEOPLE = [
  { id: "u1", email: "olive@acme.example", full_name: "Olive Grant", role: "owner", is_active: true,
    totp_enabled: true, last_login_at: new Date().toISOString() },
  { id: "u2", email: "sam@acme.example", full_name: "Sam Ruiz", role: "sales", is_active: false,
    totp_enabled: false, last_login_at: null },
];

function routes(overrides: Record<string, unknown> = {}) {
  return {
    "/api/integrations/quickbooks": CONNECTED,
    "/api/integrations/quickbooks/import": IMPORTED,
    "/api/company": COMPANY,
    "/api/users": PEOPLE,
    "/api/ai/settings": AI_OFF,
    "/api/ai/models": AI_MODELS,
    ...overrides,
  };
}

describe("Settings: QuickBooks", () => {
  it("shows the connection and what was imported", async () => {
    goTo("/settings");
    server(routes());
    render(signedIn(<Settings />));
    const card = await screen.findByRole("region", { name: "QuickBooks" });
    expect(await within(card).findByText("Sandbox Trucks Ltd")).toBeTruthy();
    expect(within(card).getByText("Connected")).toBeTruthy();
    expect(within(card).getByText("Sandbox")).toBeTruthy();
    expect(await within(card).findByText("214")).toBeTruthy();
    expect(within(card).getByText("1,830")).toBeTruthy();
    expect(within(card).getByText("mystery")).toBeTruthy();
    expect(within(card).getByText(/Bills: QuickBooks error 400/)).toBeTruthy();
    expect(within(card).getByText(/synced just now/)).toBeTruthy();
    expect(within(card).getByRole("button", { name: "Import everything again" })).toBeTruthy();
  });

  it("explains how connecting went", async () => {
    goTo("/settings/quickbooks?connected=1");
    server(routes());
    render(signedIn(<Settings />));
    expect(await screen.findByText(CONNECT_RESULTS.connected)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(window.location.pathname).toBe("/settings");
    cleanup();
    goTo("/settings/quickbooks?error=other_account");
    server(routes());
    render(signedIn(<Settings />));
    expect(await screen.findByText(CONNECT_RESULTS.other_account)).toBeTruthy();
    cleanup();
    goTo("/settings/quickbooks?error=made_up");
    server(routes());
    render(signedIn(<Settings />));
    await screen.findByText("Sandbox Trucks Ltd");
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();
  });

  it("connects by sending the owner to QuickBooks", async () => {
    goTo("/settings");
    const assign = vi.spyOn(browser, "go").mockImplementation(() => {});
    server(routes({
      "/api/integrations/quickbooks": { ...CONNECTED, status: "disconnected", company_name: null },
      "/api/integrations/quickbooks/import": { ...IMPORTED, synced_up_to: null, entities: [] },
      "POST /api/integrations/quickbooks/connect": { authorize_url: "https://appcenter.intuit.com/connect/oauth2?x=1" },
    }));
    render(signedIn(<Settings />));
    expect(await screen.findByText(/Connect your QuickBooks Online company/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Connect to QuickBooks" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://appcenter.intuit.com/connect/oauth2?x=1"));
  });

  it("imports and checks on progress", async () => {
    goTo("/settings");
    let running = false;
    const calls = server(routes({
      "/api/integrations/quickbooks/import": () => ({ ...IMPORTED, running, entities: [] }),
      "POST /api/integrations/quickbooks/import": () => {
        running = true;
        return json({ started: true }, 202);
      },
    }));
    render(signedIn(<Settings />));
    fireEvent.click(await screen.findByRole("button", { name: "Import from QuickBooks" }));
    expect(await screen.findByText(/Importing from QuickBooks/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Import from QuickBooks" }).hasAttribute("disabled")).toBe(true);
    running = false;
    await waitFor(() => expect(screen.queryByText(/Importing from QuickBooks/)).toBeNull(), { timeout: 4000 });
    expect(callsTo(calls, "/api/integrations/quickbooks/import").filter((c) => c.method === "GET").length).toBeGreaterThan(2);
  });

  it("disconnects after a confirmation", async () => {
    goTo("/settings");
    let status = "connected";
    server(routes({
      "/api/integrations/quickbooks": () => ({
        ...CONNECTED,
        status,
        data_deleted_after: status === "connected" ? null : "2027-01-05T15:00:00Z",
      }),
      "POST /api/integrations/quickbooks/disconnect": () => {
        status = "disconnected";
        return new Response(null, { status: 204 });
      },
    }));
    render(signedIn(<Settings />));
    fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(screen.getByText(/stays for 30 days/)).toBeTruthy();
    fireEvent.click(screen.getAllByRole("button", { name: "Disconnect" })[0]);
    expect(await screen.findByText(/will be deleted on Jan\.? 5, 2027/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Connect to QuickBooks" })).toBeTruthy();
  });

  it("deletes the copied data when the company address is typed", async () => {
    goTo("/settings");
    let gone = false;
    const calls = server(routes({
      "/api/integrations/quickbooks": () =>
        gone
          ? { ...CONNECTED, status: "disconnected", data_deleted_after: null }
          : { ...CONNECTED, status: "disconnected", data_deleted_after: "2027-01-05T15:00:00Z" },
      "POST /api/integrations/quickbooks/delete-data": () => {
        gone = true;
        return { customers: 214 };
      },
    }));
    render(signedIn(<Settings />));
    fireEvent.click(await screen.findByRole("button", { name: "Delete the data now" }));
    const go = screen.getByRole("button", { name: "Delete everything" });
    expect(go.hasAttribute("disabled")).toBe(true);
    fireEvent.input(screen.getByLabelText("Type acme to confirm"), { target: { value: " ACME " } });
    expect(go.hasAttribute("disabled")).toBe(false);
    fireEvent.submit(go.closest("form")!);
    expect(await screen.findByText("Everything copied from QuickBooks has been deleted.")).toBeTruthy();
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ confirm: " ACME " });
    expect(screen.getByRole("button", { name: "Connect to QuickBooks" })).toBeTruthy();
  });

  it("cancels deleting", async () => {
    goTo("/settings");
    server(routes({ "/api/integrations/quickbooks": { ...CONNECTED, status: "disconnected", data_deleted_after: "2027-01-05T15:00:00Z" } }));
    render(signedIn(<Settings />));
    fireEvent.click(await screen.findByRole("button", { name: "Delete the data now" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText("Type acme to confirm")).toBeNull();
  });

  it("asks to reconnect when QuickBooks stopped accepting us", async () => {
    goTo("/settings");
    server(routes({ "/api/integrations/quickbooks": { ...CONNECTED, status: "needs_reauth" },
                    "/api/integrations/quickbooks/import": { ...IMPORTED, sync_error: "QuickBooks needs to be connected again.", entities: [] } }));
    render(signedIn(<Settings />));
    expect(await screen.findByText("Needs reconnecting")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reconnect QuickBooks" })).toBeTruthy();
    expect(await screen.findByText(/Keeping up to date: QuickBooks needs/)).toBeTruthy();
  });

  it("shows errors from QuickBooks actions", async () => {
    goTo("/settings");
    server(routes({ "POST /api/integrations/quickbooks/import": json({ detail: "An import is already running for this company." }, 409) }));
    render(signedIn(<Settings />));
    fireEvent.click(await screen.findByRole("button", { name: "Import everything again" }));
    expect(await screen.findByText("An import is already running for this company.")).toBeTruthy();
  });

  it("explains an unexpected failure", async () => {
    goTo("/settings");
    server(routes());
    render(signedIn(<Settings />));
    const button = await screen.findByRole("button", { name: "Import everything again" });
    vi.stubGlobal("fetch", async () => {
      throw new DOMException("Aborted", "AbortError");
    });
    fireEvent.click(button);
    expect(await screen.findByText("Something went wrong.")).toBeTruthy();
  });

  it("is read-only for everyone but the owner", async () => {
    goTo("/settings");
    const calls = server(routes());
    render(signedIn(<Settings />, SALES));
    await screen.findByText("Sandbox Trucks Ltd");
    expect(screen.queryByRole("button", { name: /Import|Disconnect|Connect/ })).toBeNull();
    expect((await screen.findByLabelText("Time zone")).hasAttribute("disabled")).toBe(true);
    expect(screen.queryByRole("region", { name: "Team" })).toBeNull();
    expect(callsTo(calls, "/api/users")).toHaveLength(0);
  });

  it("shows when the connection status can't load", async () => {
    goTo("/settings");
    server(routes({ "/api/integrations/quickbooks": json({ detail: "Nope." }, 500), "/api/company": json({ detail: "Nope." }, 500),
                    "/api/users": json({ detail: "Nope." }, 500) }));
    render(signedIn(<Settings />));
    await waitFor(() =>
      expect(screen.getAllByRole("alert").filter((a) => a.textContent === "Nope.")).toHaveLength(3),
    );
  });
});

describe("Settings: company", () => {
  it("changes the time zone", async () => {
    goTo("/settings");
    let zone = "America/Toronto";
    const calls = server(routes({
      "/api/company": () => ({ ...COMPANY, timezone: zone }),
      "PATCH /api/company": (_url: URL, call: { body: unknown }) => {
        zone = (call.body as { timezone: string }).timezone;
        return { ...COMPANY, timezone: zone };
      },
    }));
    render(signedIn(<Settings />));
    const select = (await screen.findByLabelText("Time zone")) as HTMLSelectElement;
    expect(select.value).toBe("America/Toronto");
    expect(screen.getByText(/acme\.parttrail\.app · amounts in CAD/)).toBeTruthy();
    fireEvent.change(select, { target: { value: "America/Vancouver" } });
    expect(await screen.findByText("Saved.")).toBeTruthy();
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ timezone: "America/Vancouver" });
  });

  it("keeps a time zone that isn't in the short list", async () => {
    goTo("/settings");
    server(routes({ "/api/company": { ...COMPANY, timezone: "Europe/London" } }));
    render(signedIn(<Settings />));
    const select = (await screen.findByLabelText("Time zone")) as HTMLSelectElement;
    expect(select.value).toBe("Europe/London");
  });

  it("shows a refused change", async () => {
    goTo("/settings");
    server(routes({ "PATCH /api/company": json({ detail: "Pick a time zone from the list, like America/Toronto." }, 422) }));
    render(signedIn(<Settings />));
    fireEvent.change(await screen.findByLabelText("Time zone"), { target: { value: "America/Halifax" } });
    expect(await screen.findByText(/Pick a time zone from the list/)).toBeTruthy();
  });
});

describe("Settings: team", () => {
  it("lists people and invites someone", async () => {
    goTo("/settings");
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const calls = server(routes({
      "POST /api/users/invites": { invite_url: "https://acme.parttrail.app/accept-invite#token=abc", expires_at: "2026-12-13T00:00:00Z" },
    }));
    render(signedIn(<Settings />));
    const team = await screen.findByRole("region", { name: "Team" });
    expect(await within(team).findByText("Olive Grant")).toBeTruthy();
    expect(within(team).getByText("Removed")).toBeTruthy();
    expect(within(team).getByText("Never signed in")).toBeTruthy();
    expect(within(team).getByText("2-step off")).toBeTruthy();
    const roles = within(team).getByLabelText("Role") as HTMLSelectElement;
    expect(roles.value).toBe("sales");
    expect([...roles.options].map((o) => o.value)).toEqual(["owner", "manager", "sales", "viewer"]);

    fireEvent.input(within(team).getByLabelText("Email"), { target: { value: " dev@acme.example " } });
    fireEvent.change(roles, { target: { value: "manager" } });
    fireEvent.click(within(team).getByRole("button", { name: "Create invitation" }));
    expect(await within(team).findByText("https://acme.parttrail.app/accept-invite#token=abc")).toBeTruthy();
    expect(calls.find((c) => c.url.pathname === "/api/users/invites")?.body).toEqual({ email: "dev@acme.example", role: "manager" });
    fireEvent.click(within(team).getByRole("button", { name: "Copy link" }));
    expect(await within(team).findByRole("button", { name: "Copied" })).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith("https://acme.parttrail.app/accept-invite#token=abc");
  });

  it("copes when copying isn't allowed", async () => {
    goTo("/settings");
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: async () => { throw new Error("denied"); } },
      configurable: true,
    });
    server(routes({ "POST /api/users/invites": { invite_url: "https://x/accept-invite#token=abc", expires_at: "2026-12-13T00:00:00Z" } }));
    render(signedIn(<Settings />));
    const team = await screen.findByRole("region", { name: "Team" });
    fireEvent.input(within(team).getByLabelText("Email"), { target: { value: "a@b.example" } });
    fireEvent.click(within(team).getByRole("button", { name: "Create invitation" }));
    fireEvent.click(await within(team).findByRole("button", { name: "Copy link" }));
    await waitFor(() => expect(within(team).getByRole("button", { name: "Copy link" })).toBeTruthy());
  });

  it("offers managers only the roles they may give", async () => {
    goTo("/settings");
    server(routes({ "POST /api/users/invites": json({ detail: "That email is already on the team." }, 409) }));
    render(signedIn(<Settings />, { ...OWNER, role: "manager", permissions: OWNER.permissions.filter((p) => p !== "manage_company") }));
    const team = await screen.findByRole("region", { name: "Team" });
    const roles = within(team).getByLabelText("Role") as HTMLSelectElement;
    expect([...roles.options].map((o) => o.value)).toEqual(["manager", "sales", "viewer"]);
    fireEvent.input(within(team).getByLabelText("Email"), { target: { value: "a@b.example" } });
    fireEvent.click(within(team).getByRole("button", { name: "Create invitation" }));
    expect(await within(team).findByText("That email is already on the team.")).toBeTruthy();
  });

  it("copes with a role that can't invite anyone", async () => {
    goTo("/settings");
    server(routes());
    render(signedIn(<Settings />, { ...SALES, permissions: [...SALES.permissions, "manage_users"] }));
    const team = await screen.findByRole("region", { name: "Team" });
    expect((within(team).getByLabelText("Role") as HTMLSelectElement).options).toHaveLength(0);
  });
});

describe("Settings: resetting someone's 2-step sign-in", () => {
  const TEAM = [
    PEOPLE[0],
    { id: "u3", email: "max@acme.example", full_name: "Max Chen", role: "manager", is_active: true,
      totp_enabled: true, last_login_at: null },
    { id: "u4", email: "pat@acme.example", full_name: "Pat Lee", role: "owner", is_active: true,
      totp_enabled: true, last_login_at: null },
  ];

  it("asks first, then resets and says what happens next", async () => {
    goTo("/settings");
    const calls = server(routes({ "/api/users": TEAM, "POST /api/users/u4/reset-2fa": new Response(null, { status: 204 }) }));
    render(signedIn(<Settings />));
    const team = await screen.findByRole("region", { name: "Team" });
    await within(team).findByText("Pat Lee");
    // Not for yourself (that's what recovery codes are for).
    expect(within(team).getAllByRole("button", { name: "Reset 2-step" })).toHaveLength(2);
    fireEvent.click(within(team).getAllByRole("button", { name: "Reset 2-step" })[1]);
    expect(within(team).getByText(/checking it's really them/)).toBeTruthy();
    expect(within(team).getByText(/set up their new phone/)).toBeTruthy();
    fireEvent.click(within(team).getByRole("button", { name: "Cancel" }));
    expect(within(team).queryByText(/checking it's really them/)).toBeNull();
    expect(callsTo(calls, "/api/users/u4/reset-2fa")).toHaveLength(0);

    fireEvent.click(within(team).getAllByRole("button", { name: "Reset 2-step" })[1]);
    fireEvent.click(within(team).getByRole("button", { name: "Reset 2-step sign-in" }));
    expect(await within(team).findByText(/Pat Lee can sign in again with their password, then set up/)).toBeTruthy();
    expect(callsTo(calls, "/api/users/u4/reset-2fa")).toHaveLength(1);
  });

  it("shows why a reset failed, and a manager can reset other managers but not owners", async () => {
    goTo("/settings");
    server(routes({ "/api/users": TEAM, "POST /api/users/u3/reset-2fa": json({ detail: "Nope." }, 403) }));
    render(signedIn(<Settings />, { ...OWNER, email: "dee@acme.example", role: "manager", permissions: OWNER.permissions.filter((p) => p !== "manage_company") }));
    const team = await screen.findByRole("region", { name: "Team" });
    await within(team).findByText("Max Chen");
    expect(within(team).getAllByRole("button", { name: "Reset 2-step" })).toHaveLength(1);
    fireEvent.click(within(team).getByRole("button", { name: "Reset 2-step" }));
    expect(within(team).getByText(/signed out everywhere\./)).toBeTruthy();
    fireEvent.click(within(team).getByRole("button", { name: "Reset 2-step sign-in" }));
    expect(await within(team).findByText("Nope.")).toBeTruthy();
  });

  it("says a manager just signs in with their password afterwards", async () => {
    goTo("/settings");
    server(routes({ "/api/users": TEAM, "POST /api/users/u3/reset-2fa": new Response(null, { status: 204 }) }));
    render(signedIn(<Settings />));
    const team = await screen.findByRole("region", { name: "Team" });
    await within(team).findByText("Max Chen");
    fireEvent.click(within(team).getAllByRole("button", { name: "Reset 2-step" })[0]);
    fireEvent.click(within(team).getByRole("button", { name: "Reset 2-step sign-in" }));
    expect(await within(team).findByText("Done. Max Chen can sign in again with their password.")).toBeTruthy();
  });
});

describe("Settings: sync now and last active", () => {
  it("asks QuickBooks for changes now", async () => {
    goTo("/settings");
    const answer = later<Response>();
    const calls = server(routes({ "POST /api/integrations/quickbooks/sync": () => answer.promise }));
    render(signedIn(<Settings />));
    const button = await screen.findByRole("button", { name: "Sync now" });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(await screen.findByRole("button", { name: "Syncing…" })).toBeTruthy();
    answer.release(json({ started: true }, 202));
    await waitFor(() => expect(screen.getByRole("button", { name: "Sync now" })).toBeTruthy());
    expect(callsTo(calls, "/api/integrations/quickbooks/sync")).toHaveLength(1);
  });

  it("says when each person was last active", async () => {
    goTo("/settings");
    const people = [{ ...PEOPLE[0]!, last_login_at: "2026-01-01T00:00:00Z", last_active_at: new Date().toISOString() }, PEOPLE[1]!];
    server(routes({ "/api/users": people }));
    render(signedIn(<Settings />));
    expect(await screen.findByText("Active just now")).toBeTruthy();
    expect(screen.getByText("Never signed in")).toBeTruthy();
  });
});
