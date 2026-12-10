import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AcceptInvite, inviteToken } from "../src/screens/AcceptInvite";
import { SignIn, groupKey } from "../src/screens/SignIn";
import { goTo, json, server } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function type(label: string | RegExp, text: string) {
  fireEvent.input(screen.getByLabelText(label), { target: { value: text } });
}

describe("SignIn", () => {
  it("signs in with a password", async () => {
    const calls = server({ "POST /api/auth/login": { status: "ok", csrf_token: "t" } });
    const done = vi.fn();
    render(<SignIn onSignedIn={done} />);
    type("Email", " olive@acme.example ");
    type("Password", "correct horse battery");
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(done).toHaveBeenCalledOnce());
    expect(calls[0].body).toEqual({ email: "olive@acme.example", password: "correct horse battery" });
  });

  it("asks for the code next when 2-step sign-in is on", async () => {
    const calls = server({
      "POST /api/auth/login": { status: "mfa_required", csrf_token: "t" },
      "POST /api/auth/login/verify": { status: "ok", csrf_token: "t" },
    });
    const done = vi.fn();
    render(<SignIn onSignedIn={done} />);
    type("Email", "olive@acme.example");
    type("Password", "pw");
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Enter your code" })).toBeTruthy();
    type("6-digit code", "123 456");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(done).toHaveBeenCalledOnce());
    expect(calls[1].body).toEqual({ code: "123456" });
  });

  it("walks through setting up 2-step sign-in", async () => {
    server({
      "POST /api/auth/login": { status: "mfa_setup_required", csrf_token: "t" },
      "POST /api/auth/2fa/setup": { secret: "JBSWY3DPEHPK3PXP", otpauth_uri: "otpauth://totp/x" },
      "POST /api/auth/2fa/enable": { status: "ok", csrf_token: "t" },
    });
    const done = vi.fn();
    render(<SignIn onSignedIn={done} />);
    type("Email", "olive@acme.example");
    type("Password", "pw");
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("JBSW Y3DP EHPK 3PXP")).toBeTruthy();
    expect(screen.getByRole("img", { name: /QR code/ })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Open in my authenticator app" }).getAttribute("href")).toBe(
      "otpauth://totp/x",
    );
    type("6-digit code", "654321");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(done).toHaveBeenCalledOnce());
  });

  it("shows a scannable QR code and copies the key without spaces", async () => {
    const secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP";
    server({
      "POST /api/auth/2fa/setup": { secret, otpauth_uri: `otpauth://totp/PartTrail:olive?secret=${secret}` },
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    render(<SignIn startAt="setup" onSignedIn={() => {}} />);
    const qr = await screen.findByRole("img", { name: /QR code/ });
    expect(qr.querySelector("path")?.getAttribute("d")).toMatch(/^M\d/);
    expect(screen.getByLabelText("Setup key").textContent).toBe("JBSW Y3DP EHPK 3PXP JBSW Y3DP EHPK 3PXP");
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(secret));
    expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();
  });

  it("shows the recovery codes once 2-step sign-in is on, and waits until they're saved", async () => {
    const codes = ["abcd-efgh-jkmn", "pqrs-tuvw-xyz2"];
    server({
      "POST /api/auth/2fa/setup": { secret: "JBSWY3DPEHPK3PXP", otpauth_uri: "otpauth://totp/x" },
      "POST /api/auth/2fa/enable": { status: "ok", csrf_token: "t", recovery_codes: codes },
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    const done = vi.fn();
    render(<SignIn startAt="setup" onSignedIn={done} />);
    await screen.findByLabelText("Setup key");
    type("6-digit code", "654321");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("heading", { name: "Save your recovery codes" })).toBeTruthy();
    expect(screen.getByRole("list", { name: "Recovery codes" }).textContent).toBe(codes.join(""));
    fireEvent.click(screen.getByRole("button", { name: "Copy codes" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("abcd-efgh-jkmn\npqrs-tuvw-xyz2"));
    const go = screen.getByRole("button", { name: "Continue" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText("I've saved my recovery codes"));
    expect(go.disabled).toBe(false);
    fireEvent.click(go);
    expect(done).toHaveBeenCalledOnce();
  });

  it("signs in with a recovery code, then sets up the new phone", async () => {
    const calls = server({
      "POST /api/auth/login": { status: "mfa_required", csrf_token: "t" },
      "POST /api/auth/login/verify": { status: "mfa_setup_required", csrf_token: "t" },
      "POST /api/auth/2fa/setup": { secret: "JBSWY3DPEHPK3PXP", otpauth_uri: "otpauth://totp/x" },
    });
    render(<SignIn onSignedIn={() => {}} />);
    type("Email", "olive@acme.example");
    type("Password", "pw");
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    fireEvent.click(await screen.findByRole("button", { name: "Lost your phone? Use a recovery code" }));
    expect(screen.queryByLabelText("6-digit code")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Use the code from my app instead" }));
    expect(screen.getByLabelText("6-digit code")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Lost your phone? Use a recovery code" }));
    type("Recovery code", " abcd-efgh-jkmn ");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("heading", { name: "Set up 2-step sign-in" })).toBeTruthy();
    expect(calls[1].body).toEqual({ code: "abcd-efgh-jkmn" });
    expect(await screen.findByLabelText("Setup key")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /recovery code/ })).toBeNull();
  });

  it("groups a key in fours", () => {
    expect(groupKey("ABCDEFGHIJ")).toBe("ABCD EFGH IJ");
    expect(groupKey("ABCDEFGH")).toBe("ABCD EFGH");
    expect(groupKey("AB CD")).toBe("ABCD");
  });

  it("can start at the code step", () => {
    server({});
    render(<SignIn startAt="code" onSignedIn={() => {}} />);
    expect(screen.getByRole("heading", { name: "Enter your code" })).toBeTruthy();
  });

  it("shows what went wrong", async () => {
    server({ "POST /api/auth/login": json({ detail: "Wrong email or password." }, 401) });
    const done = vi.fn();
    render(<SignIn onSignedIn={done} />);
    type("Email", "olive@acme.example");
    type("Password", "nope");
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Wrong email or password.");
    expect(done).not.toHaveBeenCalled();
  });

  it("explains an unexpected failure", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new DOMException("Aborted", "AbortError");
    });
    render(<SignIn onSignedIn={() => {}} />);
    type("Email", "a@b.example");
    type("Password", "x");
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Something went wrong.");
  });

  it("shows a setup error instead of hanging", async () => {
    server({ "POST /api/auth/2fa/setup": json({ detail: "Too many tries." }, 429) });
    render(<SignIn startAt="setup" onSignedIn={() => {}} />);
    expect(screen.getByRole("heading", { name: "Set up 2-step sign-in" })).toBeTruthy();
    expect((await screen.findByRole("alert")).textContent).toBe("Too many tries.");
    expect(screen.queryByText("Preparing your key…")).toBeNull();
  });
});

describe("AcceptInvite", () => {
  const TOKEN = "t".repeat(30);

  it("reads the token from the link", () => {
    expect(inviteToken(`#token=${TOKEN}`)).toBe(TOKEN);
    expect(inviteToken("#token=short")).toBeNull();
    expect(inviteToken("")).toBeNull();
  });

  it("joins and forgets the token", async () => {
    goTo(`/accept-invite#token=${TOKEN}`);
    const calls = server({ "POST /api/auth/accept-invite": { status: "ok", must_set_up_2fa: false } });
    const joined = vi.fn();
    render(<AcceptInvite onJoined={joined} />);
    type("Your name", " Sam Ruiz ");
    type("Choose a password", "a long enough password");
    fireEvent.click(screen.getByRole("button", { name: "Join" }));
    await waitFor(() => expect(joined).toHaveBeenCalledOnce());
    expect(calls[0].body).toEqual({ token: TOKEN, full_name: "Sam Ruiz", password: "a long enough password" });
    expect(window.location.hash).toBe("");
    expect(window.location.pathname).toBe("/");
  });

  it("shows why joining failed", async () => {
    goTo(`/accept-invite#token=${TOKEN}`);
    server({ "POST /api/auth/accept-invite": json({ detail: "This invitation has expired." }, 400) });
    render(<AcceptInvite onJoined={() => {}} />);
    type("Your name", "Sam");
    type("Choose a password", "a long enough password");
    fireEvent.click(screen.getByRole("button", { name: "Join" }));
    expect((await screen.findByRole("alert")).textContent).toBe("This invitation has expired.");
  });

  it("explains an unexpected failure", async () => {
    goTo(`/accept-invite#token=${TOKEN}`);
    vi.stubGlobal("fetch", async () => {
      throw new DOMException("Aborted", "AbortError");
    });
    render(<AcceptInvite onJoined={() => {}} />);
    type("Your name", "Sam");
    type("Choose a password", "a long enough password");
    fireEvent.click(screen.getByRole("button", { name: "Join" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Something went wrong.");
  });

  it("says when the link is incomplete", () => {
    goTo("/accept-invite");
    render(<AcceptInvite onJoined={() => {}} />);
    expect(screen.getByRole("alert").textContent).toContain("incomplete");
    expect(screen.queryByRole("button", { name: "Join" })).toBeNull();
  });
});
