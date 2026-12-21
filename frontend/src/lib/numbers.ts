/**
 * Locale-safe Polish decimal parsing & presentation helpers.
 * Note: Rounding is strictly for UI display; never round intermediate edit payloads.
 */

const FINITE_DECIMAL_RE = /^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)$/;

export function parseDecimalInput(raw: string): number | null {
  const cleaned = raw.trim().replace(/[ \u00a0]+/g, "");
  if (!cleaned) return null;
  // Reject ambiguous mixed separators like "1,234.56" or "1.234,56"
  if (cleaned.includes(",") && cleaned.includes(".")) return null;
  if (!FINITE_DECIMAL_RE.test(cleaned)) return null;
  const normalized = cleaned.replace(",", ".");
  const value = Number(normalized);
  if (!Number.isFinite(value)) return null;
  return value;
}

export function formatPlNumber(value: number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "brak danych";
  }
  const factor = 10 ** decimals;
  const sign = value < 0 ? -1 : 1;
  const rounded = (sign * Math.round((Math.abs(value) + Number.EPSILON) * factor)) / factor;
  const safe = Object.is(rounded, -0) || rounded === 0 ? 0 : rounded;
  return safe.toFixed(decimals).replace(".", ",");
}

export function formatSignedPlNumber(value: number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "brak danych";
  }
  const formatted = formatPlNumber(value, decimals);
  if (value > 0 && formatted !== `0,${"0".repeat(decimals)}` && formatted !== "0") {
    return `+${formatted}`;
  }
  return formatted;
}

export function formatMeters(value: number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "brak danych";
  }
  return `${formatPlNumber(value, decimals)} m`;
}

export function formatArea(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "brak danych";
  }
  return `${formatPlNumber(value, 2)} m²`;
}

export function formatVolume(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "brak danych";
  }
  return `${formatPlNumber(value, 2)} m³`;
}

export function toInputValue(value: number | null | undefined, decimals = 3): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "";
  const factor = 10 ** decimals;
  const sign = value < 0 ? -1 : 1;
  const rounded = (sign * Math.round((Math.abs(value) + Number.EPSILON) * factor)) / factor;
  const safe = Object.is(rounded, -0) || rounded === 0 ? 0 : rounded;
  const fixed = decimals > 0 ? safe.toFixed(decimals).replace(/\.?0+$/, "") : safe.toFixed(0);
  return (fixed === "-0" ? "0" : fixed).replace(".", ",");
}
