/** The form for checking a draft before it goes to QuickBooks: one layout per kind. */
import { useState } from "preact/hooks";
import {
  type AccountLine,
  accountLine,
  type Draft,
  type InventoryDraft,
  type ItemLine,
  itemLine,
  linesTotal,
  type NewPart,
  newPart,
  optional,
  type Party,
  type Ref,
  type Reference,
} from "../lib/drafts";
import { money } from "../lib/format";
import { useApi, useDebounced } from "../lib/hooks";
import { query } from "../lib/api";
import { Button, Field, Icon, INPUT } from "./ui";

const SMALL = "w-full min-w-0 rounded-lg border border-[#d1d5db] bg-white px-2.5 min-h-11 text-[15px]";

type Change = (draft: Draft) => void;

function Choose(props: {
  id: string;
  label: string;
  value: string | null;
  options: Ref[];
  onChange: (value: string | null) => void;
  disabled: boolean;
  blank?: string;
  class?: string;
}) {
  return (
    <select
      id={props.id}
      aria-label={props.label}
      class={props.class ?? INPUT}
      value={props.value ?? ""}
      disabled={props.disabled}
      onChange={(e) => props.onChange((e.target as HTMLSelectElement).value || null)}
    >
      <option value="">{props.blank ?? "Choose…"}</option>
      {props.options.map((option) => (
        <option key={option.id} value={option.id}>
          {option.name}
        </option>
      ))}
    </select>
  );
}

const NEW = "__new__";

/** A vendor from the list, or a new one made with the name as read. */
function VendorPick(props: {
  vendors: Ref[];
  value: Party;
  onChange: (party: Party) => void;
  disabled: boolean;
}) {
  const { value } = props;
  const selected = value.id ?? (value.create ? NEW : "");
  return (
    <div class="flex flex-col gap-2">
      <select
        id="vendor"
        class={INPUT}
        value={selected}
        disabled={props.disabled}
        onChange={(e) => {
          const picked = (e.target as HTMLSelectElement).value;
          if (picked === NEW) props.onChange({ id: null, name: value.name, create: true });
          else if (picked === "") props.onChange({ id: null, name: value.name, create: false });
          else
            props.onChange({
              id: picked,
              name: props.vendors.find((v) => v.id === picked)?.name ?? "",
              create: false,
            });
        }}
      >
        <option value="">Choose a vendor…</option>
        {props.vendors.map((v) => (
          <option key={v.id} value={v.id}>
            {v.name}
          </option>
        ))}
        <option value={NEW}>New vendor{value.name ? `: ${value.name}` : "…"}</option>
      </select>
      {value.create && (
        <input
          aria-label="New vendor's name"
          class={INPUT}
          maxLength={100}
          value={value.name}
          disabled={props.disabled}
          onInput={(e) => props.onChange({ ...value, name: (e.target as HTMLInputElement).value })}
        />
      )}
    </div>
  );
}

/** Search-then-pick, for lists too long to load whole (customers, parts). */
function SearchPick<T>(props: {
  label: string;
  path: string;
  pick: (data: T) => Ref[];
  value: { id: string | null; name: string };
  onChange: (picked: Ref | null) => void;
  disabled: boolean;
  start?: string;
}) {
  const [text, setText] = useState(props.start ?? "");
  const searched = useDebounced(text.trim(), 250);
  const found = useApi<T>(
    !props.disabled && searched.length >= 2 ? `${props.path}${query({ q: searched, limit: 10 })}` : null,
  );
  const options = found.data ? props.pick(found.data) : [];
  if (props.value.id) {
    return (
      <div class="flex items-center justify-between gap-2 rounded-xl border border-[#d1d5db] px-3.5 min-h-12">
        <span>{props.value.name}</span>
        {!props.disabled && (
          <Button kind="quiet" onClick={() => props.onChange(null)} aria-label={`Change ${props.label}`}>
            Change
          </Button>
        )}
      </div>
    );
  }
  return (
    <div class="flex flex-col gap-2">
      <input
        aria-label={`Search ${props.label}`}
        class={INPUT}
        placeholder="Type 2 letters or more"
        value={text}
        disabled={props.disabled}
        onInput={(e) => setText((e.target as HTMLInputElement).value)}
      />
      {options.length > 0 && (
        <select
          aria-label={`Matching ${props.label}`}
          class={INPUT}
          value=""
          onChange={(e) => {
            const id = (e.target as HTMLSelectElement).value;
            const picked = options.find((o) => o.id === id);
            if (picked) props.onChange(picked);
          }}
        >
          <option value="">{options.length} found — choose one…</option>
          {options.map((o) => (
            <option key={o.id} value={o.id}>
              {o.name}
            </option>
          ))}
        </select>
      )}
    </div>
  );
}

interface CustomersFound {
  customers: { id: string; display_name: string }[];
}
interface PartsFound {
  parts: { id: string; part_number: string; name: string }[];
}

const customersOf = (data: CustomersFound) => data.customers.map((c) => ({ id: c.id, name: c.display_name }));
const partsOf = (data: PartsFound) => data.parts.map((p) => ({ id: p.id, name: `${p.part_number} · ${p.name}` }));

function replaceAt<T>(list: T[], index: number, value: T): T[] {
  return list.map((item, i) => (i === index ? value : item));
}

function AccountLines(props: {
  lines: AccountLine[];
  reference: Reference;
  onChange: (lines: AccountLine[]) => void;
  disabled: boolean;
}) {
  const { lines, reference, disabled } = props;
  return (
    <fieldset class="flex flex-col gap-3">
      <legend class="text-sm font-medium text-[#374151] mb-1">What it was for</legend>
      {lines.map((line, i) => {
        const set = (change: Partial<AccountLine>) => props.onChange(replaceAt(lines, i, { ...line, ...change }));
        const n = i + 1;
        return (
          <div key={i} class="grid grid-cols-2 sm:grid-cols-[2fr_2fr_1fr_1.3fr_auto] gap-2 items-center border border-[#f0f0f3] rounded-xl p-2">
            <input
              aria-label={`Line ${n} description`}
              class={SMALL}
              value={line.description}
              disabled={disabled}
              placeholder="Description"
              onInput={(e) => set({ description: (e.target as HTMLInputElement).value })}
            />
            <Choose
              id={`line-${n}-account`}
              label={`Line ${n} category`}
              class={SMALL}
              value={line.account_id}
              options={reference.expense_accounts}
              disabled={disabled}
              blank="Category…"
              onChange={(account_id) => set({ account_id })}
            />
            <input
              aria-label={`Line ${n} amount`}
              class={SMALL}
              inputMode="decimal"
              value={line.amount}
              disabled={disabled}
              placeholder="0.00"
              onInput={(e) => set({ amount: (e.target as HTMLInputElement).value })}
            />
            <Choose
              id={`line-${n}-tax`}
              label={`Line ${n} tax`}
              class={SMALL}
              value={line.tax_code_id}
              options={reference.tax_codes}
              disabled={disabled}
              blank="Tax…"
              onChange={(tax_code_id) => set({ tax_code_id })}
            />
            {!disabled && lines.length > 1 ? (
              <button
                type="button"
                aria-label={`Remove line ${n}`}
                class="w-11 h-11 grid place-items-center text-muted hover:text-danger"
                onClick={() => props.onChange(lines.filter((_, j) => j !== i))}
              >
                <Icon name="trash" size={18} />
              </button>
            ) : (
              <span />
            )}
          </div>
        );
      })}
      {!disabled && (
        <Button kind="quiet" class="self-start" onClick={() => props.onChange([...lines, accountLine()])}>
          <Icon name="plus" size={18} /> Add a line
        </Button>
      )}
    </fieldset>
  );
}

function ItemLines(props: {
  lines: ItemLine[];
  reference: Reference;
  onChange: (lines: ItemLine[]) => void;
  disabled: boolean;
  legend: string;
  /** Numbering continues after the account lines, as the server counts them in its problems. */
  first: number;
}) {
  const { lines, reference, disabled } = props;
  return (
    <fieldset class="flex flex-col gap-3">
      <legend class="text-sm font-medium text-[#374151] mb-1">{props.legend}</legend>
      {lines.map((line, i) => {
        const set = (change: Partial<ItemLine>) => props.onChange(replaceAt(lines, i, { ...line, ...change }));
        const n = i + props.first;
        return (
          <div key={i} class="flex flex-col gap-2 border border-[#f0f0f3] rounded-xl p-2">
            <SearchPick<PartsFound>
              label={`part for line ${n}`}
              path="/api/parts"
              pick={partsOf}
              start={line.part_number}
              value={{ id: line.item_id, name: line.part_number || line.description }}
              disabled={disabled}
              onChange={(picked) =>
                set(
                  picked
                    ? { item_id: picked.id, part_number: picked.name.split(" · ")[0] ?? "" }
                    : { item_id: null },
                )
              }
            />
            <div class="grid grid-cols-2 sm:grid-cols-[2fr_0.8fr_1fr_1.3fr_auto] gap-2 items-center">
              <input
                aria-label={`Line ${n} description`}
                class={SMALL}
                value={line.description}
                disabled={disabled}
                placeholder="Description"
                onInput={(e) => set({ description: (e.target as HTMLInputElement).value })}
              />
              <input
                aria-label={`Line ${n} quantity`}
                class={SMALL}
                inputMode="decimal"
                value={line.qty}
                disabled={disabled}
                onInput={(e) => set({ qty: (e.target as HTMLInputElement).value })}
              />
              <input
                aria-label={`Line ${n} unit price`}
                class={SMALL}
                inputMode="decimal"
                value={line.unit_price}
                disabled={disabled}
                placeholder="0.00"
                onInput={(e) => set({ unit_price: (e.target as HTMLInputElement).value })}
              />
              <Choose
                id={`item-${n}-tax`}
                label={`Line ${n} tax`}
                class={SMALL}
                value={line.tax_code_id}
                options={reference.tax_codes}
                disabled={disabled}
                blank="Tax…"
                onChange={(tax_code_id) => set({ tax_code_id })}
              />
              {!disabled ? (
                <button
                  type="button"
                  aria-label={`Remove line ${n}`}
                  class="w-11 h-11 grid place-items-center text-muted hover:text-danger"
                  onClick={() => props.onChange(lines.filter((_, j) => j !== i))}
                >
                  <Icon name="trash" size={18} />
                </button>
              ) : (
                <span />
              )}
            </div>
          </div>
        );
      })}
      {!disabled && (
        <Button kind="quiet" class="self-start" onClick={() => props.onChange([...lines, itemLine()])}>
          <Icon name="plus" size={18} /> Add a part line
        </Button>
      )}
    </fieldset>
  );
}

function Parts(props: { draft: InventoryDraft; onChange: Change; disabled: boolean }) {
  const { draft, disabled } = props;
  const setPart = (i: number, change: Partial<NewPart>) =>
    props.onChange({ ...draft, parts: replaceAt(draft.parts, i, { ...draft.parts[i]!, ...change }) });
  return (
    <fieldset class="flex flex-col gap-3">
      <legend class="text-sm font-medium text-[#374151] mb-1">Parts to add ({draft.parts.length})</legend>
      {draft.parts.map((part, i) => {
        const n = i + 1;
        return (
          <div key={i} class="grid grid-cols-2 sm:grid-cols-[1.2fr_2fr_0.8fr_1fr_1fr_auto] gap-2 items-center border border-[#f0f0f3] rounded-xl p-2">
            <input
              aria-label={`Part ${n} number`}
              class={SMALL}
              value={part.part_number}
              disabled={disabled}
              placeholder="Part #"
              onInput={(e) => setPart(i, { part_number: (e.target as HTMLInputElement).value })}
            />
            <input
              aria-label={`Part ${n} name`}
              class={SMALL}
              value={part.name}
              disabled={disabled}
              placeholder="Name"
              onInput={(e) => setPart(i, { name: (e.target as HTMLInputElement).value })}
            />
            <input
              aria-label={`Part ${n} quantity on hand`}
              class={SMALL}
              inputMode="decimal"
              value={part.qty_on_hand}
              disabled={disabled}
              onInput={(e) => setPart(i, { qty_on_hand: (e.target as HTMLInputElement).value })}
            />
            <input
              aria-label={`Part ${n} cost`}
              class={SMALL}
              inputMode="decimal"
              value={part.unit_cost ?? ""}
              disabled={disabled}
              placeholder="Cost"
              onInput={(e) => setPart(i, { unit_cost: optional((e.target as HTMLInputElement).value) })}
            />
            <input
              aria-label={`Part ${n} price`}
              class={SMALL}
              inputMode="decimal"
              value={part.list_price ?? ""}
              disabled={disabled}
              placeholder="Price"
              onInput={(e) => setPart(i, { list_price: optional((e.target as HTMLInputElement).value) })}
            />
            {!disabled && draft.parts.length > 1 ? (
              <button
                type="button"
                aria-label={`Remove part ${n}`}
                class="w-11 h-11 grid place-items-center text-muted hover:text-danger"
                onClick={() => props.onChange({ ...draft, parts: draft.parts.filter((_, j) => j !== i) })}
              >
                <Icon name="trash" size={18} />
              </button>
            ) : (
              <span />
            )}
          </div>
        );
      })}
      {!disabled && (
        <Button kind="quiet" class="self-start" onClick={() => props.onChange({ ...draft, parts: [...draft.parts, newPart()] })}>
          <Icon name="plus" size={18} /> Add a part
        </Button>
      )}
    </fieldset>
  );
}

function input(e: Event): string {
  return (e.target as HTMLInputElement).value;
}

export function DraftEditor(props: {
  draft: Draft;
  reference: Reference;
  onChange: Change;
  disabled: boolean;
}) {
  const { draft, reference, disabled, onChange } = props;

  if (draft.kind === "inventory") {
    return (
      <div class="flex flex-col gap-4">
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <Field id="date" label="Counted on">
            <input id="date" type="date" class={INPUT} value={draft.date ?? ""} disabled={disabled}
              onInput={(e) => onChange({ ...draft, date: input(e) || null })} />
          </Field>
          <Field id="income" label="Sales go to">
            <Choose id="income" label="Sales go to" value={draft.income_account_id} options={reference.income_accounts}
              disabled={disabled} onChange={(income_account_id) => onChange({ ...draft, income_account_id })} />
          </Field>
          <Field id="cogs" label="Cost of goods sold">
            <Choose id="cogs" label="Cost of goods sold" value={draft.expense_account_id} options={reference.cogs_accounts}
              disabled={disabled} onChange={(expense_account_id) => onChange({ ...draft, expense_account_id })} />
          </Field>
          <Field id="asset" label="Inventory asset">
            <Choose id="asset" label="Inventory asset" value={draft.asset_account_id} options={reference.asset_accounts}
              disabled={disabled} onChange={(asset_account_id) => onChange({ ...draft, asset_account_id })} />
          </Field>
        </div>
        <Parts draft={draft} onChange={onChange} disabled={disabled} />
      </div>
    );
  }

  const total = linesTotal(draft);
  return (
    <div class="flex flex-col gap-4">
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
        {draft.kind === "invoice" ? (
          <Field id="customer" label="Customer">
            <SearchPick<CustomersFound>
              label="customer"
              path="/api/customers"
              pick={customersOf}
              start={draft.customer.name}
              value={draft.customer}
              disabled={disabled}
              onChange={(picked) =>
                onChange({
                  ...draft,
                  customer: picked ? { id: picked.id, name: picked.name, create: false } : { ...draft.customer, id: null },
                })
              }
            />
          </Field>
        ) : (
          <Field id="vendor" label={draft.kind === "expense" ? "Paid to" : "Vendor"}>
            <VendorPick vendors={reference.vendors} value={draft.vendor} disabled={disabled}
              onChange={(vendor) => onChange({ ...draft, vendor })} />
          </Field>
        )}
        <Field id="date" label="Date">
          <input id="date" type="date" class={INPUT} value={draft.date ?? ""} disabled={disabled}
            onInput={(e) => onChange({ ...draft, date: input(e) || null })} />
        </Field>
        {draft.kind === "expense" ? (
          <>
            <Field id="paid-how" label="Paid by">
              <select id="paid-how" class={INPUT} value={draft.payment_type} disabled={disabled}
                onChange={(e) => onChange({ ...draft, payment_type: input(e) as typeof draft.payment_type })}>
                <option value="CreditCard">Card</option>
                <option value="Cash">Cash or debit</option>
                <option value="Check">Cheque</option>
              </select>
            </Field>
            <Field id="paid-from" label="Paid from">
              <Choose id="paid-from" label="Paid from" value={draft.payment_account_id} options={reference.payment_accounts}
                disabled={disabled} onChange={(payment_account_id) => onChange({ ...draft, payment_account_id })} />
            </Field>
          </>
        ) : (
          <Field id="due" label="Due">
            <input id="due" type="date" class={INPUT} value={draft.due_date ?? ""} disabled={disabled}
              onInput={(e) => onChange({ ...draft, due_date: input(e) || null })} />
          </Field>
        )}
        <Field id="number" label={draft.kind === "invoice" ? "Invoice number" : "Reference number"}>
          <input id="number" class={INPUT} maxLength={21} value={draft.doc_number} disabled={disabled}
            onInput={(e) => onChange({ ...draft, doc_number: input(e) })} />
        </Field>
      </div>

      {draft.kind !== "invoice" && (
        <AccountLines lines={draft.lines} reference={reference} disabled={disabled}
          onChange={(lines) => onChange({ ...draft, lines })} />
      )}
      {draft.kind !== "expense" && (
        <ItemLines
          lines={draft.item_lines}
          reference={reference}
          disabled={disabled}
          legend={draft.kind === "bill" ? "Parts bought" : "Parts sold"}
          first={draft.kind === "bill" ? draft.lines.length + 1 : 1}
          onChange={(item_lines) => onChange({ ...draft, item_lines })}
        />
      )}

      <div class="grid grid-cols-1 sm:grid-cols-2 gap-4 items-end">
        <Field id="total" label="Total on the document" hint={`The lines add up to ${money(String(total))}.`}>
          <input id="total" class={INPUT} inputMode="decimal" value={draft.total ?? ""} disabled={disabled}
            onInput={(e) => onChange({ ...draft, total: optional(input(e)) })} />
        </Field>
        <label class="flex items-center gap-2 min-h-12">
          <input type="checkbox" class="w-5 h-5" checked={draft.tax_inclusive} disabled={disabled}
            onChange={(e) => onChange({ ...draft, tax_inclusive: (e.target as HTMLInputElement).checked })} />
          Amounts include tax
        </label>
      </div>
      <Field id="memo" label="Note">
        <input id="memo" class={INPUT} maxLength={4000} value={draft.memo} disabled={disabled}
          onInput={(e) => onChange({ ...draft, memo: input(e) })} />
      </Field>
    </div>
  );
}
