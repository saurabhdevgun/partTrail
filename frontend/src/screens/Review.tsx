/** Check this draft: the uploaded file beside the draft made from it, then confirm to post. */
import { useEffect, useState } from "preact/hooks";
import { DraftEditor } from "../components/DraftEditor";
import { NEW_LABELS } from "../components/NewEntry";
import { PageTitle, Shell } from "../components/Shell";
import { Button, Card, Loading, Notice, Pill, Segments } from "../components/ui";
import { ApiError, api, fetchBlob } from "../lib/api";
import { useSession } from "../lib/auth";
import { blank, type Draft, type DraftOut, type Kind, KINDS, type Reference } from "../lib/drafts";
import { useApi } from "../lib/hooks";
import { useOnce } from "../lib/once";
import { Link, navigate } from "../lib/router";
import { type DocumentSummary, GUESSES, POLL_MS, size, statusPill } from "./Documents";

export interface DocumentDetail extends DocumentSummary {
  method: string | null;
  pages: number | null;
  read_at: string | null;
  text: string | null;
  table: string[][] | null;
  table_rows: number | null;
  notes: string[];
  confidence: string | null;
  reasons: string[];
  hints: Record<string, unknown>;
}

const IMAGES = new Set(["jpeg", "png", "webp"]);

const TABLE_ROWS_SHOWN = 12;

function message(reason: unknown): string {
  return reason instanceof ApiError ? reason.message : "Something went wrong. Please try again.";
}

function Preview({ doc }: { doc: DocumentDetail }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!doc.file_type || !IMAGES.has(doc.file_type)) return;
    let made: string | null = null;
    fetchBlob(`/api/documents/${doc.id}/file`)
      .then((blob) => {
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => setUrl(null));
    return () => {
      if (made) URL.revokeObjectURL(made);
    };
  }, [doc.id, doc.file_type]);

  if (url) {
    return <img src={url} alt={`The uploaded file, ${doc.filename}`} class="w-full max-h-[560px] object-contain rounded-xl bg-[#f4f4f6]" />;
  }
  if (doc.table && doc.table.length > 0) {
    const [head, ...rows] = doc.table;
    return (
      <div class="overflow-x-auto border border-[#f0f0f3] rounded-xl text-sm" tabIndex={0} role="region" aria-label="First rows of the file">
        <table class="w-full border-collapse">
          <thead class="bg-[#fafafb] text-left text-muted">
            <tr>
              {head!.map((cell, i) => (
                <th key={i} scope="col" class="px-3 py-2 font-medium whitespace-nowrap">
                  {cell}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, TABLE_ROWS_SHOWN).map((row, i) => (
              <tr key={i} class="border-t border-[#f0f0f3]">
                {row.map((cell, j) => (
                  <td key={j} class="px-3 py-2 whitespace-nowrap">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {(doc.table_rows ?? rows.length) > TABLE_ROWS_SHOWN && (
          <p class="px-3 py-2 text-sm text-muted">
            First {TABLE_ROWS_SHOWN} of {doc.table_rows ?? rows.length} rows.
          </p>
        )}
      </div>
    );
  }
  return (
    <div class="rounded-xl bg-[#f4f4f6] p-6 text-center text-muted">
      {(doc.file_type ?? "").toUpperCase()}
      {doc.pages ? ` · ${doc.pages} page${doc.pages === 1 ? "" : "s"}` : ""}
    </div>
  );
}

function FileCard({ doc }: { doc: DocumentDetail }) {
  return (
    <Card label="Uploaded file" class="flex-1 basis-[340px] min-w-0 p-4 flex flex-col gap-3">
      <div class="flex justify-between gap-3 text-sm">
        <strong class="break-all">{doc.filename}</strong>
        <span class="text-muted whitespace-nowrap">{size(doc.size_bytes ?? 0)}</span>
      </div>
      <Preview doc={doc} />
      {doc.reasons.length > 0 && (
        <ul aria-label="Why we think so" class="flex flex-wrap gap-1.5">
          {doc.reasons.map((reason) => (
            <li key={reason}>
              <Pill tone="ok">{reason}</Pill>
            </li>
          ))}
        </ul>
      )}
      {doc.notes.map((note) => (
        <p key={note} class="text-sm text-muted">
          {note}
        </p>
      ))}
      {doc.text && (
        <details class="text-sm">
          <summary class="cursor-pointer text-muted">Text we read</summary>
          <pre class="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-words bg-[#fafafb] rounded-lg p-3 text-xs">
            {doc.text}
          </pre>
        </details>
      )}
      <a href={`/api/documents/${doc.id}/file`} class="text-sm self-start">
        Download the original
      </a>
    </Card>
  );
}

const AS: Record<string, string> = { Purchase: "an expense", Invoice: "an invoice", Bill: "a bill", Item: "new parts" };

function Posted({ out, checking, onCheck }: { out: DraftOut; checking: boolean; onCheck: () => void }) {
  const ids = out.qbo_ids?.join(", ");
  const what = out.qbo_type ? ` as ${AS[out.qbo_type] ?? out.qbo_type.toLowerCase()}` : "";
  return (
    <div class="flex flex-col gap-2">
      <Notice tone="ok">
        Added to QuickBooks{what}
        {ids ? ` (number ${ids})` : ""}.{out.verified_at ? " Checked in QuickBooks and saved in PartTrail." : ""}
      </Notice>
      {out.verify_note && (
        <Notice tone="warn">
          {out.verify_note}{" "}
          <Button kind="quiet" busy={checking} onClick={onCheck}>
            {checking ? "Checking…" : "Check again"}
          </Button>
        </Notice>
      )}
    </div>
  );
}

function DraftCard({ doc, onSent }: { doc: DocumentDetail; onSent: () => void }) {
  const typed = doc.source === "typed";
  const width = typed ? "flex-1 basis-full min-w-0 max-w-4xl" : "flex-1 basis-[420px] min-w-0";
  const { can } = useSession();
  const reference = useApi<Reference>("/api/documents/reference");
  const [out, setOut] = useState<DraftOut | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [dirty, setDirty] = useState(false);
  const [kind, setKind] = useState<Kind>(
    doc.guess && doc.guess !== "unknown" ? (doc.guess as Kind) : "expense",
  );
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const take = (answer: DraftOut) => {
    setOut(answer);
    setDraft(answer.draft);
    if (answer.draft) setKind(answer.draft.kind);
    setDirty(false);
    if (answer.post_status === "posted" || answer.post_status === "posting") onSent();
  };

  useEffect(() => {
    api<DraftOut>(`/api/documents/${doc.id}/draft`)
      .then(take)
      .catch((reason: unknown) => setError(message(reason)));
  }, [doc.id]);

  const once = useOnce();
  const run = (label: string, work: () => Promise<void>) =>
    once(async () => {
      setBusy(label);
      setError(null);
      setSaved(false);
      try {
        await work();
      } catch (reason) {
        setError(message(reason));
        const body = reason instanceof ApiError ? (reason.body as { problems?: string[] } | null) : null;
        if (body?.problems && out) setOut({ ...out, problems: body.problems });
      } finally {
        setBusy(null);
      }
    });

  const save = async (which: Draft) => {
    take(await api<DraftOut>(`/api/documents/${doc.id}/draft`, { method: "PUT", body: which }));
  };

  if (!out || !reference.data) {
    return (
      <Card label="Draft" class={`${width} p-5`}>
        {error ? <Notice>{error}</Notice> : reference.error ? <Notice>{reference.error.message}</Notice> : <Loading />}
      </Card>
    );
  }

  const posted = out.post_status === "posted";
  const locked = posted || out.post_status === "posting" || busy !== null;

  return (
    <Card label="Draft" class={`${width} p-5 flex flex-col gap-4`}>
      <Segments<Kind>
        label="Create as"
        value={kind}
        options={KINDS}
        onChange={(next) => {
          if (posted || busy !== null) return;
          setKind(next);
          if (draft && draft.kind !== next) {
            setDraft(blank(next, draft));
            setDirty(true);
          }
        }}
      />

      {!draft ? (
        <div class="flex flex-col gap-3">
          {typed ? (
            <p>Start filling it in.</p>
          ) : (
          <p>
            We read this as {GUESSES[doc.guess ?? "unknown"]?.toLowerCase() ?? "something we're not sure of"}
            {doc.confidence ? ` (${doc.confidence} confidence)` : ""}. Make a draft to check before it goes to
            QuickBooks.
          </p>
          )}
          <div class="flex flex-wrap gap-2">
            {!typed && (
            <Button
              busy={busy === "ai"}
              disabled={busy !== null}
              onClick={() =>
                void run("ai", async () =>
                  take(await api<DraftOut>(`/api/documents/${doc.id}/draft`, { method: "POST", body: { kind } })),
                )
              }
            >
              {busy === "ai" ? "Reading with AI…" : "Fill it in with AI"}
            </Button>
            )}
            <Button
              kind="secondary"
              busy={busy === "blank"}
              disabled={busy !== null}
              onClick={() => void run("blank", () => save(blank(kind)))}
            >
              I'll fill it in myself
            </Button>
          </div>
        </div>
      ) : (
        <>
          <DraftEditor
            draft={draft}
            reference={reference.data}
            disabled={locked}
            onChange={(next) => {
              setDraft(next);
              setDirty(true);
              setSaved(false);
            }}
          />
          {!dirty && out.problems.length > 0 && (
            <div role="alert" class="rounded-xl bg-danger-soft text-danger px-4 py-3">
              <strong>Before this can go to QuickBooks:</strong>
              <ul class="list-disc pl-5 mt-1">
                {out.problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            </div>
          )}
          {!dirty && out.warnings.length > 0 && (
            <div role="status" class="rounded-xl bg-warn-soft text-warn px-4 py-3">
              <strong>Please check:</strong>
              <ul class="list-disc pl-5 mt-1">
                {out.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </div>
          )}
          {dirty && <p class="text-sm text-muted">You have changes that aren't saved.</p>}
          {saved && !dirty && <p role="status" class="text-sm text-ok">Saved.</p>}
        </>
      )}

      {error && <Notice>{error}</Notice>}
      {out.post_status === "failed" && out.post_error && <Notice>QuickBooks said: {out.post_error}</Notice>}
      {posted && (
        <Posted
          out={out}
          checking={busy === "check"}
          onCheck={() =>
            void run("check", async () =>
              take(await api<DraftOut>(`/api/documents/${doc.id}/check`, { method: "POST" })),
            )
          }
        />
      )}

      {draft && !posted && (
        <div class="flex flex-wrap gap-2 mt-auto">
          {can("post_to_quickbooks") ? (
            <Button
              class="flex-1 basis-[200px]"
              busy={busy === "post"}
              disabled={busy !== null || (!dirty && out.problems.length > 0)}
              onClick={() =>
                void run("post", async () => {
                  if (dirty) {
                    const checked = await api<DraftOut>(`/api/documents/${doc.id}/draft`, { method: "PUT", body: draft });
                    take(checked);
                    if (checked.problems.length > 0) return;
                  }
                  take(await api<DraftOut>(`/api/documents/${doc.id}/post`, { method: "POST", body: { confirm: true } }));
                })
              }
            >
              {busy === "post" ? "Adding to QuickBooks…" : "Confirm and add to QuickBooks"}
            </Button>
          ) : (
            <p class="flex-1 basis-[200px] text-sm text-muted self-center">
              An owner or manager confirms drafts before they go to QuickBooks.
            </p>
          )}
          <Button
            kind="secondary"
            busy={busy === "save"}
            disabled={busy !== null || !dirty}
            onClick={() =>
              void run("save", async () => {
                await save(draft);
                setSaved(true);
              })
            }
          >
            {busy === "save" ? "Saving…" : "Save"}
          </Button>
        </div>
      )}
    </Card>
  );
}

/** The other uploads and typed entries still waiting, to go on to the next one. */
function Waiting({ id }: { id: string }) {
  const list = useApi<DocumentSummary[]>("/api/documents");
  const waiting = (list.data ?? []).filter(
    (d) => d.id !== id && d.status === "read" && (d.post_status === null || d.post_status === "failed"),
  );
  if (waiting.length === 0) return null;
  return (
    <Card label="Waiting for review" class="p-4">
      <h2 class="text-[15px] font-semibold mb-1">Waiting for review</h2>
      <ul class="divide-y divide-[#f0f0f3]">
        {waiting.slice(0, 5).map((d) => (
          <li key={d.id}>
            <Link href={`/documents/${d.id}`} class="flex justify-between gap-3 py-2 text-ink no-underline hover:text-accent">
              <span class="truncate">{d.filename}</span>
              <span class="text-sm text-muted whitespace-nowrap">{GUESSES[d.guess ?? "unknown"] ?? d.guess}</span>
            </Link>
          </li>
        ))}
      </ul>
      {waiting.length > 5 && (
        <Link href="/documents" class="text-sm">
          {waiting.length - 5} more
        </Link>
      )}
    </Card>
  );
}

export function Review({ id }: { id: string }) {
  const detail = useApi<DocumentDetail>(`/api/documents/${encodeURIComponent(id)}`);
  const [confirming, setConfirming] = useState(false);
  const [sent, setSent] = useState(false);
  const [working, setWorking] = useState<"discard" | "read" | null>(null);
  const once = useOnce();
  const [error, setError] = useState<string | null>(null);
  const doc = detail.data;
  const typed = doc?.source === "typed";
  const reading = doc?.status === "received" || doc?.status === "reading";

  useEffect(() => {
    if (!reading) return;
    const timer = setTimeout(detail.reload, POLL_MS);
    return () => clearTimeout(timer);
  }, [reading, doc]);

  const act = (name: "discard" | "read", work: () => Promise<void>) =>
    once(async () => {
      setWorking(name);
      setError(null);
      try {
        await work();
      } catch (reason) {
        setError(message(reason));
      } finally {
        setWorking(null);
      }
    });

  const discard = () =>
    act("discard", async () => {
      await api(`/api/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
      navigate("/documents");
    });

  const readAgain = () =>
    act("read", async () => {
      await api(`/api/documents/${encodeURIComponent(id)}/read`, { method: "POST" });
      detail.reload();
    });

  return (
    <Shell section="documents">
      <Link href="/documents" class="text-sm self-start">
        ← Receipts & bills
      </Link>
      {!doc ? (
        detail.error ? <Notice>{detail.error.message}</Notice> : <Loading />
      ) : (
        <>
          <PageTitle
            title={typed ? NEW_LABELS[doc.guess as Kind] ?? "New entry" : "Check this draft"}
            detail="Nothing goes to QuickBooks until you confirm."
          >
            <Pill tone={statusPill(doc).tone}>{statusPill(doc).label}</Pill>
          </PageTitle>
          {doc.status === "failed" && (
            <Notice>
              {doc.error ?? "We couldn't read this file."}{" "}
              <Button kind="quiet" busy={working === "read"} onClick={() => void readAgain()}>
                Try reading it again
              </Button>
            </Notice>
          )}
          <div class="flex flex-wrap gap-4 items-start">
            {!typed && <FileCard doc={doc} />}
            {doc.status === "read" ? (
              <DraftCard doc={doc} onSent={() => setSent(true)} />
            ) : reading ? (
              <Card label="Draft" class="flex-1 basis-[420px] min-w-0 p-5">
                <Loading label="Reading the file… this takes a few seconds." />
              </Card>
            ) : null}
          </div>
          <Waiting id={doc.id} />
          {error && <Notice>{error}</Notice>}
          {!sent && doc.post_status !== "posted" && doc.post_status !== "posting" && (
            <div class="flex flex-wrap items-center gap-2">
              {confirming ? (
                <>
                  <span>{typed ? "Discard this draft?" : "Discard this upload and its draft?"}</span>
                  <Button kind="secondary" busy={working === "discard"} onClick={() => void discard()}>
                    {working === "discard" ? "Discarding…" : "Yes, discard"}
                  </Button>
                  <Button kind="quiet" disabled={working === "discard"} onClick={() => setConfirming(false)}>
                    Keep it
                  </Button>
                </>
              ) : (
                <Button kind="secondary" onClick={() => setConfirming(true)}>
                  Discard
                </Button>
              )}
            </div>
          )}
        </>
      )}
    </Shell>
  );
}
