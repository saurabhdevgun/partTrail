import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GlobalSearch, hitsFrom } from "../src/components/GlobalSearch";
import { goTo, server } from "./helpers";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const FOUND = {
  parts: [{ id: "p-11", part_number: "BC-3030", name: "Brake chamber", qty_on_hand: "2.0000" }],
  customers: [{ id: "c-58", display_name: "Ridgeway Haulage", city: "Mississauga" }],
  invoices: [
    { id: "i-1", doc_number: "INV-2041", total: "1240.00", customer_id: "c-58", customer_name: "Ridgeway Haulage" },
    { id: "i-2", doc_number: null, total: "100.00", customer_id: null, customer_name: null },
  ],
};

function typeIn(text: string) {
  const box = screen.getByRole("combobox");
  fireEvent.focus(box);
  fireEvent.input(box, { target: { value: text } });
  return box;
}

describe("GlobalSearch", () => {
  it("turns results into links", () => {
    const hits = hitsFrom(FOUND);
    expect(hits.map((h) => [h.group, h.title, h.href])).toEqual([
      ["Parts", "BC-3030", "/parts/p-11"],
      ["Customers", "Ridgeway Haulage", "/customers/c-58"],
      ["Invoices", "INV-2041", "/customers/c-58"],
      ["Invoices", "Invoice", null],
    ]);
    expect(hits[2].detail).toBe("Ridgeway Haulage · $1,240.00");
    expect(hitsFrom({ ...FOUND, customers: [{ ...FOUND.customers[0], city: null }] })[1].detail).toBe("");
    expect(hitsFrom(undefined)).toEqual([]);
  });

  it("shows results and opens one with the keyboard", async () => {
    goTo("/");
    const calls = server({ "/api/search": FOUND });
    render(<GlobalSearch />);
    const box = typeIn("ridge");
    expect(await screen.findByRole("option", { name: /Ridgeway Haulage.*Customers/ })).toBeTruthy();
    expect(calls.at(-1)?.url.searchParams.get("q")).toBe("ridge");
    fireEvent.keyDown(box, { key: "ArrowDown" });
    fireEvent.keyDown(box, { key: "ArrowDown" });
    fireEvent.keyDown(box, { key: "ArrowUp" });
    await waitFor(() => expect(box.getAttribute("aria-activedescendant")).toBe("hit-cc-58"));
    fireEvent.keyDown(box, { key: "Enter" });
    expect(window.location.pathname).toBe("/customers/c-58");
    expect((box as HTMLInputElement).value).toBe("");
  });

  it("opens a result with the mouse", async () => {
    goTo("/");
    server({ "/api/search": FOUND });
    render(<GlobalSearch />);
    typeIn("bc");
    const part = await screen.findByRole("option", { name: /BC-3030/ });
    fireEvent.mouseEnter(part);
    fireEvent.mouseDown(part);
    expect(window.location.pathname).toBe("/parts/p-11");
  });

  it("ignores a result with nowhere to go", async () => {
    goTo("/");
    server({ "/api/search": { parts: [], customers: [], invoices: [FOUND.invoices[1]] } });
    render(<GlobalSearch />);
    const box = typeIn("100");
    await screen.findByRole("option", { name: /Invoice/ });
    fireEvent.keyDown(box, { key: "Enter" });
    expect(window.location.pathname).toBe("/");
  });

  it("says when nothing matches, and closes with Escape", async () => {
    goTo("/");
    server({ "/api/search": { parts: [], customers: [], invoices: [] } });
    render(<GlobalSearch />);
    const box = typeIn("zzz");
    expect(await screen.findByText("Nothing matches “zzz”.")).toBeTruthy();
    fireEvent.keyDown(box, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    fireEvent.keyDown(box, { key: "ArrowDown" });
    expect(screen.getByRole("listbox")).toBeTruthy();
    fireEvent.keyDown(box, { key: "Tab" });
  });

  it("closes when leaving the box", async () => {
    goTo("/");
    server({ "/api/search": FOUND });
    render(<GlobalSearch />);
    const box = typeIn("ridge");
    await screen.findByRole("listbox");
    fireEvent.blur(box);
    await waitFor(() => expect(screen.queryByRole("listbox")).toBeNull());
  });

  it("jumps to the search box with Ctrl+K or ⌘K", () => {
    goTo("/");
    server({});
    render(<GlobalSearch />);
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(document.activeElement).toBe(screen.getByRole("combobox"));
    (document.activeElement as HTMLElement).blur();
    fireEvent.keyDown(window, { key: "K", metaKey: true });
    expect(document.activeElement).toBe(screen.getByRole("combobox"));
    fireEvent.keyDown(window, { key: "k" });
  });
});
