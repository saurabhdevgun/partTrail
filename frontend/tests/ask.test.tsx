import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Ask } from "../src/screens/Ask";
import { AI_MODELS, AI_OFF, type Call, callsTo, goTo, json, OWNER, server, signedIn, VIEWER } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  goTo("/");
});

const ON = { ...AI_OFF, enabled: true };

const OWES = {
  route: "data",
  answer: "Two customers owe you money.",
  sql: "SELECT customer, balance FROM ai.open_invoices",
  table: {
    columns: ["customer", "open_balance"],
    rows: [
      ["Ridgeway Haulage", "6120.00"],
      ["Maple Freight", null],
    ],
    truncated: false,
  },
};

describe("Ask PartTrail", () => {
  it("answers a suggested question with a table and how it was worked out", async () => {
    const calls = server({ "/api/ai/settings": ON, "/api/ai/models": AI_MODELS, "POST /api/ai/ask": OWES });
    render(signedIn(<Ask />));
    expect(await screen.findByText("Claude Sonnet 5.5")).toBeTruthy();
    expect(screen.getByRole("link", { name: "change" }).getAttribute("href")).toBe("/settings");

    fireEvent.click(screen.getByRole("button", { name: "Who owes me money?" }));
    expect(await screen.findByText("Two customers owe you money.")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "open balance" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "Ridgeway Haulage" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "—" })).toBeTruthy();
    expect(screen.getByText("How I worked this out")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Who owes me money?" })).toBeNull();
    const ask = callsTo(calls, "/api/ai/ask")[0] as Call;
    expect(ask.body).toEqual({ question: "Who owes me money?", history: [] });
  });

  it("sends the conversation so far with a follow-up", async () => {
    const calls = server({
      "/api/ai/settings": ON,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/ask": (_u: URL, call: Call) =>
        (call.body as { question: string }).question === "and Maple?"
          ? { route: "data", answer: "Maple owes nothing.", sql: null, table: null }
          : OWES,
    });
    render(signedIn(<Ask />));
    const box = screen.getByLabelText("Your question");
    const send = screen.getByRole("button", { name: "Send" });
    expect(send.hasAttribute("disabled")).toBe(true);
    fireEvent.input(box, { target: { value: "Who owes me?" } });
    fireEvent.submit(box.closest("form")!);
    expect(await screen.findByText("Two customers owe you money.")).toBeTruthy();
    fireEvent.input(box, { target: { value: "and Maple?" } });
    fireEvent.click(send);
    expect(await screen.findByText("Maple owes nothing.")).toBeTruthy();
    const second = callsTo(calls, "/api/ai/ask")[1] as Call;
    expect(second.body).toEqual({
      question: "and Maple?",
      history: [
        { role: "user", content: "Who owes me?" },
        { role: "assistant", content: "Two customers owe you money." },
      ],
    });
  });

  it("says when there are more rows than shown", async () => {
    const rows = Array.from({ length: 60 }, (_, i) => [`Part ${i}`]);
    server({
      "/api/ai/settings": ON,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/ask": { route: "data", answer: "Lots.", sql: null, table: { columns: ["part"], rows, truncated: true } },
    });
    render(signedIn(<Ask />));
    fireEvent.click(screen.getByRole("button", { name: "Which parts are below their reorder point?" }));
    expect(await screen.findByText(/Showing the first 50 rows \(there are more\)/)).toBeTruthy();
    expect(screen.getAllByRole("row")).toHaveLength(51);
  });

  it("shows refusals plainly and errors as alerts", async () => {
    let n = 0;
    server({
      "/api/ai/settings": AI_OFF,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/ask": () =>
        n++ === 0
          ? { route: "off_topic", answer: "Sorry, I can only help with your business.", sql: null, table: null }
          : json({ detail: "The AI assistant is off." }, 409),
    });
    render(signedIn(<Ask />));
    expect(await screen.findByText("AI is off")).toBeTruthy();
    const box = screen.getByLabelText("Your question");
    fireEvent.input(box, { target: { value: "Write me a poem" } });
    fireEvent.submit(box.closest("form")!);
    expect(await screen.findByText("Sorry, I can only help with your business.")).toBeTruthy();
    fireEvent.input(box, { target: { value: "Revenue?" } });
    fireEvent.submit(box.closest("form")!);
    expect((await screen.findByRole("alert")).textContent).toBe("The AI assistant is off.");
  });

  it("a non-API failure still reads as a message", async () => {
    server({ "/api/ai/settings": ON, "/api/ai/models": AI_MODELS });
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).includes("/api/ai/ask")) throw new TypeError("boom");
      return json(String(input).includes("models") ? AI_MODELS : ON);
    }));
    render(signedIn(<Ask />));
    fireEvent.click(screen.getByRole("button", { name: "How much came in this month?" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Can't reach PartTrail");
  });

  it("an attached receipt is uploaded and opened for review", async () => {
    const calls = server({
      "/api/ai/settings": ON,
      "/api/ai/models": AI_MODELS,
      "POST /api/documents": json({ id: "d-9", status: "received", duplicate: false }, 201),
    });
    render(signedIn(<Ask />));
    const file = new File(["%PDF-1.7"], "fleetline inv.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText("Attach a receipt, PDF, Excel or CSV file"), { target: { files: [file] } });
    await waitFor(() => expect(window.location.pathname).toBe("/documents/d-9"));
    const upload = callsTo(calls, "/api/documents")[0] as Call;
    expect(upload.headers["X-File-Name"]).toBe("fleetline%20inv.pdf");
    expect(upload.headers["Content-Type"]).toBe("application/pdf");
    expect(upload.body).toBe(file);
  });

  it("an upload that fails says why", async () => {
    server({
      "/api/ai/settings": ON,
      "/api/ai/models": AI_MODELS,
      "POST /api/documents": json({ detail: "Files can be up to 15 MB." }, 413),
    });
    render(signedIn(<Ask />));
    fireEvent.click(screen.getByRole("button", { name: /Attach/ }));
    const file = new File(["x"], "big.png");
    fireEvent.change(screen.getByLabelText("Attach a receipt, PDF, Excel or CSV file"), { target: { files: [file] } });
    expect((await screen.findByRole("alert")).textContent).toBe("Files can be up to 15 MB.");
  });

  it("people who can't upload get no attach button, and others no settings link", async () => {
    server({ "/api/ai/settings": ON, "/api/ai/models": AI_MODELS });
    render(signedIn(<Ask />, { ...VIEWER, permissions: ["use_assistant"] }));
    expect(await screen.findByText("Claude Sonnet 5.5")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Attach/ })).toBeNull();
    expect(screen.queryByRole("link", { name: "change" })).toBeNull();
    expect(OWNER.permissions).toContain("upload_documents");
  });
});

describe("Ask PartTrail: where an answer came from", () => {
  it("names the data used and how fresh it is", async () => {
    const synced = new Date(Date.now() - 4 * 60_000).toISOString();
    server({
      "/api/ai/settings": ON,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/ask": { ...OWES, sources: ["customers", "what customers owe"], synced_up_to: synced },
    });
    render(signedIn(<Ask />));
    fireEvent.click(await screen.findByRole("button", { name: "Who owes me money?" }));
    expect(await screen.findByText("From your data: customers, what customers owe · synced 4 min ago")).toBeTruthy();
  });

  it("without a sync time, only the data", async () => {
    server({
      "/api/ai/settings": ON,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/ask": { ...OWES, sources: ["parts"], synced_up_to: null },
    });
    render(signedIn(<Ask />));
    fireEvent.click(await screen.findByRole("button", { name: "Who owes me money?" }));
    expect(await screen.findByText("From your data: parts")).toBeTruthy();
  });
});
