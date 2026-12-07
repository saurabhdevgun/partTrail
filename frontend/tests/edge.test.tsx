/** What hurried people do (double-clicks, Enter held down, clicking while it's still working),
 * what slow answers look like, and the edges of every limit. */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ACCEPT, fileProblem, MAX_BYTES, MAX_FILES } from "../src/lib/files";
import { useOnce } from "../src/lib/once";
import { AcceptInvite } from "../src/screens/AcceptInvite";
import { AiSettings } from "../src/screens/AiSettings";
import { Ask } from "../src/screens/Ask";
import { Documents } from "../src/screens/Documents";
import { Review } from "../src/screens/Review";
import { Settings } from "../src/screens/Settings";
import { SignIn } from "../src/screens/SignIn";
import { AI_MODELS, AI_OFF, type Call, goTo, json, later, OWNER, server, settle, signedIn } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  goTo("/");
});

const posts = (calls: Call[], path: string) => calls.filter((c) => c.url.pathname === path && c.method !== "GET");

function sized(name: string, bytes: number, type = "image/jpeg"): File {
  const file = new File(["x"], name, { type });
  Object.defineProperty(file, "size", { value: bytes });
  return file;
}

function busy(button: HTMLElement): boolean {
  return button.getAttribute("aria-busy") === "true" && within(button).queryByTestId("spinner") !== null;
}

type Once = ReturnType<typeof useOnce>;

/** The hook as a screen holds it, between redraws. */
function holdOnce(): { current: Once } {
  const held = {} as { current: Once };
  function Holder() {
    held.current = useOnce();
    return null;
  }
  render(<Holder />);
  return held;
}

describe("one at a time", () => {
  it("a second call while the first runs is ignored, and the next one after it runs", async () => {
    const result = holdOnce();
    const first = later<string>();
    const work = vi.fn(() => first.promise);
    const a = result.current(work);
    const b = result.current(work);
    expect(await b).toBeUndefined();
    first.release("done");
    expect(await a).toBe("done");
    expect(work).toHaveBeenCalledOnce();
    expect(await result.current(async () => "again")).toBe("again");
  });

  it("a failure frees it for the next try", async () => {
    const result = holdOnce();
    await expect(result.current(async () => Promise.reject(new Error("no")))).rejects.toThrow("no");
    expect(await result.current(async () => 1)).toBe(1);
  });
});

describe("double-clicks and loaders", () => {
  it("Ask: a double send asks once, and shows it's working", async () => {
    const answer = later();
    const calls = server({ "/api/ai/settings": AI_OFF, "/api/ai/models": AI_MODELS, "POST /api/ai/ask": () => answer.promise });
    render(signedIn(<Ask />));
    fireEvent.input(screen.getByLabelText("Your question"), { target: { value: "Who owes me?" } });
    const send = screen.getByRole("button", { name: "Send" });
    fireEvent.click(send);
    fireEvent.click(send);
    fireEvent.submit(send.closest("form")!); // Enter held down
    await settle();
    expect(screen.getByText("Working it out…")).toBeTruthy();
    expect(send.getAttribute("aria-busy")).toBe("true");
    expect(within(send).getByTestId("spinner")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Who owes me money?" })).toBeNull(); // suggestions gone once asking
    answer.release({ route: "chat", answer: "Hi!", sql: null, table: null });
    expect(await screen.findByText("Hi!")).toBeTruthy();
    expect(posts(calls, "/api/ai/ask")).toHaveLength(1);
    expect(send.getAttribute("aria-busy")).toBeNull();
  });

  it("Ask: a double-clicked suggestion asks once", async () => {
    const answer = later();
    const calls = server({ "/api/ai/settings": AI_OFF, "/api/ai/models": AI_MODELS, "POST /api/ai/ask": () => answer.promise });
    render(signedIn(<Ask />));
    const chip = screen.getByRole("button", { name: "Who owes me money?" });
    fireEvent.click(chip);
    fireEvent.click(chip);
    await settle();
    answer.release({ route: "chat", answer: "Hi!", sql: null, table: null });
    await screen.findByText("Hi!");
    expect(posts(calls, "/api/ai/ask")).toHaveLength(1);
  });

  it("Ask: attaching shows Uploading… and sends one file once", async () => {
    const made = later();
    const calls = server({ "/api/ai/settings": AI_OFF, "/api/ai/models": AI_MODELS, "POST /api/documents": () => made.promise });
    render(signedIn(<Ask />));
    const input = screen.getByLabelText("Attach a receipt, PDF, Excel or CSV file");
    const file = sized("r.jpg", 10);
    fireEvent.change(input, { target: { files: [file] } });
    fireEvent.change(input, { target: { files: [file] } });
    await settle();
    const button = screen.getByRole("button", { name: /Uploading…/ });
    expect(busy(button)).toBe(true);
    made.release(json({ id: "d-3", status: "received", duplicate: false }, 201));
    await waitFor(() => expect(window.location.pathname).toBe("/documents/d-3"));
    expect(posts(calls, "/api/documents")).toHaveLength(1);
  });

  it("Documents: choosing files twice in a hurry uploads them once, with progress", async () => {
    const first = later();
    let n = 0;
    const calls = server({
      "GET /api/documents": [],
      "POST /api/documents": () => (++n === 1 ? first.promise : json({ id: `d-${n}`, status: "received", duplicate: false }, 201)),
    });
    render(signedIn(<Documents />));
    await screen.findByText("Nothing uploaded yet.");
    const input = screen.getByLabelText("Choose files");
    const files = [sized("a.jpg", 5), sized("b.jpg", 5)];
    fireEvent.change(input, { target: { files } });
    fireEvent.change(input, { target: { files } });
    await settle();
    expect(screen.getByText("Uploading 1 of 2…")).toBeTruthy();
    expect((input as HTMLInputElement).disabled).toBe(true);
    first.release(json({ id: "d-1", status: "received", duplicate: false }, 201));
    expect(await screen.findByText("b.jpg uploaded. Reading it now.")).toBeTruthy();
    await settle();
    expect(screen.queryByText(/Uploading \d of/)).toBeNull();
    expect(posts(calls, "/api/documents")).toHaveLength(2);
  });

  it("Review: Save, Confirm, AI and Discard each run once however often they're clicked", async () => {
    const saving = later();
    const posting = later();
    const deleting = later();
    const draft = {
      draft: { kind: "expense", date: "2026-12-04", doc_number: "", memo: "", tax_inclusive: true, total: null,
               vendor: { id: null, name: "", create: false }, payment_type: "CreditCard", payment_account_id: null,
               lines: [{ description: "", account_id: null, amount: "5", tax_code_id: null }] },
      problems: [], warnings: [], post_status: null, qbo_type: null, qbo_ids: null, posted_at: null, post_error: null,
    }; // prettier-ignore
    const calls = server({
      "/api/documents/d-1": {
        id: "d-1", filename: "r.csv", file_type: "csv", size_bytes: 10, status: "read", guess: "expense",
        uploaded_by_name: null, created_at: "2026-12-04T12:00:00Z", error: null, post_status: null, method: "text",
        pages: null, read_at: null, text: null, table: null, table_rows: null, notes: [], confidence: "low",
        reasons: [], hints: {},
      },
      "/api/documents/reference": { expense_accounts: [], payment_accounts: [], income_accounts: [], cogs_accounts: [],
                                    asset_accounts: [], tax_codes: [], vendors: [] },
      "GET /api/documents/d-1/draft": draft,
      "PUT /api/documents/d-1/draft": () => saving.promise,
      "POST /api/documents/d-1/post": () => posting.promise,
      "DELETE /api/documents/d-1": () => deleting.promise,
    }); // prettier-ignore
    render(signedIn(<Review id="d-1" />));
    const card = await screen.findByRole("region", { name: "Draft" });
    fireEvent.input(await within(card).findByLabelText("Note"), { target: { value: "x" } });
    const save = within(card).getByRole("button", { name: "Save" });
    fireEvent.click(save);
    fireEvent.click(save);
    await settle();
    expect(busy(within(card).getByRole("button", { name: /Saving…/ }))).toBe(true);
    expect((within(card).getByLabelText("Note") as HTMLInputElement).disabled).toBe(true); // no edits mid-save
    const confirm = within(card).getByRole("button", { name: "Confirm and add to QuickBooks" });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(within(card).getByRole("button", { name: "Bill" })); // switching kind mid-save: ignored
    saving.release({ ...draft, draft: { ...draft.draft, memo: "x" } });
    expect(await within(card).findByText("Saved.")).toBeTruthy();
    expect(within(card).getByLabelText("Paid to")).toBeTruthy();

    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await settle();
    expect(busy(within(card).getByRole("button", { name: /Adding to QuickBooks…/ }))).toBe(true);
    posting.release(json({ detail: "QuickBooks is busy. Try again in a minute." }, 503));
    expect(await within(card).findByText("QuickBooks is busy. Try again in a minute.")).toBeTruthy();
    expect(posts(calls, "/api/documents/d-1/draft")).toHaveLength(1);
    expect(posts(calls, "/api/documents/d-1/post")).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    const yes = screen.getByRole("button", { name: "Yes, discard" });
    fireEvent.click(yes);
    fireEvent.click(yes);
    await settle();
    expect(busy(screen.getByRole("button", { name: /Discarding…/ }))).toBe(true);
    expect((screen.getByRole("button", { name: "Keep it" }) as HTMLButtonElement).disabled).toBe(true);
    deleting.release(new Response(null, { status: 204 }));
    await waitFor(() => expect(window.location.pathname).toBe("/documents"));
    expect(posts(calls, "/api/documents/d-1")).toHaveLength(1);
  });

  it("Settings: a double-clicked import or invitation runs once", async () => {
    goTo("/settings");
    const importing = later();
    const inviting = later();
    const calls = server({
      "/api/integrations/quickbooks": { status: "connected", company_name: "Sandbox", environment: "sandbox",
                                        connected_at: "2026-12-05T15:00:00Z", data_deleted_after: null },
      "GET /api/integrations/quickbooks/import": { running: false, synced_up_to: null, sync_error: null, entities: [] },
      "POST /api/integrations/quickbooks/import": () => importing.promise,
      "/api/company": { name: "Acme", slug: "acme", home_currency: "CAD", timezone: "America/Toronto" },
      "/api/users": [],
      "/api/ai/settings": AI_OFF,
      "/api/ai/models": AI_MODELS,
      "POST /api/users/invites": () => inviting.promise,
    }); // prettier-ignore
    render(signedIn(<Settings />, OWNER));
    const card = await screen.findByRole("region", { name: "QuickBooks" });
    const start = await within(card).findByRole("button", { name: "Import from QuickBooks" });
    fireEvent.click(start);
    fireEvent.click(start);
    await settle();
    expect(busy(start)).toBe(true);
    importing.release({ started: true });
    await waitFor(() => expect(start.getAttribute("aria-busy")).toBeNull());
    expect(posts(calls, "/api/integrations/quickbooks/import")).toHaveLength(1);

    const team = await screen.findByRole("region", { name: "Team" });
    fireEvent.input(within(team).getByLabelText("Email"), { target: { value: "dev@acme.example" } });
    const create = within(team).getByRole("button", { name: "Create invitation" });
    fireEvent.click(create);
    fireEvent.click(create);
    await settle();
    expect(busy(within(team).getByRole("button", { name: /Creating…/ }))).toBe(true);
    inviting.release({ invite_url: "https://acme.parttrail.app/accept-invite#token=abc", expires_at: "2026-12-13T00:00:00Z" });
    expect(await within(team).findByText("https://acme.parttrail.app/accept-invite#token=abc")).toBeTruthy();
    expect(posts(calls, "/api/users/invites")).toHaveLength(1);
  });

  it("AI settings: a double-clicked test connection tests once", async () => {
    const testing = later();
    const calls = server({
      "/api/ai/settings": AI_OFF,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/test": () => testing.promise,
    });
    render(signedIn(<AiSettings />));
    const card = await screen.findByRole("region", { name: "AI assistant" });
    const test = await within(card).findByRole("button", { name: "Test connection" });
    fireEvent.click(test);
    fireEvent.click(test);
    await settle();
    expect(busy(within(card).getByRole("button", { name: /Testing…/ }))).toBe(true);
    expect((within(card).getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
    testing.release({ model: "claude-sonnet-5-5", duration_ms: 900 });
    expect(await within(card).findByText("Working: claude-sonnet-5-5 answered in 0.9 s.")).toBeTruthy();
    expect(posts(calls, "/api/ai/test")).toHaveLength(1);
  });

  it("Sign-in and joining: a double submit sends once", async () => {
    const signingIn = later();
    const calls = server({ "POST /api/auth/login": () => signingIn.promise });
    const done = vi.fn();
    render(<SignIn onSignedIn={done} />);
    fireEvent.input(screen.getByLabelText("Email"), { target: { value: "olive@acme.example" } });
    fireEvent.input(screen.getByLabelText("Password"), { target: { value: "pw" } });
    const button = screen.getByRole("button", { name: "Sign in" });
    fireEvent.click(button);
    fireEvent.click(button);
    await settle();
    expect(busy(screen.getByRole("button", { name: /Signing in…/ }))).toBe(true);
    signingIn.release({ status: "ok", csrf_token: "t" });
    await waitFor(() => expect(done).toHaveBeenCalledOnce());
    expect(posts(calls, "/api/auth/login")).toHaveLength(1);
    cleanup();

    goTo(`/accept-invite#token=${"t".repeat(30)}`);
    const joining = later();
    const joinCalls = server({ "POST /api/auth/accept-invite": () => joining.promise });
    const joined = vi.fn();
    render(<AcceptInvite onJoined={joined} />);
    fireEvent.input(screen.getByLabelText("Your name"), { target: { value: "Sam" } });
    fireEvent.input(screen.getByLabelText("Choose a password"), { target: { value: "a long enough password" } });
    const join = screen.getByRole("button", { name: "Join" });
    fireEvent.click(join);
    fireEvent.click(join);
    await settle();
    expect(busy(screen.getByRole("button", { name: /Joining…/ }))).toBe(true);
    joining.release({ status: "ok", must_set_up_2fa: false });
    await waitFor(() => expect(joined).toHaveBeenCalledOnce());
    expect(posts(joinCalls, "/api/auth/accept-invite")).toHaveLength(1);
  });
});

describe("edges and wrong input", () => {
  it("file limits: empty is refused, exactly 15 MB is fine, one byte more is not", () => {
    expect(fileProblem(sized("e.jpg", 0))).toBe("This file is empty.");
    expect(fileProblem(sized("one.jpg", 1))).toBeNull();
    expect(fileProblem(sized("max.jpg", MAX_BYTES))).toBeNull();
    expect(fileProblem(sized("big.jpg", MAX_BYTES + 1))).toBe("Files can be up to 15 MB.");
    expect(ACCEPT).toContain("application/pdf");
  });

  it("files that are empty or too big never leave the browser; the rest still go", async () => {
    const calls = server({
      "GET /api/documents": [],
      "POST /api/documents": json({ id: "d-1", status: "received", duplicate: false }, 201),
    });
    render(signedIn(<Documents />));
    await screen.findByText("Nothing uploaded yet.");
    fireEvent.change(screen.getByLabelText("Choose files"), {
      target: { files: [sized("empty.jpg", 0), sized("huge.pdf", MAX_BYTES + 1), sized("ok.jpg", MAX_BYTES)] },
    });
    expect(await screen.findByText("empty.jpg: This file is empty.")).toBeTruthy();
    expect(screen.getByText("huge.pdf: Files can be up to 15 MB.")).toBeTruthy();
    expect(await screen.findByText("ok.jpg uploaded. Reading it now.")).toBeTruthy();
    expect(posts(calls, "/api/documents")).toHaveLength(1);
  });

  it(`more than ${MAX_FILES} files at once: the first ${MAX_FILES} go, and it says so`, async () => {
    let n = 0;
    const calls = server({
      "GET /api/documents": [],
      "POST /api/documents": () => json({ id: `d-${++n}`, status: "received", duplicate: false }, 201),
    });
    render(signedIn(<Documents />));
    await screen.findByText("Nothing uploaded yet.");
    const files = Array.from({ length: MAX_FILES + 3 }, (_, i) => sized(`f${i}.jpg`, 3));
    fireEvent.change(screen.getByLabelText("Choose files"), { target: { files } });
    expect(await screen.findByText("3 more files: Up to 20 files at a time. Add the rest after these.")).toBeTruthy();
    await waitFor(() => expect(posts(calls, "/api/documents")).toHaveLength(MAX_FILES));
    expect(screen.queryByText("f20.jpg uploaded. Reading it now.")).toBeNull();
  });

  it("Ask: an empty file or a blank question is never sent; questions stop at 1,000 characters", async () => {
    const calls = server({ "/api/ai/settings": AI_OFF, "/api/ai/models": AI_MODELS });
    render(signedIn(<Ask />));
    const box = screen.getByLabelText("Your question") as HTMLInputElement;
    expect(box.maxLength).toBe(1000);
    fireEvent.input(box, { target: { value: "   \n  " } });
    expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.submit(box.closest("form")!);
    await settle();
    fireEvent.change(screen.getByLabelText("Attach a receipt, PDF, Excel or CSV file"), {
      target: { files: [sized("blank.png", 0)] },
    });
    expect((await screen.findByRole("alert")).textContent).toBe("This file is empty.");
    fireEvent.change(screen.getByLabelText("Attach a receipt, PDF, Excel or CSV file"), { target: { files: [] } });
    await settle();
    expect(posts(calls, "/api/ai/ask")).toHaveLength(0);
    expect(posts(calls, "/api/documents")).toHaveLength(0);
  });

  it("Ask: odd answers still show: an empty table, a very long answer, and text that looks like code", async () => {
    let n = 0;
    server({
      "/api/ai/settings": AI_OFF,
      "/api/ai/models": AI_MODELS,
      "POST /api/ai/ask": () =>
        [
          { route: "data", answer: "No one owes you anything.", sql: "SELECT 1", table: { columns: ["customer"], rows: [], truncated: false } },
          { route: "data", answer: "x".repeat(5000), sql: null, table: null },
          { route: "help", answer: "<img src=x onerror=alert(1)>", sql: null, table: null },
        ][n++],
    });
    render(signedIn(<Ask />));
    const box = screen.getByLabelText("Your question");
    for (const q of ["a?", "b?", "c?"]) {
      fireEvent.input(box, { target: { value: q } });
      fireEvent.submit(box.closest("form")!);
      await settle();
      await waitFor(() => expect(screen.queryByText("Working it out…")).toBeNull());
    }
    expect(screen.getByText("No one owes you anything.")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull(); // no empty table drawn
    expect(screen.getByText("x".repeat(5000))).toBeTruthy();
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy(); // shown as text, never run
    expect(document.querySelector("img")).toBeNull();
  });

  it("Review: odd numbers in the form add up to what can be read, and the server has the last word", async () => {
    const calls = server({
      "/api/documents/d-1": {
        id: "d-1", filename: "r.csv", file_type: "csv", size_bytes: 10, status: "read", guess: "bill",
        uploaded_by_name: null, created_at: "2026-12-04T12:00:00Z", error: null, post_status: null, method: "text",
        pages: null, read_at: null, text: null, table: null, table_rows: null, notes: [], confidence: null,
        reasons: [], hints: {},
      },
      "/api/documents/reference": { expense_accounts: [], payment_accounts: [], income_accounts: [], cogs_accounts: [],
                                    asset_accounts: [], tax_codes: [], vendors: [] },
      "GET /api/documents/d-1/draft": {
        draft: { kind: "bill", date: null, doc_number: "", memo: "", tax_inclusive: false, total: null, due_date: null,
                 vendor: { id: null, name: "", create: false }, lines: [], item_lines: [] },
        problems: ["Enter the date.", "Add at least one line."], warnings: [], post_status: null, qbo_type: null,
        qbo_ids: null, posted_at: null, post_error: null,
      },
      "PUT /api/documents/d-1/draft": json({ detail: [{ msg: "Input should be a valid decimal" }] }, 422),
    }); // prettier-ignore
    render(signedIn(<Review id="d-1" />));
    const card = await screen.findByRole("region", { name: "Draft" });
    expect(await within(card).findByText("Add at least one line.")).toBeTruthy();
    expect((within(card).getByRole("button", { name: "Confirm and add to QuickBooks" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(within(card).getByRole("button", { name: /Add a line/ }));
    fireEvent.input(within(card).getByLabelText("Line 1 amount"), { target: { value: "12,50" } });
    fireEvent.click(within(card).getByRole("button", { name: /Add a line/ }));
    fireEvent.input(within(card).getByLabelText("Line 2 amount"), { target: { value: "-5" } });
    fireEvent.click(within(card).getByRole("button", { name: /Add a part line/ }));
    fireEvent.input(within(card).getByLabelText("Line 3 quantity"), { target: { value: "1e3" } });
    fireEvent.input(within(card).getByLabelText("Line 3 unit price"), { target: { value: "0.10" } });
    expect(within(card).getByText("The lines add up to $95.00.")).toBeTruthy(); // "12,50" isn't a number: 0 − 5 + 100
    fireEvent.click(within(card).getByRole("button", { name: "Save" }));
    expect((await within(card).findByRole("alert")).textContent).toBe("Please check what you typed.");
    expect(within(card).getByText("You have changes that aren't saved.")).toBeTruthy(); // nothing lost
    expect(posts(calls, "/api/documents/d-1/draft")).toHaveLength(1);
  });

  it("a session that ended mid-review says so", async () => {
    server({ "/api/documents/d-1": json({ detail: "Please sign in again." }, 401) });
    render(signedIn(<Review id="d-1" />));
    expect((await screen.findByRole("alert")).textContent).toBe("Please sign in again.");
  });
});
