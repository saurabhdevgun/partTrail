/** Receipts & bills: upload files, then see each one read and waiting for review. */
import { useEffect, useRef, useState } from "preact/hooks";
import { PageTitle, Shell } from "../components/Shell";
import { NewEntryButton } from "../components/NewEntry";
import { Card, Empty, Icon, Loading, Notice, Pill, Spinner, type Tone } from "../components/ui";
import { useOnce } from "../lib/once";
import { ApiError, uploadFile } from "../lib/api";
import { useApi } from "../lib/hooks";
import { Link } from "../lib/router";
import { ACCEPT, fileProblem, MAX_FILES } from "../lib/files";

export interface DocumentSummary {
  id: string;
  filename: string;
  file_type: string | null;
  size_bytes: number | null;
  status: "received" | "reading" | "read" | "failed";
  guess: string | null;
  uploaded_by_name: string | null;
  created_at: string;
  error: string | null;
  post_status: "posting" | "posted" | "failed" | null;
  /** upload, or typed: made by hand with no file. */
  source: "upload" | "typed";
}

export const GUESSES: Record<string, string> = {
  expense: "Expense",
  bill: "Bill",
  invoice: "Invoice",
  inventory: "Parts list",
  unknown: "Not sure yet",
};

export const POLL_MS = 2000;


export function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function statusPill(doc: Pick<DocumentSummary, "status" | "post_status">): { tone: Tone; label: string } {
  if (doc.post_status === "posted") return { tone: "ok", label: "In QuickBooks" };
  if (doc.post_status === "posting") return { tone: "accent", label: "Sending…" };
  if (doc.post_status === "failed") return { tone: "danger", label: "Not sent" };
  switch (doc.status) {
    case "received":
    case "reading":
      return { tone: "accent", label: "Reading…" };
    case "read":
      return { tone: "warn", label: "Waiting for review" };
    case "failed":
      return { tone: "danger", label: "Couldn't read" };
  }
}

const when = new Intl.DateTimeFormat("en-CA", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

interface Uploaded {
  name: string;
  error?: string;
  duplicate?: boolean;
  id?: string;
}

export function Documents() {
  const list = useApi<DocumentSummary[]>("/api/documents");
  const [uploads, setUploads] = useState<Uploaded[]>([]);
  const [dragging, setDragging] = useState(false);
  const [progress, setProgress] = useState<{ done: number; of: number } | null>(null);
  const once = useOnce();
  const picker = useRef<HTMLInputElement>(null);

  const busy = list.data?.some((d) => d.status === "received" || d.status === "reading") ?? false;
  useEffect(() => {
    if (!busy) return;
    const timer = setTimeout(list.reload, POLL_MS);
    return () => clearTimeout(timer);
  }, [busy, list.data]);

  const send = (files: FileList | File[] | null | undefined) => once(() => sendNow(files));

  const sendNow = async (files: FileList | File[] | null | undefined) => {
    const all = Array.from(files ?? []);
    if (all.length === 0) return;
    const chosen = all.slice(0, MAX_FILES);
    if (all.length > MAX_FILES) {
      setUploads((done) => [
        ...done,
        { name: `${all.length - MAX_FILES} more files`, error: `Up to ${MAX_FILES} files at a time. Add the rest after these.` },
      ]);
    }
    setProgress({ done: 0, of: chosen.length });
    for (const [n, file] of chosen.entries()) {
      setProgress({ done: n, of: chosen.length });
      const problem = fileProblem(file);
      if (problem) {
        setUploads((done) => [...done, { name: file.name, error: problem }]);
        continue;
      }
      try {
        const made = await uploadFile<{ id: string; duplicate: boolean }>("/api/documents", file);
        setUploads((all) => [...all, { name: file.name, id: made.id, duplicate: made.duplicate }]);
      } catch (reason) {
        const error = reason instanceof ApiError ? reason.message : "The upload didn't work.";
        setUploads((all) => [...all, { name: file.name, error }]);
      }
    }
    setProgress(null);
    list.reload();
  };

  return (
    <Shell section="documents">
      <PageTitle title="Receipts & bills" detail="Nothing goes to QuickBooks until someone checks it and confirms." />

      <Card label="Type one in" class="p-4 flex flex-col gap-3">
        <p class="text-[15px]">No file? Type it in yourself:</p>
        <div class="flex flex-wrap gap-2">
          <NewEntryButton kind="invoice" style="primary" />
          <NewEntryButton kind="inventory" />
          <NewEntryButton kind="bill" />
          <NewEntryButton kind="expense" />
        </div>
      </Card>

      <div
        class={`rounded-2xl border-2 border-dashed p-6 flex flex-col items-center gap-3 text-center ${dragging ? "border-accent bg-accent-soft" : "border-[#d1d5db] bg-white"}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          void send(e.dataTransfer?.files);
        }}
        aria-busy={progress !== null || undefined}
      >
        <Icon name="upload" size={28} class="text-muted" />
        <p>Drop receipts, bills, invoices or parts lists here</p>
        <input
          ref={picker}
          id="files"
          type="file"
          multiple
          accept={ACCEPT}
          disabled={progress !== null}
          class="sr-only peer"
          onChange={(e) => {
            const input = e.target as HTMLInputElement;
            void send(input.files).then(() => {
              input.value = "";
            });
          }}
        />
        <label
          for="files"
          class={`inline-flex items-center gap-2 rounded-xl px-4 min-h-11 font-semibold bg-ink text-white peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent ${progress ? "opacity-60 cursor-wait" : "cursor-pointer"}`}
        >
          Choose files
        </label>
        {progress && (
          <p role="status" class="flex items-center gap-2 text-[15px]">
            <Spinner /> Uploading {progress.done + 1} of {progress.of}…
          </p>
        )}
        <p class="text-sm text-muted">Photos (JPEG, PNG, WebP, TIFF), PDF, Excel or CSV · up to 15 MB each</p>
      </div>

      {uploads.length > 0 && (
        <ul aria-label="Just uploaded" class="flex flex-col gap-2">
          {uploads.map((u, i) => (
            <li key={i}>
              {u.error ? (
                <Notice>
                  {u.name}: {u.error}
                </Notice>
              ) : u.duplicate ? (
                <Notice tone="warn">
                  {u.name} was uploaded before. <Link href={`/documents/${u.id}`}>Open it</Link>
                </Notice>
              ) : (
                <Notice tone="accent">{u.name} uploaded. Reading it now.</Notice>
              )}
            </li>
          ))}
        </ul>
      )}

      <Card label="Uploads">
        {list.loading && !list.data ? (
          <Loading />
        ) : list.error ? (
          <div class="p-4">
            <Notice>{list.error.message}</Notice>
          </div>
        ) : !list.data?.length ? (
          <Empty>Nothing uploaded yet.</Empty>
        ) : (
          <ul class="divide-y divide-[#f0f0f3]">
            {list.data.map((doc) => {
              const pill = statusPill(doc);
              return (
                <li key={doc.id}>
                  <Link
                    href={`/documents/${doc.id}`}
                    class="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3 text-ink no-underline hover:bg-canvas"
                  >
                    <span class="font-medium break-all flex-1 min-w-[12rem]">{doc.filename}</span>
                    <span class="text-sm text-muted">
                      {doc.guess ? GUESSES[doc.guess] ?? doc.guess : (doc.file_type ?? "").toUpperCase()} ·{" "}
                      {doc.source === "typed" ? "Typed in" : size(doc.size_bytes ?? 0)}
                      {doc.uploaded_by_name ? ` · ${doc.uploaded_by_name}` : ""} · {when.format(new Date(doc.created_at))}
                    </span>
                    <Pill tone={pill.tone}>{pill.label}</Pill>
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </Card>
    </Shell>
  );
}
