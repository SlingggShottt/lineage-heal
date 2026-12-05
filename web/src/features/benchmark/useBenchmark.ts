import { useQuery } from "@tanstack/react-query";

import { unwrap } from "@/api/client";
import { useApiClient } from "@/api/context";

// A run is published by hand after a full benchmark, so a handful exist at most; the API's page
// size cap holds them all and the picker needs no pager.
const ALL = 100;

/** Every published run, newest scored first, with its headline numbers. */
export function useBenchmarkRuns() {
  const client = useApiClient();
  return useQuery({
    queryKey: ["benchmark-runs"],
    queryFn: async () =>
      unwrap(await client.GET("/benchmark/runs", { params: { query: { limit: ALL } } })),
  });
}

/**
 * One run's full scored report. Nothing is asked until a run id is known, so the page can wait
 * for the list to name the newest run.
 */
export function useBenchmarkRun(runId: string | undefined) {
  const client = useApiClient();
  return useQuery({
    queryKey: ["benchmark-run", runId],
    queryFn: async () =>
      unwrap(
        await client.GET("/benchmark/runs/{run_id}", {
          params: { path: { run_id: runId ?? "" } },
        }),
      ),
    enabled: runId !== undefined,
  });
}
