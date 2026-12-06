import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AiSettings, dollars } from "../src/screens/AiSettings";
import { AI_MODELS, AI_OFF, json, OWNER, SALES, server, signedIn } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function card() {
  return screen.findByRole("region", { name: "AI assistant" });
}

describe("AI settings", () => {
  it("is off until the owner turns it on and agrees", async () => {
    let saved: Record<string, unknown> = {};
    const calls = server({
      "/api/ai/settings": () => ({ ...AI_OFF, ...saved }),
      "/api/ai/models": AI_MODELS,
      "PUT /api/ai/settings": (_url: URL, call: { body: unknown }) => {
        const body = call.body as Record<string, unknown>;
        saved = { enabled: body.enabled, model: body.model, consented_at: "2026-12-06T18:00:00Z" };
        return { ...AI_OFF, ...saved };
      },
    });
    render(signedIn(<AiSettings />));
    const region = await card();
    expect(await within(region).findByText(/Off · Claude Sonnet 5\.5 from Anthropic Claude · PartTrail's key/)).toBeTruthy();
    expect(within(region).getByText(/This month: 0 calls · US\$0\.00 of US\$25\.00 limit/)).toBeTruthy();

    fireEvent.click(within(region).getByLabelText("Turn on the AI assistant"));
    const save = within(region).getByRole("button", { name: "Save" });
    expect(save.hasAttribute("disabled")).toBe(true);
    fireEvent.click(within(region).getByRole("checkbox", { name: /I agree/ }));
    fireEvent.change(within(region).getByLabelText("Model"), { target: { value: "claude-haiku-5-5" } });
    fireEvent.click(save);
    expect(await within(region).findByText("Saved.")).toBeTruthy();
    const put = calls.find((c) => c.method === "PUT");
    expect(put?.body).toEqual({
      enabled: true,
      provider: "anthropic",
      model: "claude-haiku-5-5",
      key_source: "platform",
      own_key: null,
      monthly_limit_usd: "25.00",
      accept_terms: true,
    });
    expect(await within(region).findByText(/^On · Claude Haiku 5\.5/)).toBeTruthy();
  });

  it("uses the company's own key for a provider PartTrail doesn't pay for", async () => {
    const calls = server({
      "/api/ai/settings": { ...AI_OFF, enabled: true, consented_at: "2026-12-06T18:00:00Z" },
      "/api/ai/models": AI_MODELS,
      "PUT /api/ai/settings": AI_OFF,
    });
    render(signedIn(<AiSettings />));
    const region = await card();
    fireEvent.change(await within(region).findByLabelText("Provider"), { target: { value: "openai" } });
    const platform = within(region).getByRole("radio", { name: /PartTrail's key/ });
    expect(platform.hasAttribute("disabled")).toBe(true);
    expect(within(region).getByText(/not offered for this provider/)).toBeTruthy();
    expect((within(region).getByRole("radio", { name: /Our own OpenAI key/ }) as HTMLInputElement).checked).toBe(true);
    fireEvent.input(within(region).getByLabelText("Your OpenAI API key"), { target: { value: " sk-own-1234 " } });
    fireEvent.click(within(region).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(calls.find((c) => c.method === "PUT")?.body).toMatchObject({
      provider: "openai",
      model: "gpt-5.4",
      key_source: "own",
      own_key: "sk-own-1234",
      accept_terms: false,
    });
  });

  it("shows a saved key by its last characters only, and can switch back", async () => {
    server({
      "/api/ai/settings": { ...AI_OFF, key_source: "own", own_key_provider: "anthropic", own_key_hint: "9f2a" },
      "/api/ai/models": AI_MODELS,
    });
    render(signedIn(<AiSettings />));
    const region = await card();
    expect(await within(region).findByText(/A key ending in 9f2a is saved/)).toBeTruthy();
    expect(within(region).getByText(/your company's key/)).toBeTruthy();
    expect((within(region).getByLabelText("Your Anthropic Claude API key") as HTMLInputElement).placeholder).toBe("•••• 9f2a");
    fireEvent.click(within(region).getByRole("radio", { name: /PartTrail's key/ }));
    expect(within(region).getByLabelText("Monthly spending limit (US dollars)")).toBeTruthy();
    fireEvent.input(within(region).getByLabelText("Monthly spending limit (US dollars)"), { target: { value: "40" } });
  });

  it("tests the connection", async () => {
    server({
      "/api/ai/settings": AI_OFF,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/test": { ok: true, model: "claude-sonnet-5-5", duration_ms: 840 },
    });
    render(signedIn(<AiSettings />));
    const region = await card();
    fireEvent.click(await within(region).findByRole("button", { name: "Test connection" }));
    expect(await within(region).findByText("Working: claude-sonnet-5-5 answered in 0.8 s.")).toBeTruthy();
  });

  it("explains a failed test or save", async () => {
    server({
      "/api/ai/settings": AI_OFF,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/test": json({ detail: "The AI provider refused the key. Check it in Settings." }, 502),
    });
    render(signedIn(<AiSettings />));
    const region = await card();
    fireEvent.click(await within(region).findByRole("button", { name: "Test connection" }));
    expect(await within(region).findByText(/refused the key/)).toBeTruthy();
    vi.stubGlobal("fetch", async () => {
      throw new DOMException("Aborted", "AbortError");
    });
    fireEvent.submit(within(region).getByRole("button", { name: "Save" }).closest("form")!);
    expect(await within(region).findByText("Something went wrong.")).toBeTruthy();
  });

  it("is read-only for everyone else", async () => {
    server({
      "/api/ai/settings": { ...AI_OFF, enabled: true, monthly_limit_usd: null, usage_this_month: null, model: "unknown-model", provider: "xai" },
      "/api/ai/models": AI_MODELS,
    });
    render(signedIn(<AiSettings />, SALES));
    const region = await card();
    expect(await within(region).findByText(/On · unknown-model from xai/)).toBeTruthy();
    expect(within(region).queryByRole("button")).toBeNull();
    expect(within(region).queryByText(/This month/)).toBeNull();
  });

  it("explains when settings can't load", async () => {
    server({ "/api/ai/settings": json({ detail: "Nope." }, 500), "/api/ai/models": AI_MODELS });
    render(signedIn(<AiSettings />, OWNER));
    expect((await screen.findByRole("alert")).textContent).toBe("Nope.");
  });

  it("formats US dollars", () => {
    expect(dollars("4.1")).toBe("US$4.10");
    expect(dollars(null)).toBe("—");
  });

  it("counts a single call in the singular, and hides the limit for own keys", async () => {
    server({
      "/api/ai/settings": { ...AI_OFF, key_source: "own", own_key_provider: "anthropic", own_key_hint: "1111",
                            usage_this_month: { calls: 1, cost_usd: "0.003", platform_cost_usd: "0" } },
      "/api/ai/models": AI_MODELS,
    });
    render(signedIn(<AiSettings />));
    const region = await card();
    expect(await within(region).findByText(/^This month: 1 call · US\$0\.00$/)).toBeTruthy();
  });
});
