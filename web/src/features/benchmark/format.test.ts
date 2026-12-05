import { describe, expect, it } from "vitest";

import { formatCount, formatMean, formatRate, formatSeconds, rateCounts } from "./format";

describe("benchmark number formats", () => {
  it("shows a rate with its interval, and a dash when nothing was measured", () => {
    expect(formatRate({ hits: 18, total: 25, value: 0.72, low: 0.524, high: 0.857 })).toBe(
      "72% (52–86%)",
    );
    expect(formatRate({ hits: 0, total: 0, value: null, low: null, high: null })).toBe("—");
    expect(rateCounts({ hits: 18, total: 25, value: 0.72, low: 0.5, high: 0.9 })).toBe("18 of 25");
  });

  it("shows a rate without an interval as a bare percentage", () => {
    expect(formatRate({ hits: 1, total: 1, value: 1, low: null, high: null })).toBe("100%");
  });

  it("switches from seconds to minutes at two minutes", () => {
    expect(formatSeconds(null)).toBe("—");
    expect(formatSeconds(119.4)).toBe("119 s");
    expect(formatSeconds(120)).toBe("2.0 min");
    expect(formatSeconds(600)).toBe("10.0 min");
  });

  it("rounds means and counts for reading", () => {
    expect(formatMean(7.25)).toBe("7.3");
    expect(formatMean(null)).toBe("—");
    expect(formatCount(12345.6)).toBe("12,346");
  });
});
