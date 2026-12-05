import { Link } from "react-router";

import type { components } from "@/api/schema";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { formatRate, formatSeconds, rateCounts } from "@/features/benchmark/format";
import { systemLabel } from "@/features/benchmark/labels";
import { useBenchmarkRuns } from "@/features/benchmark/useBenchmark";

import { LoadError } from "./LoadError";

type Headline = components["schemas"]["SystemHeadline"];

// Systems that are not baselines: LineageHeal itself, and the runner's scenario-only system.
const NOT_BASELINES = new Set(["lineageheal", "none"]);

/** The baseline with the highest measured top-1 rate, for context beside LineageHeal's. */
function bestBaseline(systems: Headline[]): Headline | undefined {
  return systems
    .filter((s) => !NOT_BASELINES.has(s.name) && s.top1.value !== null)
    .reduce<Headline | undefined>(
      (best, s) => (best && (best.top1.value ?? 0) >= (s.top1.value ?? 0) ? best : s),
      undefined,
    );
}

/**
 * The latest published benchmark run in three numbers (FR-UI-01), with the best baseline's top-1
 * beside LineageHeal's so a figure is never read without its comparison. It reads the run list
 * the benchmark screen already asks for, whose summaries carry these numbers (D-101).
 */
export function BenchmarkCard() {
  const { data, error, isPending, isError, refetch } = useBenchmarkRuns();
  const run = data?.items[0];
  const ours = run?.systems.find((s) => s.name === "lineageheal");
  const baseline = run ? bestBaseline(run.systems) : undefined;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Benchmark</CardTitle>
        <CardDescription>
          {run
            ? `The latest published run, on ${String(run.test_cases)} test faults.`
            : "LineageHeal against two baselines on injected faults."}
        </CardDescription>
      </CardHeader>
      <CardContent className="text-sm">
        {isPending && (
          <Skeleton role="status" aria-label="Loading the benchmark" className="h-12" />
        )}
        {isError && (
          <LoadError
            what="The benchmark"
            error={error}
            onRetry={() => {
              void refetch();
            }}
          />
        )}
        {data && !run && <p className="text-muted-foreground">No benchmark run published yet.</p>}
        {run && !ours && <p className="text-muted-foreground">LineageHeal was not in this run.</p>}
        {run && ours && (
          <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-2">
            <dt className="text-muted-foreground">Root cause named first</dt>
            <dd className="tabular-nums">
              <span title={rateCounts(ours.top1)}>LineageHeal {formatRate(ours.top1)}</span>
              {baseline && (
                <span className="text-muted-foreground block" title={rateCounts(baseline.top1)}>
                  {systemLabel(baseline.name)} {formatRate(baseline.top1)}
                </span>
              )}
            </dd>
            <dt className="text-muted-foreground">Patches passing the sandbox</dt>
            <dd className="tabular-nums" title={rateCounts(ours.patch_pass)}>
              {formatRate(ours.patch_pass)}
            </dd>
            <dt className="text-muted-foreground">Median time</dt>
            <dd className="tabular-nums">{formatSeconds(ours.median_seconds)}</dd>
          </dl>
        )}
        {run && (
          <Link
            to={`/benchmark/${encodeURIComponent(run.run_id)}`}
            className="text-primary mt-4 inline-block underline-offset-4 hover:underline"
          >
            Full results
          </Link>
        )}
      </CardContent>
    </Card>
  );
}
