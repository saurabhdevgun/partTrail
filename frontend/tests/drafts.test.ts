import { describe, expect, it } from "vitest";
import { blank, type Draft, linesTotal, optional } from "../src/lib/drafts";

describe("drafts", () => {
  it("a blank draft of each kind", () => {
    const expense = blank("expense");
    expect(expense).toMatchObject({ kind: "expense", tax_inclusive: true, payment_type: "CreditCard" });
    expect(blank("bill")).toMatchObject({ kind: "bill", tax_inclusive: false, item_lines: [] });
    expect(blank("invoice")).toMatchObject({ kind: "invoice", customer: { id: null } });
    expect(blank("inventory")).toMatchObject({ kind: "inventory", parts: [{ qty_on_hand: "0" }] });
  });

  it("switching kind keeps the date, number, note, total and supplier", () => {
    const from: Draft = {
      ...(blank("expense") as Extract<Draft, { kind: "expense" }>),
      date: "2026-12-04",
      doc_number: "A-1",
      memo: "fuel",
      total: "10.00",
      vendor: { id: "v1", name: "Petro", create: false },
    };
    expect(blank("bill", from)).toMatchObject({
      date: "2026-12-04",
      doc_number: "A-1",
      memo: "fuel",
      total: "10.00",
      tax_inclusive: true,
      vendor: { id: "v1" },
    });
    const stock = blank("inventory", from);
    expect(stock.date).toBe("2026-12-04");
    expect(blank("expense", stock)).toMatchObject({ date: "2026-12-04", doc_number: "", vendor: { id: null } });
  });

  it("adds up lines in cents", () => {
    const bill = blank("bill") as Extract<Draft, { kind: "bill" }>;
    bill.lines = [
      { description: "", account_id: null, amount: "0.10", tax_code_id: null },
      { description: "", account_id: null, amount: "0.20", tax_code_id: null },
      { description: "", account_id: null, amount: "abc", tax_code_id: null },
    ];
    bill.item_lines = [{ item_id: null, part_number: "", description: "", qty: "2", unit_price: "1.25", tax_code_id: null }];
    expect(linesTotal(bill)).toBe(2.8);
    expect(linesTotal(blank("inventory"))).toBe(0);
  });

  it("an empty optional number is not given", () => {
    expect(optional("  ")).toBeNull();
    expect(optional(" 12.50 ")).toBe("12.50");
  });
});
