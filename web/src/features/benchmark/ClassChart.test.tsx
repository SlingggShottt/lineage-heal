import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { components } from "@/api/schema";

import { ClassChart } from "./ClassChart";

type Rate = components["schemas"]["Rate"];
type Scope = components["schemas"]["Scope"];
type SystemReport = components["schemas"]["SystemReport"];

const NOTHING: Rate = { hits: 0, total: 0, value: null, low: null, high: null };

function scope(top1: Rate): Scope {
  return {
    attempted: 5,
    errored: 0,
    scenario_failed: 0,
    top1,
    top3: top1,
    fix_location: top1,
    patches_produced: 0,
    patch_pass: NOTHING,
    patch_coverage: NOTHING,
    time_median: null,
    time_p90: null,
    calls_mean: null,
    tokens_mean: null,
    tokens_total: 0,
  };
}

function system(name: string, byClass: Record<string, Rate>): SystemReport {
  const by_class = Object.fromEntries(Object.entries(byClass).map(([k, r]) => [k, scope(r)]));
  return { name, overall: scope(NOTHING), by_class, heldout: [] };
}

const SYSTEMS = [
  system("lineageheal", {
    nulls: { hits: 4, total: 5, value: 0.8, low: 0.376, high: 0.964 },
    schema_drift: { hits: 0, total: 5, value: 0, low: 0, high: 0.434 },
  }),
  system("rule-based", {
    schema_drift: { hits: 2, total: 5, value: 0.4, low: 0.118, high: 0.769 },
  }),
];

function row(name: string, index: number): HTMLElement {
  return document.querySelectorAll<HTMLElement>(`[data-system="${name}"]`)[index] as HTMLElement;
}

describe("the per-class chart", () => {
  it("is one labelled image that points to the table, with a panel per class in order", () => {
    render(<ClassChart systems={SYSTEMS} />);

    const chart = screen.getByRole("img");
    expect(chart).toHaveAccessibleName(/same figures are in the table below/);
    expect(chart).toHaveTextContent(/^Schema drift.*Nulls/);
  });

  it("puts the dot at the rate and the line across its interval", () => {
    render(<ClassChart systems={SYSTEMS} />);

    const nulls = row("lineageheal", 1);
    expect(nulls.querySelector("circle")).toHaveAttribute("cx", "80.0%");
    const interval = nulls.querySelectorAll("line")[3];
    expect(interval).toHaveAttribute("x1", "37.6%");
    expect(interval).toHaveAttribute("x2", "96.4%");
    expect(nulls).toHaveTextContent("80% (38–96%)");
  });

  it("draws a zero rate as a dot, not as nothing", () => {
    render(<ClassChart systems={SYSTEMS} />);

    expect(row("lineageheal", 0).querySelector("circle")).toHaveAttribute("cx", "0.0%");
  });

  it("shows a dash and no dot for a system with no faults in the class", () => {
    render(<ClassChart systems={SYSTEMS} />);

    const missing = row("rule-based", 1);
    expect(missing.querySelector("circle")).toBeNull();
    expect(missing).toHaveTextContent("—");
    expect(missing).toHaveAttribute("title", "Rule-based baseline, Nulls: not scored");
  });

  it("names the system, class, rate and counts on hover, and colours only LineageHeal", () => {
    render(<ClassChart systems={SYSTEMS} />);

    expect(row("rule-based", 0)).toHaveAttribute(
      "title",
      "Rule-based baseline, Schema drift: 40% (12–77%), 2 of 5",
    );
    expect(row("lineageheal", 0)).toHaveClass("text-chart-emphasis");
    expect(row("rule-based", 0)).toHaveClass("text-muted-foreground");
  });
});
