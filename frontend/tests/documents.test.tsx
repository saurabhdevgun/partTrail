import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Documents, size, statusPill } from "../src/screens/Documents";
import { type Call, callsTo, json, server, signedIn } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const DOC = {
  id: "d-1",
  filename: "petro-canada-dec04.jpg",
  file_type: "jpeg",
  size_bytes: 1_250_000,
  status: "read",
  guess: "expense",
  uploaded_by_name: "Olive Grant",
  created_at: "2026-12-04T12:42:00Z",
  error: null,
  post_status: null,
};

describe("the uploads list", () => {
  it("lists each upload with what it is and where it stands", async () => {
    server({
      "/api/documents": [
        DOC,
        { ...DOC, id: "d-2", filename: "stock.xlsx", file_type: "xlsx", guess: null, size_bytes: 900, uploaded_by_name: null, status: "failed" },
        { ...DOC, id: "d-3", filename: "fleetline.pdf", guess: "bill", post_status: "posted" },
      ],
    });
    render(signedIn(<Documents />));
    const list = await screen.findByRole("region", { name: "Uploads" });
    const first = await within(list).findByRole("link", { name: /petro-canada-dec04\.jpg/ });
    expect(first.getAttribute("href")).toBe("/documents/d-1");
    expect(first.textContent).toContain("Expense · 1.2 MB · Olive Grant");
    expect(within(first).getByText("Waiting for review")).toBeTruthy();
    const second = within(list).getByRole("link", { name: /stock\.xlsx/ });
    expect(second.textContent).toContain("XLSX · 900 B ·");
    expect(within(second).getByText("Couldn't read")).toBeTruthy();
    expect(within(list).getByText("In QuickBooks")).toBeTruthy();
  });

  it("says when there is nothing yet, or the list can't load", async () => {
    server({ "/api/documents": [] });
    render(signedIn(<Documents />));
    expect(await screen.findByText("Nothing uploaded yet.")).toBeTruthy();
    cleanup();
    server({ "/api/documents": json({ detail: "Your role can't see this." }, 403) });
    render(signedIn(<Documents />));
    expect((await screen.findByRole("alert")).textContent).toBe("Your role can't see this.");
  });

  it("uploads chosen and dropped files one by one, and says how each went", async () => {
    let n = 0;
    const calls = server({
      "GET /api/documents": [],
      "POST /api/documents": () => {
        n += 1;
        if (n === 1) return json({ id: "d-7", status: "received", duplicate: false }, 201);
        if (n === 2) return json({ id: "d-1", status: "read", duplicate: true }, 201);
        return json({ detail: "This kind of file can't be read." }, 415);
      },
    });
    render(signedIn(<Documents />));
    await screen.findByText("Nothing uploaded yet.");
    const a = new File(["a"], "a.jpg", { type: "image/jpeg" });
    const b = new File(["b"], "b.pdf", { type: "application/pdf" });
    fireEvent.change(screen.getByLabelText("Choose files"), { target: { files: [a, b] } });
    expect(await screen.findByText("a.jpg uploaded. Reading it now.")).toBeTruthy();
    const duplicate = await screen.findByText(/b\.pdf was uploaded before\./);
    expect(within(duplicate).getByRole("link", { name: "Open it" }).getAttribute("href")).toBe("/documents/d-1");

    const zone = screen.getByText("Drop receipts, bills, invoices or parts lists here").parentElement!;
    fireEvent.dragOver(zone);
    expect(zone.className).toContain("border-accent");
    fireEvent.dragLeave(zone);
    expect(zone.className).not.toContain("border-accent");
    const c = new File(["c"], "c.docx");
    fireEvent.drop(zone, { dataTransfer: { files: [c] } });
    expect((await screen.findByRole("alert")).textContent).toBe("c.docx: This kind of file can't be read.");
    expect(callsTo(calls, "/api/documents").filter((x: Call) => x.method === "POST")).toHaveLength(3);
    await waitFor(() => expect(callsTo(calls, "/api/documents").filter((x) => x.method === "GET").length).toBeGreaterThanOrEqual(3));
  });

  it("a drop with no files does nothing", async () => {
    const calls = server({ "GET /api/documents": [] });
    render(signedIn(<Documents />));
    await screen.findByText("Nothing uploaded yet.");
    const zone = screen.getByText("Drop receipts, bills, invoices or parts lists here").parentElement!;
    fireEvent.drop(zone);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
  });

  it("checks again while files are being read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let reads = 0;
    const calls = server({
      "/api/documents": () => {
        reads += 1;
        return [{ ...DOC, status: reads === 1 ? "reading" : "read" }];
      },
    });
    render(signedIn(<Documents />));
    expect(await screen.findByText("Reading…")).toBeTruthy();
    await vi.advanceTimersByTimeAsync(2100);
    expect(await screen.findByText("Waiting for review")).toBeTruthy();
    await vi.advanceTimersByTimeAsync(4100);
    expect(callsTo(calls, "/api/documents")).toHaveLength(2);
  });

  it("network failures during upload are explained", async () => {
    server({ "GET /api/documents": [] });
    const real = globalThis.fetch;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (init?.method === "POST") throw new TypeError("offline");
      return real(input, init);
    }));
    render(signedIn(<Documents />));
    await screen.findByText("Nothing uploaded yet.");
    fireEvent.change(screen.getByLabelText("Choose files"), { target: { files: [new File(["a"], "a.png")] } });
    expect((await screen.findByRole("alert")).textContent).toContain("Can't reach PartTrail");
  });
});

describe("helpers", () => {
  it("sizes and status labels", () => {
    expect(size(12)).toBe("12 B");
    expect(size(2048)).toBe("2 KB");
    expect(size(5 * 1024 * 1024)).toBe("5.0 MB");
    expect(statusPill({ status: "received", post_status: null }).label).toBe("Reading…");
    expect(statusPill({ status: "read", post_status: "posting" }).label).toBe("Sending…");
    expect(statusPill({ status: "read", post_status: "failed" })).toEqual({ tone: "danger", label: "Not sent" });
  });
});
