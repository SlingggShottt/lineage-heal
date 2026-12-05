import type { components } from "@/api/schema";

type Rate = components["schemas"]["Rate"];

const DASH = "—";

/** A 0 to 1 share as a whole percentage. */
export function percent(value: number): string {
  return `${String(Math.round(value * 100))}%`;
}

/**
 * A rate with its Wilson 95% interval, as "72% (60–82%)". A class has about fifteen faults, so a
 * bare percentage would overstate what a gap means (D-89); nothing measured is a dash.
 */
export function formatRate(rate: Rate): string {
  if (rate.value === null) {
    return DASH;
  }
  if (rate.low === null || rate.high === null) {
    return percent(rate.value);
  }
  return `${percent(rate.value)} (${String(Math.round(rate.low * 100))}–${percent(rate.high)})`;
}

/** The counts behind a rate, for a tooltip: "18 of 25". */
export function rateCounts(rate: Rate): string {
  return `${String(rate.hits)} of ${String(rate.total)}`;
}

/** Seconds as people read them: "42 s" under two minutes, "3.5 min" above. */
export function formatSeconds(seconds: number | null): string {
  if (seconds === null) {
    return DASH;
  }
  if (seconds < 120) {
    return `${String(Math.round(seconds))} s`;
  }
  return `${(seconds / 60).toFixed(1)} min`;
}

/** A mean, such as model calls per fault, to one decimal place. */
export function formatMean(value: number | null): string {
  return value === null ? DASH : value.toFixed(1);
}

/** A whole count with thousands separators. */
export function formatCount(value: number | null): string {
  return value === null ? DASH : Math.round(value).toLocaleString("en");
}
