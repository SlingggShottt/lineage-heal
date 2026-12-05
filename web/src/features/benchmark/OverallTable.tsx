import type { components } from "@/api/schema";

import { formatCount, formatMean, formatSeconds } from "./format";
import { systemLabel } from "./labels";
import { NumberCell, RateCell, ScoreTable } from "./ScoreTable";

type SystemReport = components["schemas"]["SystemReport"];

const HEADINGS = [
  "System",
  "Root cause, top 1",
  "Root cause, top 3",
  "Fix location",
  "Patches passing",
  "Patch coverage",
  "Median / p90 time",
  "Model calls",
  "Tokens",
  "Faults",
];

/**
 * Every system over all test faults. Patches passing is over the patches a system produced;
 * coverage is over the faults a dbt change can fix, so proposing few patches is not rewarded.
 */
export function OverallTable({ systems }: { systems: SystemReport[] }) {
  return (
    <ScoreTable caption="Results over all test faults, per system" headings={HEADINGS}>
      {systems.map(({ name, overall }) => (
        <tr key={name}>
          <th scope="row" className="px-4 py-3 font-medium whitespace-nowrap">
            {systemLabel(name)}
          </th>
          <RateCell rate={overall.top1} />
          <RateCell rate={overall.top3} />
          <RateCell rate={overall.fix_location} />
          <RateCell rate={overall.patch_pass} />
          <RateCell rate={overall.patch_coverage} />
          <NumberCell>
            {formatSeconds(overall.time_median)} / {formatSeconds(overall.time_p90)}
          </NumberCell>
          <NumberCell>{formatMean(overall.calls_mean)}</NumberCell>
          <NumberCell>{formatCount(overall.tokens_mean)}</NumberCell>
          <NumberCell>
            {overall.attempted}
            {overall.errored > 0 && ` (${String(overall.errored)} crashed)`}
          </NumberCell>
        </tr>
      ))}
    </ScoreTable>
  );
}
