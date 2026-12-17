import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { components } from "@/api/schema";
import { fakeApi, renderApp } from "@/test/render";

type Report = components["schemas"]["BenchmarkReport"];
type Scope = components["schemas"]["Scope"];
type Rate = components["schemas"]["Rate"];
type Summary = components["schemas"]["BenchmarkRunSummary"];

const ANONYMOUS = { body: { signed_in: false, is_approver: false } };

function rate(hits: number, total: number, low: number, high: number): Rate {
  return { hits, total, value: hits / total, low, high };
}

const NOTHING: Rate = { hits: 0, total: 0, value: null, low: null, high: null };

function scope(top1: Rate, overrides: Partial<Scope> = {}): Scope {
  return {
    attempted: 25,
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
    ...overrides,
  };
}

// Invented numbers, shaped like a real report: no benchmark run has been published yet.
const REPORT: Report = {
  run_id: "r2",
  generated_at: "2026-12-04T10:00:00+00:00",
  test_cases: 75,
  ignored_seed_results: 0,
  manifest: {
    created_at: "2026-12-04T08:00:00+00:00",
    lockfile_sha256: "abcdef0123456789abcdef",
    models: { standard: "openai/gpt-oss-120b" },
    temperature: 0,
    prompts: ["investigator.step.v3", "fixer.patch.v1"],
    systems: ["lineageheal", "rule-based"],
    cases: 77,
  },
  systems: [
    {
      name: "lineageheal",
      overall: scope(rate(18, 25, 0.52, 0.86), {
        patches_produced: 10,
        patch_pass: rate(8, 10, 0.49, 0.94),
        time_median: 95,
        time_p90: 210,
        calls_mean: 7.25,
        tokens_mean: 12345.6,
        errored: 1,
      }),
      by_class: {
        nulls: scope(rate(4, 5, 0.38, 0.96)),
        schema_drift: scope(rate(5, 5, 0.57, 1)),
      },
      heldout: [
        {
          case_id: "nse-heldout-002",
          status: "completed",
          top1: true,
          top3: true,
          fix_location_ok: true,
          patch: "passed",
          seconds: 150,
        },
        {
          case_id: "nse-heldout-001",
          status: "errored",
          top1: false,
          top3: false,
          fix_location_ok: null,
          patch: "none",
          seconds: null,
        },
      ],
    },
    {
      name: "rule-based",
      overall: scope(rate(6, 25, 0.11, 0.43)),
      by_class: { schema_drift: scope(rate(2, 5, 0.12, 0.77)) },
      heldout: [],
    },
  ],
  goals: {
    g1_accuracy: { value: 0.72, goal: 0.7, met: true },
    g2_time: {
      median_seconds: 95,
      target_seconds: 300,
      required_seconds: 600,
      status: "target met",
    },
    g3_patches: { value: 0.8, goal: 0.7, met: true },
    g4_by_class: {
      schema_drift: {
        lineageheal: 1,
        best_baseline: "rule-based",
        best_baseline_value: 0.4,
        result: "ahead",
        separated: true,
        p_value: 0.0078,
      },
    },
  },
  paired: [],
};

const OLDER: Report = { ...REPORT, run_id: "r1", generated_at: "2026-12-01T10:00:00+00:00" };

function summary(report: Report): Summary {
  return {
    run_id: report.run_id,
    generated_at: report.generated_at,
    test_cases: report.test_cases,
    systems: [],
  };
}

function page(items: Summary[]) {
  return { body: { items, total: items.length, limit: 100, offset: 0 } };
}

describe("the benchmark screen", () => {
  it("says how a run gets published when there is none, and asks for no report", async () => {
    const api = fakeApi({ "/me": ANONYMOUS, "/benchmark/runs": page([]) });

    renderApp("/benchmark", api.fetch);

    expect(await screen.findByText("No benchmark run published yet")).toBeInTheDocument();
    expect(screen.getByText(/lineageheal bench publish/)).toBeInTheDocument();
    expect(api.seen.some((r) => r.url.includes("/benchmark/runs/"))).toBe(false);
  });

  it("shows the newest run by default, each rate with its interval and counts", async () => {
    const api = fakeApi({
      "/me": ANONYMOUS,
      "/benchmark/runs": page([summary(REPORT), summary(OLDER)]),
      "/benchmark/runs/r2": { body: REPORT },
    });

    renderApp("/benchmark", api.fetch);

    const overall = await screen.findByRole("table", { name: /over all test faults/ });
    const row = within(overall).getByRole("row", { name: /LineageHeal/ });
    const cell = within(row).getAllByText("72% (52–86%)")[0];
    expect(cell).toHaveAttribute("title", "18 of 25");
    expect(row).toHaveTextContent("80% (49–94%)");
    expect(row).toHaveTextContent("95 s / 3.5 min");
    expect(row).toHaveTextContent("7.3");
    expect(row).toHaveTextContent("12,346");
    expect(row).toHaveTextContent("25 (1 crashed)");
    expect(within(overall).getByRole("row", { name: /Rule-based baseline/ })).toHaveTextContent(
      "—",
    );
  });

  it("lists the fault classes in the project's order, with a dash where a system has none", async () => {
    const api = fakeApi({
      "/me": ANONYMOUS,
      "/benchmark/runs": page([summary(REPORT)]),
      "/benchmark/runs/r2": { body: REPORT },
    });

    renderApp("/benchmark", api.fetch);

    const table = await screen.findByRole("table", { name: /per fault class/ });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getByRole("rowheader").textContent)).toEqual([
      "Schema drift",
      "Nulls",
    ]);
    expect(rows[1]).toHaveTextContent("80% (38–96%)—");
  });

  it("states each goal in words, and whether a lead is beyond chance", async () => {
    const api = fakeApi({
      "/me": ANONYMOUS,
      "/benchmark/runs": page([summary(REPORT)]),
      "/benchmark/runs/r2": { body: REPORT },
    });

    renderApp("/benchmark", api.fetch);

    const heading = await screen.findByRole("heading", { name: "Goals" });
    const goals = heading.closest("section") as HTMLElement;
    expect(goals).toHaveTextContent("G1, root cause found (top 1): 72% against a goal of 70%");
    expect(goals).toHaveTextContent("Met");
    expect(goals).toHaveTextContent("95 s against a target of 5.0 min and a limit of 10.0 min");
    expect(goals).toHaveTextContent(
      "Schema drift: ahead, 100% against 40% for the rule-based baseline, beyond chance (paired test, p = 0.008)",
    );
  });

  it("shows the held-out replay case by case, and a crash as a miss", async () => {
    const api = fakeApi({
      "/me": ANONYMOUS,
      "/benchmark/runs": page([summary(REPORT)]),
      "/benchmark/runs/r2": { body: REPORT },
    });

    renderApp("/benchmark", api.fetch);

    const table = await screen.findByRole("table", { name: /Held-out replay/ });
    const passed = within(table).getByRole("row", { name: /nse-heldout-002/ });
    expect(passed).toHaveTextContent("YesYesYesPassed the sandbox2.5 min");
    const crashed = within(table).getByRole("row", { name: /nse-heldout-001/ });
    expect(crashed).toHaveTextContent("The system crashed, which counts as a miss");
  });

  it("says what produced the run, and why goals are missing when LineageHeal was not in it", async () => {
    const baselinesOnly: Report = { ...REPORT, goals: null };
    const api = fakeApi({
      "/me": ANONYMOUS,
      "/benchmark/runs": page([summary(baselinesOnly)]),
      "/benchmark/runs/r2": { body: baselinesOnly },
    });

    renderApp("/benchmark", api.fetch);

    const heading = await screen.findByRole("heading", { name: "About this run" });
    const details = heading.closest("section") as HTMLElement;
    expect(details).toHaveTextContent("standard: openai/gpt-oss-120b at temperature 0");
    expect(details).toHaveTextContent("investigator.step.v3, fixer.patch.v1");
    expect(within(details).getByTitle("abcdef0123456789abcdef")).toHaveTextContent("abcdef012345");
    expect(
      screen.getByText(/checked only when LineageHeal is one of the systems/),
    ).toBeInTheDocument();
  });

  it("switches runs with the picker and keeps the choice in the address", async () => {
    const api = fakeApi({
      "/me": ANONYMOUS,
      "/benchmark/runs": page([summary(REPORT), summary(OLDER)]),
      "/benchmark/runs/r2": { body: REPORT },
      "/benchmark/runs/r1": { body: OLDER },
    });
    renderApp("/benchmark", api.fetch);
    const picker = await screen.findByRole("combobox", { name: "Run" });

    await userEvent.selectOptions(picker, "r1");

    expect(await screen.findByRole("combobox", { name: "Run" })).toHaveValue("r1");
    expect(api.seen.some((r) => r.url.endsWith("/benchmark/runs/r1"))).toBe(true);
  });

  it("says why a run named in the address could not be shown", async () => {
    const api = fakeApi({
      "/me": ANONYMOUS,
      "/benchmark/runs": page([summary(REPORT)]),
      "/benchmark/runs/gone": {
        status: 404,
        body: {
          type: "urn:lineageheal:problem:not-found",
          title: "Not found",
          status: 404,
          detail: "There is no published benchmark run 'gone'.",
        },
      },
    });

    renderApp("/benchmark/gone", api.fetch);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The run gone could not be loaded");
    expect(alert).toHaveTextContent("There is no published benchmark run 'gone'.");
  });

  it("offers a retry when the list of runs fails", async () => {
    let calls = 0;
    const api = fakeApi({
      "/me": ANONYMOUS,
      "/benchmark/runs": () => {
        calls += 1;
        return calls === 1 ? { status: 503, body: { title: "Down", status: 503 } } : page([]);
      },
    });
    renderApp("/benchmark", api.fetch);

    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));

    expect(await screen.findByText("No benchmark run published yet")).toBeInTheDocument();
  });

  it("is reachable from the header", async () => {
    const api = fakeApi({ "/me": ANONYMOUS, "/benchmark/runs": page([]) });

    renderApp("/benchmark", api.fetch);

    expect(await screen.findByRole("link", { name: "Benchmark" })).toHaveAttribute(
      "href",
      "/benchmark",
    );
  });
});
