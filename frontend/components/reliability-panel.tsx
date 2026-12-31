"use client";

import { RefreshCw } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { Button, Card } from "@/components/ui";
import { api } from "@/lib/api";

type RunReliability = {
  total_runs: number;
  finished_runs: number;
  completed_runs: number;
  completion_rate: number | null;
  timed_runs: number;
  median_duration_seconds: number | null;
  p95_duration_seconds: number | null;
};

type RepositoryReliability = {
  window_days: number;
  all_runs: RunReliability;
  pull_request_runs: RunReliability;
};

function formatDuration(seconds: number | null) {
  if (seconds === null) return "—";
  if (seconds < 60) return `${Number(seconds.toFixed(1))} s`;
  const rounded = Math.round(seconds);
  const minutes = Math.floor(rounded / 60);
  if (minutes < 60) return `${minutes}m ${rounded % 60}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

export function ReliabilityPanel({ repositoryId, scope, revision }: {
  repositoryId: string;
  scope: "all_runs" | "pull_request_runs";
  revision: string;
}) {
  const headingId = useId();
  const [metrics, setMetrics] = useState<RepositoryReliability | null>(null);
  const [failed, setFailed] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    const request = new AbortController();
    void api<RepositoryReliability>(`/repositories/${repositoryId}/reliability`, {
      signal: request.signal,
      cache: "no-store",
    }).then((data) => {
      if (request.signal.aborted) return;
      setMetrics(data);
      setFailed(false);
    }).catch(() => {
      if (!request.signal.aborted) setFailed(true);
    });
    return () => request.abort();
  }, [repositoryId, revision, refresh]);

  const stats = metrics?.[scope];
  const prOnly = scope === "pull_request_runs";
  const rate = stats?.completion_rate;
  const tiles = stats && metrics ? [
    {
      label: "Completion rate",
      value: rate == null ? "—" : new Intl.NumberFormat(undefined, { style: "percent", maximumFractionDigits: 1 }).format(rate),
      detail: stats.finished_runs ? `${stats.completed_runs} of ${stats.finished_runs} finished runs` : "No finished runs",
    },
    { label: "Median duration", value: formatDuration(stats.median_duration_seconds) },
    { label: "P95 duration", value: formatDuration(stats.p95_duration_seconds) },
    { label: "PR analyses", value: metrics.pull_request_runs.total_runs.toLocaleString(), detail: "Includes analyses of new PR revisions" },
  ] : [];

  return (
    <section aria-labelledby={headingId}>
      <Card className="p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 id={headingId} className="text-xl font-black">{prOnly ? "PR analysis reliability" : "Analysis reliability"}</h2>
            <p className="mt-1 text-sm text-muted-ink">Last {metrics?.window_days ?? 30} days · {prOnly ? "Pull request runs" : "Repository and pull request runs"}</p>
          </div>
          <Button type="button" variant="secondary" onClick={() => setRefresh((value) => value + 1)}>
            <RefreshCw className="mr-2" size={15} aria-hidden="true" />Refresh metrics
          </Button>
        </div>
        {failed && <p role="status" className="mt-4 text-sm">Unable to load the latest reliability metrics.</p>}
        {!stats && !failed && <p role="status" className="mt-4 text-sm text-muted-ink">Loading reliability metrics…</p>}
        {stats && (
          <>
            <dl className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {tiles.map(({ label, value, detail }) => (
                <div key={label} className="min-w-0 rounded-lg border-2 border-ink bg-paper p-3">
                  <dt className="text-sm font-bold">{label}</dt>
                  <dd className="mt-1 break-words font-mono text-2xl font-black">{value}</dd>
                  {detail && <dd className="mt-1 text-xs text-muted-ink">{detail}</dd>}
                </div>
              ))}
            </dl>
            <p className="mt-4 text-xs leading-5 text-muted-ink">
              Durations include queue time for successful runs. {stats.timed_runs
                ? `Based on ${stats.timed_runs} timed ${stats.timed_runs === 1 ? "run" : "runs"}.`
                : "No completed runs with timing data."}
            </p>
          </>
        )}
      </Card>
    </section>
  );
}
