/** Ask PartTrail: questions about the company's own data, answered from it. */
import { useEffect, useRef, useState } from "preact/hooks";
import { PageTitle, Shell } from "../components/Shell";
import { Button, Icon, INPUT, Notice, Spinner } from "../components/ui";
import { useOnce } from "../lib/once";
import { ACCEPT, fileProblem } from "../lib/files";
import { ApiError, api, uploadFile } from "../lib/api";
import { useSession } from "../lib/auth";
import { ago } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link, navigate } from "../lib/router";

export interface AskTable {
  columns: string[];
  rows: (string | null)[][];
  truncated: boolean;
}

export interface AskReply {
  route: "data" | "help" | "action" | "not_allowed" | "off_topic" | "refused" | "chat";
  answer: string;
  sql: string | null;
  table: AskTable | null;
  /** Where a data answer came from ("invoices and sales receipts"), and how fresh it is. */
  sources?: string[];
  synced_up_to?: string | null;
}

interface Turn {
  question: string;
  reply?: AskReply;
  error?: string;
}

interface ModelsOut {
  id: string;
  name: string;
  models: { id: string; label: string }[];
}

interface AiSettingsOut {
  enabled: boolean;
  provider: string;
  model: string;
}

export const SUGGESTIONS = [
  "Who owes me money?",
  "How much came in this month?",
  "Which parts are below their reorder point?",
  "Which bills are due this week?",
];

const ROWS_SHOWN = 50;
const HISTORY_TURNS = 6;

function Answer({ reply }: { reply: AskReply }) {
  if (reply.route !== "data" && reply.route !== "help") {
    return <div class="flex-1 bg-[#f4f4f6] rounded-2xl px-4 py-3.5 text-[#374151]">{reply.answer}</div>;
  }
  const table = reply.table;
  const rows = table ? table.rows.slice(0, ROWS_SHOWN) : [];
  return (
    <div class="flex-1 min-w-0 bg-white border border-line rounded-2xl p-4 shadow-[0_1px_2px_rgba(16,24,40,0.05)] flex flex-col gap-3">
      <p class="whitespace-pre-line">{reply.answer}</p>
      {table && table.rows.length > 0 && (
        <div class="border border-[#f0f0f3] rounded-xl overflow-x-auto text-sm" tabIndex={0} role="region" aria-label="Answer table">
          <table class="w-full border-collapse">
            <thead class="bg-[#fafafb] text-muted text-left">
              <tr>
                {table.columns.map((column) => (
                  <th key={column} scope="col" class="px-3 py-2 font-medium whitespace-nowrap">
                    {column.replace(/_/g, " ")}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr key={i} class="border-t border-[#f0f0f3]">
                  {row.map((cell, j) => (
                    <td key={j} class="px-3 py-2 whitespace-nowrap">
                      {cell ?? "—"}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {table && (table.rows.length > ROWS_SHOWN || table.truncated) && (
        <p class="text-sm text-muted">
          Showing the first {rows.length} rows{table.truncated ? " (there are more)" : ""}. Ask a
          narrower question to see the rest.
        </p>
      )}
      {reply.sources && reply.sources.length > 0 && (
        <p class="text-sm text-muted">
          From your data: {reply.sources.join(", ")}
          {reply.synced_up_to ? ` · synced ${ago(reply.synced_up_to)}` : ""}
        </p>
      )}
      {reply.sql && (
        <details class="text-sm text-muted">
          <summary class="cursor-pointer">How I worked this out</summary>
          <pre class="mt-2 whitespace-pre-wrap break-words bg-[#fafafb] rounded-lg p-3 text-xs text-[#374151]">
            {reply.sql}
          </pre>
        </details>
      )}
    </div>
  );
}

function ModelPill() {
  const { can } = useSession();
  const settings = useApi<AiSettingsOut>("/api/ai/settings");
  const models = useApi<ModelsOut[]>("/api/ai/models");
  if (!settings.data || !models.data) return null;
  const provider = models.data.find((p) => p.id === settings.data?.provider);
  const label = provider?.models.find((m) => m.id === settings.data?.model)?.label ?? settings.data.model;
  return (
    <span class="text-[13px] text-[#374151] bg-white border border-line rounded-full px-3 py-1.5">
      <span>{settings.data.enabled ? label : "AI is off"}</span>
      {can("manage_company") && (
        <>
          {" · "}
          <Link href="/settings" class="text-accent underline underline-offset-2">
            change
          </Link>
        </>
      )}
    </span>
  );
}

export function Ask() {
  const { can } = useSession();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const once = useOnce();
  const end = useRef<HTMLDivElement>(null);
  const picker = useRef<HTMLInputElement>(null);

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end" });
  }, [turns]);

  const ask = (text: string) => once(() => askNow(text));

  const askNow = async (text: string) => {
    const asked = text.trim();
    if (!asked) return;
    const history = turns
      .filter((t) => t.reply)
      .slice(-HISTORY_TURNS)
      .flatMap((t) => [
        { role: "user", content: t.question },
        { role: "assistant", content: t.reply?.answer ?? "" },
      ]);
    setTurns((all) => [...all, { question: asked }]);
    setQuestion("");
    setBusy(true);
    try {
      const reply = await api<AskReply>("/api/ai/ask", {
        method: "POST",
        body: { question: asked, history },
      });
      setTurns((all) => all.map((t, i) => (i === all.length - 1 ? { ...t, reply } : t)));
    } catch (reason) {
      const message = reason instanceof ApiError ? reason.message : "Something went wrong.";
      setTurns((all) => all.map((t, i) => (i === all.length - 1 ? { ...t, error: message } : t)));
    } finally {
      setBusy(false);
    }
  };

  const attach = (file: File | undefined) =>
    once(async () => {
      if (!file) return;
      const problem = fileProblem(file);
      if (problem) {
        setUploadError(problem);
        return;
      }
      setUploadError(null);
      setUploading(true);
      try {
        const made = await uploadFile<{ id: string }>("/api/documents", file);
        navigate(`/documents/${made.id}`);
      } catch (reason) {
        setUploadError(reason instanceof ApiError ? reason.message : "The upload didn't work.");
      } finally {
        setUploading(false);
      }
    });

  return (
    <Shell section="ask">
      <div class="w-full max-w-[860px] mx-auto flex flex-col gap-4">
        <PageTitle title="Ask PartTrail">
          <ModelPill />
        </PageTitle>

        <div aria-live="polite" class="flex flex-col gap-4">
          {turns.map((turn, i) => (
            <div key={i} class="flex flex-col gap-4">
              <p class="self-end max-w-[75%] bg-ink text-white px-4 py-3 rounded-[16px_16px_4px_16px]">
                {turn.question}
              </p>
              {(turn.reply || turn.error) && (
                <div class="flex gap-3 items-start">
                  <span
                    aria-hidden="true"
                    class="shrink-0 w-8 h-8 rounded-[10px] bg-accent-soft text-accent grid place-items-center font-bold font-display"
                  >
                    P
                  </span>
                  {turn.reply ? <Answer reply={turn.reply} /> : <Notice>{turn.error}</Notice>}
                </div>
              )}
            </div>
          ))}
          {busy && (
            <p role="status" class="text-muted flex items-center gap-2">
              <Spinner /> Working it out…
            </p>
          )}
        </div>

        {turns.length === 0 && (
          <div class="flex flex-wrap gap-2">
            {SUGGESTIONS.map((suggestion) => (
              <button
                key={suggestion}
                type="button"
                disabled={busy}
                onClick={() => void ask(suggestion)}
                class="text-sm text-[#374151] bg-white border border-line rounded-full px-3.5 min-h-10 hover:bg-canvas"
              >
                {suggestion}
              </button>
            ))}
          </div>
        )}

        <form
          class="bg-white border border-[#d1d5db] rounded-[18px] shadow-[0_4px_16px_rgba(16,24,40,0.06)] p-2.5 flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void ask(question);
          }}
        >
          <label for="ask" class="sr-only">
            Your question
          </label>
          <input
            id="ask"
            class={`${INPUT} border-0 min-h-11`}
            autocomplete="off"
            maxLength={1000}
            placeholder="Ask anything about your business"
            value={question}
            onInput={(e) => setQuestion((e.target as HTMLInputElement).value)}
          />
          <div class="flex justify-between items-center gap-2">
            {can("upload_documents") ? (
              <>
                <input
                  ref={picker}
                  type="file"
                  accept={ACCEPT}
                  tabIndex={-1}
                  class="sr-only"
                  aria-label="Attach a receipt, PDF, Excel or CSV file"
                  onChange={(e) => void attach((e.target as HTMLInputElement).files?.[0])}
                />
                <Button kind="secondary" busy={uploading} disabled={busy} onClick={() => picker.current?.click()}>
                  {!uploading && <Icon name="attach" size={18} />}
                  <span class="hidden sm:inline">{uploading ? "Uploading…" : "Attach receipt, PDF, Excel or CSV"}</span>
                  <span class="sm:hidden">{uploading ? "Uploading…" : "Attach"}</span>
                </Button>
              </>
            ) : (
              <span />
            )}
            <button
              type="submit"
              aria-label="Send"
              aria-busy={busy || undefined}
              disabled={busy || !question.trim()}
              class="w-11 h-11 rounded-xl bg-accent text-white grid place-items-center disabled:opacity-50"
            >
              {busy ? <Spinner /> : <Icon name="send" />}
            </button>
          </div>
        </form>
        {uploadError && <Notice>{uploadError}</Notice>}
        <p class="text-[13px] text-muted">
          Answers use only data your role may see. Names, emails and phone numbers are hidden from the
          AI provider.
        </p>
        <div ref={end} />
      </div>
    </Shell>
  );
}
