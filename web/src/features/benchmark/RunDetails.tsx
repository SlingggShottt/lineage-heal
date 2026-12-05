import type { components } from "@/api/schema";
import { exactTime } from "@/lib/format";

type BenchmarkReport = components["schemas"]["BenchmarkReport"];

/** What produced the run, so a reader can tell whether two runs are comparable (NFR-REPRO-01). */
export function RunDetails({ report }: { report: BenchmarkReport }) {
  const { manifest } = report;
  const models = Object.entries(manifest.models ?? {});
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
      <dt className="text-muted-foreground">Scored</dt>
      <dd>
        <time dateTime={report.generated_at}>{exactTime(report.generated_at)}</time>
      </dd>
      <dt className="text-muted-foreground">Test faults</dt>
      <dd>
        {report.test_cases}
        {report.ignored_seed_results > 0 &&
          ` (${String(report.ignored_seed_results)} seed results not scored)`}
      </dd>
      <dt className="text-muted-foreground">Models</dt>
      <dd>
        {models.length === 0
          ? "—"
          : models.map(([role, model]) => (
              <span key={role} className="mr-4 inline-block">
                {role}: <code className="text-xs">{model}</code>
              </span>
            ))}
        {manifest.temperature !== null && ` at temperature ${String(manifest.temperature)}`}
      </dd>
      <dt className="text-muted-foreground">Prompts</dt>
      <dd>
        {manifest.prompts && manifest.prompts.length > 0 ? (
          <code className="text-xs break-all">{manifest.prompts.join(", ")}</code>
        ) : (
          "—"
        )}
      </dd>
      <dt className="text-muted-foreground">Lockfile</dt>
      <dd>
        {manifest.lockfile_sha256 ? (
          <code className="text-xs" title={manifest.lockfile_sha256}>
            {manifest.lockfile_sha256.slice(0, 12)}
          </code>
        ) : (
          "—"
        )}
      </dd>
    </dl>
  );
}
