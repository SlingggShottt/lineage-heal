import type { components } from "@/api/schema";

type TimeStatus = components["schemas"]["TimeGoal"]["status"];
type BaselineResult = components["schemas"]["BaselineComparison"]["result"];
type HeldoutPatch = components["schemas"]["HeldoutRow"]["patch"];

// Records over the API's own values: when the report gains a value and the types are
// regenerated, this file stops compiling until the new value has words (D-64).
export const TIME_STATUS_LABELS: Record<TimeStatus, string> = {
  "target met": "Target met",
  "required met": "Within the limit, not the target",
  missed: "Missed",
  "n/a": "Not measured",
};

export const BASELINE_RESULT_LABELS: Record<BaselineResult, string> = {
  ahead: "Ahead",
  tied: "Tied",
  behind: "Behind",
};

export const HELDOUT_PATCH_LABELS: Record<HeldoutPatch, string> = {
  passed: "Passed the sandbox",
  failed: "Failed the sandbox",
  none: "No patch",
};

// System names are plain strings in the report, so an unknown one is shown as it is.
const SYSTEM_LABELS: Record<string, string> = {
  lineageheal: "LineageHeal",
  "rule-based": "Rule-based baseline",
  "plain-llm": "Plain-LLM baseline",
  none: "No system (scenarios only)",
};

/** A benchmark system's name in words. */
export function systemLabel(name: string): string {
  return SYSTEM_LABELS[name] ?? name;
}
