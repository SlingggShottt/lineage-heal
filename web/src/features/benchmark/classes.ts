import type { components } from "@/api/schema";

type SystemReport = components["schemas"]["SystemReport"];

// The benchmark's five classes in the order the project lists them.
const ORDER = ["schema_drift", "nulls", "duplicates", "unit_change", "late_data"];

/**
 * The fault classes any system was scored on, in the project's order. A class the report adds
 * later still appears, after these, so the chart and the table never drop a row.
 */
export function classesIn(systems: SystemReport[]): string[] {
  const present = new Set(systems.flatMap((system) => Object.keys(system.by_class)));
  return [
    ...ORDER.filter((name) => present.has(name)),
    ...[...present].filter((name) => !ORDER.includes(name)).sort(),
  ];
}
