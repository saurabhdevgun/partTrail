import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { goTo, json, OWNER, server, VIEWER } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const STATUS = { synced_up_to: null, running: false, sync_error: null, entities: [] };

describe("App", () => {
  it("shows sign-in when nobody is signed in", async () => {
    goTo("/");
    server({ "/api/auth/me": json({ detail: "Sign in" }, 401) });
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
  });

  it("greets a signed-in person", async () => {
    goTo("/");
    server({ "/api/auth/me": OWNER, "/api/integrations/quickbooks/import": STATUS });
    render(<App />);
    expect(await screen.findByRole("heading", { name: /, Olive$/ })).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Customers" }).length).toBeGreaterThan(0);
    expect(await screen.findByText("Not synced with QuickBooks yet")).toBeTruthy();
  });

  it("asks for the code when only the password was given", async () => {
    goTo("/");
    server({ "/api/auth/me": { ...OWNER, mfa_state: "pending", permissions: [] } });
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Enter your code" })).toBeTruthy();
  });

  it("asks to set up 2-step sign-in when required", async () => {
    goTo("/");
    server({
      "/api/auth/me": { ...OWNER, mfa_state: "setup_required", permissions: [] },
      "POST /api/auth/2fa/setup": { secret: "ABC", otpauth_uri: "otpauth://x" },
    });
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Set up 2-step sign-in" })).toBeTruthy();
  });

  it("explains when the server can't be reached, and retries", async () => {
    goTo("/");
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("offline");
    });
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toContain("Can't reach PartTrail");
    server({ "/api/auth/me": json({ detail: "x" }, 401) });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
  });

  it("treats an unexpected answer as offline", async () => {
    goTo("/");
    vi.stubGlobal("fetch", async () => {
      throw new DOMException("Aborted", "AbortError");
    });
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toBe("Can't reach PartTrail.");
  });

  it("signs out from the account menu", async () => {
    goTo("/customers");
    const calls = server({
      "/api/auth/me": OWNER,
      "/api/integrations/quickbooks/import": STATUS,
      "/api/customers": { customers: [], total: 0, counts: { all: 0, owes: 0, special_prices: 0, quiet: 0 } },
      "POST /api/auth/logout": new Response(null, { status: 204 }),
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Account: Olive Grant" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
    expect(calls.some((c) => c.method === "POST" && c.url.pathname === "/api/auth/logout")).toBe(true);
    expect(window.location.pathname).toBe("/");
  });

  it("returns to sign-in when the session ends", async () => {
    goTo("/customers");
    server({
      "/api/auth/me": OWNER,
      "/api/integrations/quickbooks/import": STATUS,
      "/api/customers": json({ detail: "expired" }, 401),
    });
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
  });

  it("opens the invitation screen from an invitation link", async () => {
    goTo(`/accept-invite#token=${"x".repeat(30)}`);
    server({});
    render(<App />);
    expect(screen.getByRole("heading", { name: "Join your team on PartTrail" })).toBeTruthy();
  });

  it.each([
    ["/parts", "Parts"],
    ["/settings", "Settings"],
    ["/nowhere", "Page not found"],
  ])("routes %s", async (path, heading) => {
    goTo(path);
    server({ "/api/auth/me": OWNER, "/api/integrations/quickbooks/import": STATUS });
    render(<App />);
    expect(await screen.findByRole("heading", { level: 1, name: heading })).toBeTruthy();
  });

  it("opens a part page", async () => {
    goTo("/parts/abc");
    server({ "/api/auth/me": OWNER, "/api/integrations/quickbooks/import": STATUS,
             "/api/parts/abc": json({ detail: "No such part." }, 404) });
    render(<App />);
    expect((await screen.findByRole("alert")).textContent).toBe("No such part.");
  });

  it("hides what a role can't use", async () => {
    goTo("/");
    server({ "/api/auth/me": VIEWER, "/api/integrations/quickbooks/import": STATUS });
    render(<App />);
    await screen.findByRole("heading", { name: /, Vic$/ });
    expect(screen.queryAllByRole("link", { name: "Customers" })).toHaveLength(0);
    expect(screen.getAllByRole("link", { name: "Parts" }).length).toBeGreaterThan(0);
  });

  it("closes the account menu when clicking elsewhere", async () => {
    goTo("/");
    server({ "/api/auth/me": OWNER, "/api/integrations/quickbooks/import": STATUS });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Account: Olive Grant" }));
    expect(screen.getByRole("menu")).toBeTruthy();
    fireEvent.click(screen.getByRole("menu"));
    expect(screen.getByRole("menu")).toBeTruthy();
    fireEvent.click(document.body);
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  });

  it("strips a trailing slash", async () => {
    goTo("/customers/");
    server({
      "/api/auth/me": OWNER,
      "/api/integrations/quickbooks/import": { ...STATUS, synced_up_to: new Date().toISOString() },
      "/api/customers": { customers: [], total: 0, counts: { all: 0, owes: 0, special_prices: 0, quiet: 0 } },
    });
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Customers" })).toBeTruthy();
    expect(await screen.findByText(/Synced just now/)).toBeTruthy();
  });
});
