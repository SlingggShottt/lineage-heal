import type { components } from "@/api/schema";
import { faultClassLabel } from "@/features/runbooks/faultClass";

import { classesIn } from "./classes";
import { systemLabel } from "./labels";
import { RateCell, ScoreTable } from "./ScoreTable";

type SystemReport = components["schemas"]["SystemReport"];

/** Top-1 root-cause accuracy per fault class, one column per system. */
export function ByClassTable({ systems }: { systems: SystemReport[] }) {
  const classes = classesIn(systems);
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
