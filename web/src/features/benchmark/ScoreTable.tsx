import type { ReactNode } from "react";

import type { components } from "@/api/schema";

import { formatRate, rateCounts } from "./format";

type Rate = components["schemas"]["Rate"];

/** A bordered, scrollable table with a hidden caption and the dashboard's header styling. */
export function ScoreTable({
  caption,
  headings,
  children,
}: {
  caption: string;
  headings: string[];
  children: ReactNode;
}) {
  return (
    <div className="overflow-x-auto rounded-lg border">
      <table className="w-full text-left text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead className="bg-muted text-muted-foreground text-xs">
          <tr>
            {headings.map((heading) => (
              <th key={heading} scope="col" className="px-4 py-2 font-medium">
                {heading}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y">{children}</tbody>
      </table>
    </div>
  );
}

/** A cell holding a rate and its interval; hovering shows the counts behind it. */
export function RateCell({ rate }: { rate: Rate }) {
  return (
    <td className="px-4 py-3 whitespace-nowrap tabular-nums" title={rateCounts(rate)}>
      {formatRate(rate)}
    </td>
  );
}

/** A plain numeric cell. */
export function NumberCell({ children }: { children: ReactNode }) {
  return <td className="px-4 py-3 whitespace-nowrap tabular-nums">{children}</td>;
}
