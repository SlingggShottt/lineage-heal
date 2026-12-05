import type { components } from "@/api/schema";

import { formatSeconds } from "./format";
import { HELDOUT_PATCH_LABELS, systemLabel } from "./labels";
import { NumberCell, ScoreTable } from "./ScoreTable";

type SystemReport = components["schemas"]["SystemReport"];

// The report keeps a result's status as a plain string; these are the two ways it can fall short.
const NOT_COMPLETED: Record<string, string> = {
  errored: "The system crashed, which counts as a miss",
  scenario_failed: "The scenario could not be built, so the case was not scored",
};

function yesNo(value: boolean | null): string {
  return value === null ? "—" : value ? "Yes" : "No";
}

/**
 * The replay of NSE's July 2024 format change, case by case. Two cases are too few for a rate,
 * so each is shown as it went (D-89).
 */
export function HeldoutTable({ systems }: { systems: SystemReport[] }) {
  const rows = systems.flatMap((system) => system.heldout.map((row) => ({ system, row })));
  if (rows.length === 0) {
    return (
      <p className="text-muted-foreground text-sm">This run did not include the held-out replay.</p>
    );
  }
  return (
    <ScoreTable
      caption="Held-out replay of NSE's July 2024 format change, per case and system"
      headings={["Case", "System", "Top 1", "Top 3", "Fix location", "Patch", "Time"]}
    >
      {rows.map(({ system, row }) => (
        <tr key={`${row.case_id}-${system.name}`}>
          <th scope="row" className="px-4 py-3 font-mono text-xs font-medium whitespace-nowrap">
            {row.case_id}
          </th>
          <td className="px-4 py-3 whitespace-nowrap">{systemLabel(system.name)}</td>
          {row.status === "completed" ? (
            <>
              <td className="px-4 py-3">{yesNo(row.top1)}</td>
              <td className="px-4 py-3">{yesNo(row.top3)}</td>
              <td className="px-4 py-3">{yesNo(row.fix_location_ok)}</td>
              <td className="px-4 py-3">{HELDOUT_PATCH_LABELS[row.patch]}</td>
            </>
          ) : (
            <td colSpan={4} className="text-muted-foreground px-4 py-3">
              {NOT_COMPLETED[row.status] ?? row.status}
            </td>
          )}
          <NumberCell>{formatSeconds(row.seconds)}</NumberCell>
        </tr>
      ))}
    </ScoreTable>
  );
}
