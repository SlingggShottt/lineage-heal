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
