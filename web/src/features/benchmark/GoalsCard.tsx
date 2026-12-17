import type { components } from "@/api/schema";
import { Badge } from "@/components/ui/badge";
import { faultClassLabel } from "@/features/runbooks/faultClass";

import { formatSeconds, percent } from "./format";
import { BASELINE_RESULT_LABELS, TIME_STATUS_LABELS, systemLabel } from "./labels";

type Goals = components["schemas"]["Goals"];
type AccuracyGoal = components["schemas"]["AccuracyGoal"];

/** Whether a goal was met, always in words beside the colour (NFR-USAB-01). */
function Verdict({ met }: { met: boolean | null }) {
  if (met === null) {
    return <Badge>Not measured</Badge>;
  }
  return <Badge variant={met ? "success" : "destructive"}>{met ? "Met" : "Not met"}</Badge>;
}

function AccuracyLine({ label, goal }: { label: string; goal: AccuracyGoal }) {
  return (
    <li className="flex flex-wrap items-center gap-2">
      <Verdict met={goal.met} />
      <span>
        {label}: {goal.value === null ? "not measured" : percent(goal.value)} against a goal of{" "}
        {percent(goal.goal)}
      </span>
    </li>
  );
}

/** The PRD's goals checked against this run: G1 to G3 for LineageHeal, G4 per fault class. */
export function GoalsCard({ goals }: { goals: Goals | null }) {
  if (goals === null) {
    return (
      <p className="text-muted-foreground text-sm">
        The goals are checked only when LineageHeal is one of the systems in the run.
      </p>
    );
  }
  const time = goals.g2_time;
  const timeMet =
    time.status === "n/a" ? null : time.status === "target met" || time.status === "required met";
  const comparisons = Object.entries(goals.g4_by_class);
  return (
    <div className="flex flex-col gap-4 text-sm">
      <ul className="flex flex-col gap-2">
        <AccuracyLine label="G1, root cause found (top 1)" goal={goals.g1_accuracy} />
        <li className="flex flex-wrap items-center gap-2">
          <Verdict met={timeMet} />
          <span>
            G2, median time to a fix: {formatSeconds(time.median_seconds)} against a target of{" "}
            {formatSeconds(time.target_seconds)} and a limit of{" "}
            {formatSeconds(time.required_seconds)} ({TIME_STATUS_LABELS[time.status]})
          </span>
        </li>
        <AccuracyLine label="G3, patches passing the sandbox" goal={goals.g3_patches} />
      </ul>
      <div>
        <p className="mb-2 font-medium">G4, LineageHeal against the best baseline (top 1)</p>
        {comparisons.length === 0 ? (
          <p className="text-muted-foreground">No fault class had a baseline to compare with.</p>
        ) : (
          <ul className="flex flex-col gap-1">
            {comparisons.map(([name, c]) => (
              <li key={name}>
                {faultClassLabel(name)}: {BASELINE_RESULT_LABELS[c.result].toLowerCase()},{" "}
                {percent(c.lineageheal)} against {percent(c.best_baseline_value)} for the{" "}
                {systemLabel(c.best_baseline).toLowerCase()}
                {c.separated ? ", beyond chance" : ", within chance"}
                {pValue(c.p_value)}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

/** The paired test's p-value in words, or nothing for a report scored before it existed. */
function pValue(p: number | null | undefined): string {
  if (p === null || p === undefined) return "";
  return p < 0.001 ? " (paired test, p < 0.001)" : ` (paired test, p = ${p.toFixed(3)})`;
}
