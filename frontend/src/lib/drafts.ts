/** Drafts on the review page: the same shape the server checks (app/documents/drafts.py).
 * Numbers stay as the text typed, so "12." can be on its way to "12.50"; the server reads them. */

export type Kind = "expense" | "bill" | "invoice" | "inventory";

export const KINDS: { value: Kind; label: string }[] = [
  { value: "expense", label: "Expense" },
  { value: "bill", label: "Bill" },
  { value: "invoice", label: "Invoice" },
  { value: "inventory", label: "Add stock" },
];

export interface Party {
  id: string | null;
  name: string;
  create: boolean;
}

export interface AccountLine {
  description: string;
  account_id: string | null;
  amount: string;
  tax_code_id: string | null;
}

export interface ItemLine {
  item_id: string | null;
  part_number: string;
  description: string;
  qty: string;
  unit_price: string;
  tax_code_id: string | null;
}

export interface NewPart {
  existing_item_id: string | null;
  part_number: string;
  name: string;
  description: string;
  type: "inventory" | "non_inventory" | "service";
  qty_on_hand: string;
  unit_cost: string | null;
  list_price: string | null;
}

interface Common {
  date: string | null;
  doc_number: string;
  memo: string;
  tax_inclusive: boolean;
  total: string | null;
}

export interface ExpenseDraft extends Common {
  kind: "expense";
  vendor: Party;
  payment_type: "CreditCard" | "Cash" | "Check";
  payment_account_id: string | null;
  lines: AccountLine[];
}

export interface BillDraft extends Common {
  kind: "bill";
  vendor: Party;
  due_date: string | null;
  lines: AccountLine[];
  item_lines: ItemLine[];
}

export interface InvoiceDraft extends Common {
  kind: "invoice";
  customer: Party;
  due_date: string | null;
  item_lines: ItemLine[];
}

export interface InventoryDraft {
  kind: "inventory";
  date: string | null;
  income_account_id: string | null;
  expense_account_id: string | null;
  asset_account_id: string | null;
  parts: NewPart[];
}

export type Draft = ExpenseDraft | BillDraft | InvoiceDraft | InventoryDraft;

export interface DraftOut {
  draft: Draft | null;
  problems: string[];
  warnings: string[];
  post_status: "posting" | "posted" | "failed" | null;
  qbo_type: string | null;
  qbo_ids: string[] | null;
  posted_at: string | null;
  post_error: string | null;
  /** Read back from QuickBooks, found as sent, and saved in PartTrail. */
  verified_at?: string | null;
  /** Why that check hasn't finished, if it hasn't. */
  verify_note?: string | null;
}

export interface Ref {
  id: string;
  name: string;
}

export interface Reference {
  expense_accounts: (Ref & { type: string | null })[];
  payment_accounts: (Ref & { type: string | null })[];
  income_accounts: (Ref & { type: string | null })[];
  cogs_accounts: (Ref & { type: string | null })[];
  asset_accounts: (Ref & { type: string | null })[];
  tax_codes: Ref[];
  vendors: Ref[];
}

export const NO_PARTY: Party = { id: null, name: "", create: false };

export function accountLine(): AccountLine {
  return { description: "", account_id: null, amount: "", tax_code_id: null };
}

export function itemLine(): ItemLine {
  return { item_id: null, part_number: "", description: "", qty: "1", unit_price: "", tax_code_id: null };
}

export function newPart(): NewPart {
  return {
    existing_item_id: null,
    part_number: "",
    name: "",
    description: "",
    type: "inventory",
    qty_on_hand: "0",
    unit_cost: null,
    list_price: null,
  };
}

/** A blank draft of `kind`, keeping what still fits from `from` (date, number, memo, total). */
export function blank(kind: Kind, from?: Draft | null): Draft {
  const date = from?.date ?? null;
  const common: Common = {
    date,
    doc_number: from && from.kind !== "inventory" ? from.doc_number : "",
    memo: from && from.kind !== "inventory" ? from.memo : "",
    tax_inclusive: from && from.kind !== "inventory" ? from.tax_inclusive : kind === "expense",
    total: from && from.kind !== "inventory" ? from.total : null,
  };
  const vendor = from && (from.kind === "expense" || from.kind === "bill") ? from.vendor : NO_PARTY;
  switch (kind) {
    case "expense":
      return {
        ...common,
        kind,
        vendor,
        payment_type: "CreditCard",
        payment_account_id: null,
        lines: [accountLine()],
      };
    case "bill":
      return { ...common, kind, vendor, due_date: null, lines: [accountLine()], item_lines: [] };
    case "invoice":
      return { ...common, kind, customer: NO_PARTY, due_date: null, item_lines: [itemLine()] };
    case "inventory":
      return {
        kind,
        date,
        income_account_id: null,
        expense_account_id: null,
        asset_account_id: null,
        parts: [newPart()],
      };
  }
}

function number(text: string | null | undefined): number {
  const value = Number(text);
  return text && Number.isFinite(value) ? value : 0;
}

/** The lines added up, in cents to dodge 0.1 + 0.2. */
export function linesTotal(draft: Draft): number {
  let cents = 0;
  if (draft.kind === "expense" || draft.kind === "bill") {
    for (const line of draft.lines) cents += Math.round(number(line.amount) * 100);
  }
  if (draft.kind === "bill" || draft.kind === "invoice") {
    for (const line of draft.item_lines) cents += Math.round(number(line.qty) * number(line.unit_price) * 100);
  }
  return cents / 100;
}

/** "" in an optional number field means "not given". */
export function optional(text: string): string | null {
  return text.trim() === "" ? null : text.trim();
}
