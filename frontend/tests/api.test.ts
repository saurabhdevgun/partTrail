import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, csrfToken, onSignedOut, query } from "../src/lib/api";
import { json, server } from "./helpers";

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "pt_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
  onSignedOut(() => {});
});

describe("csrfToken", () => {
  it("reads the token from either cookie name", () => {
    expect(csrfToken("a=1; pt_csrf=abc%3D; b=2")).toBe("abc=");
    expect(csrfToken("__Host-pt_csrf=xyz")).toBe("xyz");
  });

  it("is null without the cookie", () => {
    expect(csrfToken("a=1; broken; pt_session=s")).toBeNull();
  });
});

describe("query", () => {
  it("keeps only values that are set", () => {
    expect(query({ q: "bc 3030", limit: 50, offset: 0, empty: "", none: null, off: false, on: true })).toBe(
      "?q=bc+3030&limit=50&offset=0&on=true",
    );
    expect(query({ q: undefined })).toBe("");
  });
});

describe("api", () => {
  it("gets JSON", async () => {
    const calls = server({ "/api/thing": { ok: 1 } });
    expect(await api("/api/thing")).toEqual({ ok: 1 });
    expect(calls[0].headers["X-CSRF-Token"]).toBeUndefined();
  });

  it("sends changes as JSON with the CSRF token", async () => {
    document.cookie = "pt_csrf=token-1; path=/";
    const calls = server({ "POST /api/thing": { saved: true } });
    expect(await api("/api/thing", { method: "POST", body: { a: 1 } })).toEqual({ saved: true });
    expect(calls[0].body).toEqual({ a: 1 });
    expect(calls[0].headers["X-CSRF-Token"]).toBe("token-1");
    expect(calls[0].headers["Content-Type"]).toBe("application/json");
  });

  it("sends changes without a token when there is none", async () => {
    const calls = server({ "POST /api/thing": { ok: true } });
    await api("/api/thing", { method: "POST" });
    expect(calls[0].headers["X-CSRF-Token"]).toBeUndefined();
  });

  it("returns nothing for 204", async () => {
    server({ "/api/gone": new Response(null, { status: 204 }) });
    expect(await api("/api/gone", { method: "DELETE" })).toBeUndefined();
  });

  it("reports an ended session", async () => {
    const ended = vi.fn();
    onSignedOut(ended);
    server({ "/api/me": json({ detail: "Sign in" }, 401) });
    await expect(api("/api/me")).rejects.toMatchObject({ status: 401, message: "Please sign in again." });
    expect(ended).toHaveBeenCalledOnce();
  });

  it("leaves a wrong password to the sign-in screen", async () => {
    const ended = vi.fn();
    onSignedOut(ended);
    server({ "/api/auth/login": json({ detail: "Wrong email or password." }, 401) });
    await expect(api("/api/auth/login", { method: "POST", expectSignedOut: true })).rejects.toMatchObject({
      status: 401,
      message: "Wrong email or password.",
    });
    expect(ended).not.toHaveBeenCalled();
  });

  it.each([
    [json({ detail: [{ loc: ["q"] }] }, 422), "Please check what you typed."],
    [json({}, 403), "Your role can't see this."],
    [json({ detail: 5 }, 404), "That isn't here any more."],
    [new Response("oops", { status: 500 }), "Something went wrong (500). Please try again."],
  ])("explains errors in plain words", async (response, message) => {
    server({ "/api/x": response });
    const error = await api("/api/x").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).message).toBe(message);
  });

  it("explains a network failure", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("Failed to fetch");
    });
    await expect(api("/api/x")).rejects.toMatchObject({ status: 0 });
  });

  it("passes on a cancelled request", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new DOMException("Aborted", "AbortError");
    });
    await expect(api("/api/x")).rejects.toMatchObject({ name: "AbortError" });
  });
});
