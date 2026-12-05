import type { ReactNode } from "react";
import { useNavigate, useParams } from "react-router";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { ByClassTable } from "@/features/benchmark/ByClassTable";
import { ClassChart } from "@/features/benchmark/ClassChart";
import { GoalsCard } from "@/features/benchmark/GoalsCard";
import { HeldoutTable } from "@/features/benchmark/HeldoutTable";
import { OverallTable } from "@/features/benchmark/OverallTable";
import { RunDetails } from "@/features/benchmark/RunDetails";
import { useBenchmarkRun, useBenchmarkRuns } from "@/features/benchmark/useBenchmark";
import { LoadError } from "@/features/overview/LoadError";
import { exactTime } from "@/lib/format";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-8">
      <h2 className="mb-3 text-lg font-semibold">{title}</h2>
      {children}
    </section>
  );
}

/**
 * The benchmark results (FR-UI-07): LineageHeal against the baselines, overall, per fault class,
 * on the PRD goals and on the held-out replay. The newest run is shown unless the address names
 * one, so a link to a run stays a link to that run.
 */
export function BenchmarkPage() {
  const { runId } = useParams();
  const navigate = useNavigate();
  const runs = useBenchmarkRuns();
  const chosen = runId ?? runs.data?.items[0]?.run_id;
  const report = useBenchmarkRun(chosen);
  const items = runs.data?.items ?? [];

  return (
    <>
      <h1 className="mb-2 text-2xl font-semibold">Benchmark</h1>
      <p className="text-muted-foreground mb-6 text-sm">
        LineageHeal and two baselines on the same injected faults. Every rate shows its 95%
        interval; hover over one for the counts behind it.
      </p>

      {runs.isPending && <Skeleton role="status" aria-label="Loading runs" className="h-24" />}
      {runs.isError && (
        <LoadError
          what="The benchmark runs"
          error={runs.error}
          onRetry={() => {
            void runs.refetch();
          }}
        />
      )}
      {runs.data && items.length === 0 && runId === undefined && (
        <Card>
          <CardHeader>
            <CardTitle>No benchmark run published yet</CardTitle>
          </CardHeader>
          <CardContent className="text-muted-foreground text-sm">
            A run appears here once it has been scored and published with{" "}
            <code>lineageheal bench publish --run-id &lt;id&gt;</code>.
          </CardContent>
        </Card>
      )}

      {items.length > 1 && chosen !== undefined && (
        <label className="mb-6 flex flex-wrap items-center gap-2 text-sm">
          <span className="font-medium">Run</span>
          <select
            className="bg-background rounded-md border px-2 py-1"
            value={chosen}
            onChange={(event) => {
              void navigate(`/benchmark/${encodeURIComponent(event.target.value)}`);
            }}
          >
            {items.map((run) => (
              <option key={run.run_id} value={run.run_id}>
                {run.run_id}, scored {exactTime(run.generated_at)}
              </option>
            ))}
          </select>
        </label>
      )}

      {chosen !== undefined && report.isPending && (
        <Skeleton role="status" aria-label="Loading the report" className="h-64" />
      )}
      {report.isError && (
        <LoadError
          what={`The run ${chosen ?? ""}`}
          error={report.error}
          onRetry={() => {
            void report.refetch();
          }}
        />
      )}
      {report.data && (
        <>
          <Section title="Overall">
            <OverallTable systems={report.data.systems} />
          </Section>
          <Section title="By fault class">
            <ClassChart systems={report.data.systems} />
            <div className="mt-4">
              <ByClassTable systems={report.data.systems} />
            </div>
          </Section>
          <Section title="Goals">
            <GoalsCard goals={report.data.goals} />
          </Section>
          <Section title="Held-out replay: NSE's July 2024 format change">
            <HeldoutTable systems={report.data.systems} />
          </Section>
          <Section title="About this run">
            <RunDetails report={report.data} />
          </Section>
        </>
      )}
    </>
  );
}
