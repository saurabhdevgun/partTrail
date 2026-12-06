import { describe, expect, it } from "vitest";
import { ago, day, initials, money, moneyRound, percent, qty } from "../src/lib/format";

describe("format", () => {
  it("shows money", () => {
    expect(money("1240")).toBe("$1,240.00");
    expect(money("-3.5")).toContain("3.50");
    expect(money("100", "USD")).toContain("US$");
    expect(money(null)).toBe("—");
    expect(moneyRound("4819.6")).toBe("$4,820");
    expect(moneyRound(undefined)).toBe("—");
  });

  it("shows quantities without trailing zeros", () => {
    expect(qty("2.0000")).toBe("2");
    expect(qty("1.5000")).toBe("1.5");
    expect(qty(null)).toBe("—");
  });

  it("shows calendar dates as written, whatever the time zone", () => {
    expect(day("2026-11-28")).toMatch(/Nov\.? 28, 2026/);
    expect(day(null)).toBe("—");
  });

  it("shows percentages with a real minus sign", () => {
    expect(percent("-15.00")).toBe("−15%");
    expect(percent("8.4")).toBe("+8%");
    expect(percent("0.2")).toBe("0%");
    expect(percent(null)).toBe("—");
  });

  it("says how long ago", () => {
    const now = Date.parse("2026-12-06T12:00:00Z");
    expect(ago("2026-12-06T11:59:40Z", now)).toBe("just now");
    expect(ago("2026-12-06T11:56:00Z", now)).toBe("4 min ago");
    expect(ago("2026-12-06T09:00:00Z", now)).toBe("3 h ago");
    expect(ago("2026-12-05T10:00:00Z", now)).toBe("yesterday");
    expect(ago("2026-12-01T10:00:00Z", now)).toBe("5 days ago");
    expect(ago("2026-12-07T10:00:00Z", now)).toBe("just now");
    expect(ago(null)).toBe("never");
    expect(ago("2026-12-06T11:00:00Z")).toMatch(/ago|just now|yesterday/);
  });

  it("makes initials", () => {
    expect(initials("Ridgeway Haulage Ltd")).toBe("RH");
    expect(initials("acme")).toBe("A");
    expect(initials("— & —")).toBe("");
  });
});
