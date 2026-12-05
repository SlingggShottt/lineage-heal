import type { components } from "@/api/schema";
import { faultClassLabel } from "@/features/runbooks/faultClass";

import { classesIn } from "./classes";
import { formatRate, rateCounts } from "./format";
import { systemLabel } from "./labels";

type Rate = components["schemas"]["Rate"];
type SystemReport = components["schemas"]["SystemReport"];

// A fixed value column keeps every track in a panel the same width, whatever the figures say. A
// narrow panel puts the name above the track rather than squeeze the track to nothing.
const ROW = "grid grid-cols-[1fr_7.5rem] items-center gap-x-3 @md:grid-cols-[9rem_1fr_7.5rem]";

/** A 0 to 1 share as an SVG percentage coordinate, so the marks scale with the track's width. */
function at(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

/** One system's rate on a 0 to 100% track: a dot at the rate and a line across its interval. */
function Marks({ rate }: { rate: Rate }) {
  return (
    // Overflow stays visible so a dot at 0% or 100% is drawn whole rather than cut in half.
    <svg className="h-4 w-full overflow-visible" aria-hidden="true">
      {[0, 0.5, 1].map((tick) => (
        <line key={tick} x1={at(tick)} x2={at(tick)} y1="0" y2="100%" className="stroke-border" />
      ))}
      {rate.value !== null && (
        <>
          {rate.low !== null && rate.high !== null && (
            <line
              x1={at(rate.low)}
              x2={at(rate.high)}
              y1="50%"
              y2="50%"
              stroke="currentColor"
              strokeWidth={2}
              strokeLinecap="round"
            />
          )}
          {/* The card-coloured ring keeps the dot readable where it sits on the interval line. */}
          <circle
            cx={at(rate.value)}
            cy="50%"
            r={5}
            fill="currentColor"
            strokeWidth={2}
            className="stroke-card"
          />
        </>
      )}
    </svg>
  );
}

/**
 * Top-1 accuracy per fault class as dots with their 95% intervals, one panel per class. A class
 * has about fifteen faults, so the interval is drawn as plainly as the rate (D-89, D-101).
 * LineageHeal is in the chart's emphasis colour and the baselines in grey, and every row is named, so colour
 * never carries identity alone. The per-class table below holds the same figures and is the
 * accessible alternative, so the chart is one labelled image.
 */
export function ClassChart({ systems }: { systems: SystemReport[] }) {
  const classes = classesIn(systems);
  return (
    <div
      role="img"
      aria-label="Chart of top-1 root-cause accuracy per fault class and system, with 95% intervals. The same figures are in the table below."
      className="grid gap-4 md:grid-cols-2"
    >
      {classes.map((name) => (
        <div key={name} className="@container rounded-lg border p-4">
          <p className="mb-3 text-sm font-medium">{faultClassLabel(name)}</p>
          <div className="flex flex-col gap-2 text-sm">
            {systems.map((system) => {
              const rate = system.by_class[name]?.top1;
              const label = systemLabel(system.name);
              const text = rate ? formatRate(rate) : "—";
              const hover =
                rate && rate.value !== null
                  ? `${label}, ${faultClassLabel(name)}: ${text}, ${rateCounts(rate)}`
                  : `${label}, ${faultClassLabel(name)}: not scored`;
              return (
                // The whole row is the hover target, larger than the dot (dataviz interaction).
                <div
                  key={system.name}
                  title={hover}
                  data-system={system.name}
                  className={`${ROW} ${system.name === "lineageheal" ? "text-chart-emphasis" : "text-muted-foreground"}`}
                >
                  <span className="text-foreground col-span-2 truncate @md:col-span-1">
                    {label}
                  </span>
                  {rate ? <Marks rate={rate} /> : <span />}
                  <span className="text-foreground text-right tabular-nums">{text}</span>
                </div>
              );
            })}
            <div className={`${ROW} text-muted-foreground text-xs`} aria-hidden="true">
              <span className="hidden @md:block" />
              <span className="relative h-4">
                {[0, 50, 100].map((tick) => (
                  <span
                    key={tick}
                    className="absolute -translate-x-1/2"
                    style={{ left: `${String(tick)}%` }}
                  >
                    {tick}%
                  </span>
                ))}
              </span>
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}
