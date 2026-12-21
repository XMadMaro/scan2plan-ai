import { describe, expect, it } from "vitest";
import {
  formatArea,
  formatMeters,
  formatPlNumber,
  formatSignedPlNumber,
  parseDecimalInput,
  toInputValue,
} from "@/lib/numbers";

describe("parseDecimalInput", () => {
  it("accepts both comma and dot decimal separators", () => {
    expect(parseDecimalInput("4,25")).toBeCloseTo(4.25);
    expect(parseDecimalInput("4.25")).toBeCloseTo(4.25);
    expect(parseDecimalInput("  0,15  ")).toBeCloseTo(0.15);
    expect(parseDecimalInput("-1,5")).toBeCloseTo(-1.5);
    expect(parseDecimalInput(".75")).toBeCloseTo(0.75);
    expect(parseDecimalInput(",75")).toBeCloseTo(0.75);
    expect(parseDecimalInput("1 2,5")).toBeCloseTo(12.5);
  });

  it("rejects empty, non-finite, ambiguous mixed separators, and garbage", () => {
    expect(parseDecimalInput("")).toBeNull();
    expect(parseDecimalInput("   ")).toBeNull();
    expect(parseDecimalInput("NaN")).toBeNull();
    expect(parseDecimalInput("Infinity")).toBeNull();
    expect(parseDecimalInput("-Infinity")).toBeNull();
    expect(parseDecimalInput("1,234.56")).toBeNull();
    expect(parseDecimalInput("1.234,56")).toBeNull();
    expect(parseDecimalInput("4.25m")).toBeNull();
    expect(parseDecimalInput("abc")).toBeNull();
    expect(parseDecimalInput("1\t2,3")).toBeNull();
    expect(parseDecimalInput("1\n2")).toBeNull();
  });
});

describe("Polish numeric formatting", () => {
  it("formats numbers with Polish comma and handles null honestly", () => {
    expect(formatPlNumber(12.345, 2)).toBe("12,35");
    expect(formatPlNumber(-0.005, 2)).toBe("-0,01");
    expect(formatPlNumber(-0, 2)).toBe("0,00");
    expect(formatPlNumber(null)).toBe("brak danych");
    expect(formatPlNumber(Number.NaN)).toBe("brak danych");
    expect(formatSignedPlNumber(0.5, 2)).toBe("+0,50");
    expect(formatSignedPlNumber(-0.5, 2)).toBe("-0,50");
    expect(formatSignedPlNumber(0, 2)).toBe("0,00");
    expect(formatMeters(3.2)).toBe("3,20 m");
    expect(formatArea(35.82)).toBe("35,82 m²");
    expect(formatArea(null)).toBe("brak danych");
    expect(toInputValue(4.2, 3)).toBe("4,2");
    expect(toInputValue(100, 0)).toBe("100");
    expect(toInputValue(-0.00001, 4)).toBe("0");
    expect(toInputValue(null)).toBe("");
  });
});
