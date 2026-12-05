import { cleanup, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, describe, expect, it } from "vitest";
import { checkHealth } from "../src/api";
import { App } from "../src/App";

const ok = (body: unknown) =>
  (async () => new Response(JSON.stringify(body), { status: 200 })) as unknown as typeof fetch;
const fail = (async () => {
  throw new TypeError("network down");
}) as unknown as typeof fetch;

afterEach(cleanup);

describe("checkHealth", () => {
  it("is online when the server says ok", async () => {
    expect(await checkHealth(ok({ status: "ok" }))).toBe("online");
  });

  it("is offline on an unexpected body", async () => {
    expect(await checkHealth(ok({ status: "down" }))).toBe("offline");
  });

  it("is offline on an HTTP error", async () => {
    const err = (async () => new Response("", { status: 503 })) as unknown as typeof fetch;
    expect(await checkHealth(err)).toBe("offline");
  });

  it("is offline when the network fails", async () => {
    expect(await checkHealth(fail)).toBe("offline");
  });
});

describe("App", () => {
  it("shows the product name as the main heading", () => {
    render(<App fetcher={ok({ status: "ok" })} />);
    expect(screen.getByRole("heading", { level: 1, name: "PartTrail" })).toBeTruthy();
  });

  it("announces when the server is connected", async () => {
    render(<App fetcher={ok({ status: "ok" })} />);
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Connected"));
  });

  it("tells the user when the server can't be reached", async () => {
    render(<App fetcher={fail} />);
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toContain("Can't reach the server"),
    );
  });
});
