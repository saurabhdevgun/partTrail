/** On a phone's home screen: the few things to act on now, and a camera button for receipts. */
import { useRef, useState } from "preact/hooks";
import { ApiError, uploadFile } from "../lib/api";
import { fileProblem } from "../lib/files";
import { money, qty } from "../lib/format";
import { useOnce } from "../lib/once";
import { Link, navigate } from "../lib/router";
import { Card, Icon, Notice, Spinner } from "./ui";

export interface Attention {
  bills: { id: string; vendor: string | null; balance: string; days_overdue: number }[] | null;
  low_stock: { id: string; part_number: string; qty_on_hand: string | null }[] | null;
  to_review: number | null;
}

export function NeedsAttention({ data }: { data: Attention }) {
  const overdue = (data.bills ?? []).filter((b) => b.days_overdue > 0);
  const low = data.low_stock ?? [];
  const waiting = data.to_review ?? 0;
  const items = overdue.length + low.length + (waiting > 0 ? 1 : 0);
  if (items === 0) return null;
  return (
    <Card class="p-4 lg:hidden" label="Needs attention">
      <h2 class="text-[17px] font-semibold mb-1">Needs attention</h2>
      <ul class="divide-y divide-[#f0f0f3]">
        {overdue.slice(0, 2).map((b) => (
          <li key={b.id} class="flex justify-between items-center gap-3 py-2.5">
            <span class="min-w-0 truncate">
              <span class="w-2 h-2 rounded-full bg-danger inline-block mr-2" aria-hidden="true" />
              {b.vendor ?? "A"} bill overdue
            </span>
            <strong>{money(b.balance)}</strong>
          </li>
        ))}
        {low.slice(0, 2).map((p) => (
          <li key={p.id}>
            <Link href={`/parts/${p.id}`} class="flex justify-between items-center gap-3 py-2.5 text-ink no-underline">
              <span class="min-w-0 truncate">
                <span class="w-2 h-2 rounded-full bg-warn inline-block mr-2" aria-hidden="true" />
                {p.part_number} running low
              </span>
              <span class="text-muted">{qty(p.qty_on_hand)} left</span>
            </Link>
          </li>
        ))}
        {waiting > 0 && (
          <li>
            <Link href="/documents" class="flex justify-between items-center gap-3 py-2.5 text-ink no-underline">
              <span>
                <span class="w-2 h-2 rounded-full bg-accent inline-block mr-2" aria-hidden="true" />
                {waiting} upload{waiting === 1 ? "" : "s"} to review
              </span>
              <span class="text-accent font-semibold">Review</span>
            </Link>
          </li>
        )}
      </ul>
    </Card>
  );
}

/** Opens the phone's camera; the photo is uploaded and opened for review. */
export function SnapReceipt() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const once = useOnce();
  const input = useRef<HTMLInputElement>(null);

  const send = (file: File | undefined) =>
    once(async () => {
      if (!file) return;
      const problem = fileProblem(file);
      if (problem) {
        setError(problem);
        return;
      }
      setBusy(true);
      setError(null);
      try {
        const made = await uploadFile<{ id: string }>("/api/documents", file);
        navigate(`/documents/${made.id}`);
      } catch (reason) {
        setError(reason instanceof ApiError ? reason.message : "The upload didn't work.");
        setBusy(false);
      }
    });

  return (
    <div class="lg:hidden flex flex-col gap-2">
      <input
        ref={input}
        id="snap"
        type="file"
        accept="image/*"
        capture="environment"
        class="sr-only peer"
        disabled={busy}
        onChange={(e) => {
          const field = e.target as HTMLInputElement;
          void send(field.files?.[0]).then(() => {
            field.value = "";
          });
        }}
      />
      <label
        for="snap"
        aria-busy={busy || undefined}
        class={`flex items-center justify-center gap-2 rounded-2xl min-h-14 font-semibold bg-ink text-white peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent ${busy ? "opacity-60 cursor-wait" : "cursor-pointer"}`}
      >
        {busy ? <Spinner /> : <Icon name="upload" size={20} />}
        {busy ? "Uploading…" : "Snap a receipt"}
      </label>
      {error && <Notice>{error}</Notice>}
    </div>
  );
}
