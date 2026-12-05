import type { components } from "@/api/schema";
import { faultClassLabel } from "@/features/runbooks/faultClass";

import { systemLabel } from "./labels";
import { RateCell, ScoreTable } from "./ScoreTable";

type SystemReport = components["schemas"]["SystemReport"];

// The benchmark's five classes in the order the project lists them; a class the report adds
// later still appears, after these.
const ORDER = ["schema_drift", "nulls", "duplicates", "unit_change", "late_data"];

/** Top-1 root-cause accuracy per fault class, one column per system. */
export function ByClassTable({ systems }: { systems: SystemReport[] }) {
  const present = new Set(systems.flatMap((system) => Object.keys(system.by_class)));
  const classes = [
    ...ORDER.filter((name) => present.has(name)),
    ...[...present].filter((name) => !ORDER.includes(name)).sort(),
  ];
  return (
    <ScoreTable
      caption="Top-1 root-cause accuracy per fault class, per system"
      headings={["Fault class", ...systems.map((system) => systemLabel(system.name))]}
    >
      {classes.map((name) => (
        <tr key={name}>
          <th scope="row" className="px-4 py-3 font-medium whitespace-nowrap">
            {faultClassLabel(name)}
          </th>
          {systems.map((system) => {
            const scope = system.by_class[name];
            return scope ? (
              <RateCell key={system.name} rate={scope.top1} />
            ) : (
              <td key={system.name} className="text-muted-foreground px-4 py-3">
                —
              </td>
            );
          })}
        </tr>
      ))}
    </ScoreTable>
  );
}
