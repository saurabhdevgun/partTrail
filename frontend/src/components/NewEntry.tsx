/** Start an invoice, bill, expense or new part by hand: no file to upload first.
 *
 * It opens as a draft on the review page, where it is checked and confirmed like an upload's
 * draft. Nothing goes to QuickBooks until an owner or manager confirms it. */
import { useState } from "preact/hooks";
import { ApiError, api } from "../lib/api";
import type { Kind } from "../lib/drafts";
import { useOnce } from "../lib/once";
import { navigate } from "../lib/router";
import { Button, Icon } from "./ui";

export const NEW_LABELS: Record<Kind, string> = {
  invoice: "New invoice",
  inventory: "New part",
  bill: "New bill",
  expense: "New expense",
};

export function NewEntryButton(props: {
  kind: Kind;
  label?: string;
  customerId?: string;
  itemId?: string;
  style?: "primary" | "secondary";
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const once = useOnce();

  const start = () =>
    once(async () => {
      setBusy(true);
      setError(null);
      try {
        const made = await api<{ id: string }>("/api/documents/new", {
          method: "POST",
          body: { kind: props.kind, customer_id: props.customerId, item_id: props.itemId },
        });
        navigate(`/documents/${made.id}`);
      } catch (reason) {
        setError(reason instanceof ApiError ? reason.message : "That didn't work. Please try again.");
        setBusy(false);
      }
    });

  return (
    <span class="inline-flex flex-col gap-1">
      <Button kind={props.style ?? "secondary"} busy={busy} onClick={() => void start()}>
        {!busy && <Icon name="plus" size={18} />}
        {busy ? "Starting…" : (props.label ?? NEW_LABELS[props.kind])}
      </Button>
      {error && (
        <span role="alert" class="text-sm text-danger">
          {error}
        </span>
      )}
    </span>
  );
}
