"use client";

import { RefreshCw } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { Button, Card } from "@/components/ui";
import { api, ApiError } from "@/lib/api";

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

type AdoptionMetrics = {
  window_days: number;
  active_repositories: number;
  repositories_with_completed_pr_analysis: number;
  pr_analysis_adoption_rate: number | null;
  users_with_completed_manual_analysis: number;
  returning_users: number;
  reporting?: {
    repositories_analyzed: number;
    pull_requests_analyzed: number;
    high_priority_files_flagged: number;
  };
};

function formatRate(rate: number | null | undefined) {
  return rate == null ? "—" : new Intl.NumberFormat(undefined, {
    style: "percent",
    maximumFractionDigits: 1,
  }).format(rate);
}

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
  const [adoption, setAdoption] = useState<AdoptionMetrics | null>(null);
  const [adoptionFailed, setAdoptionFailed] = useState(false);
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
    void api<AdoptionMetrics>("/metrics/adoption", {
      signal: request.signal,
      cache: "no-store",
    }).then((data) => {
      if (request.signal.aborted) return;
      setAdoption(data);
      setAdoptionFailed(false);
    }).catch((error: unknown) => {
      if (request.signal.aborted) return;
      setAdoption(null);
      setAdoptionFailed(!(error instanceof ApiError && [401, 403, 404].includes(error.status)));
    });
    return () => request.abort();
  }, [repositoryId, revision, refresh]);

  const stats = metrics?.[scope];
  const reporting = adoption?.reporting;
  const reportTiles = reporting ? [
    { label: "Distinct repositories analyzed", value: reporting.repositories_analyzed },
    { label: "Distinct PRs analyzed", value: reporting.pull_requests_analyzed },
    { label: "High-priority files flagged", value: reporting.high_priority_files_flagged },
  ] : [];
  const prOnly = scope === "pull_request_runs";
  const tiles = stats && metrics ? [
    {
      label: "Completion rate",
      value: formatRate(stats.completion_rate),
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
        {adoptionFailed && <p role="status" className="mt-4 text-sm">Unable to load adoption metrics.</p>}
        {adoption && (
          <div className="mt-5 border-t-2 border-ink pt-4">
            <h3 className="font-black">Product adoption</h3>
            <p className="mt-1 text-sm text-muted-ink">Last {adoption.window_days} days · Across all repositories</p>
            <dl className="mt-3 grid gap-3 sm:grid-cols-2">
              <div className="min-w-0 rounded-lg border-2 border-ink bg-paper p-3">
                <dt className="text-sm font-bold">PR analysis adoption</dt>
                <dd className="mt-1 font-mono text-2xl font-black">{formatRate(adoption.pr_analysis_adoption_rate)}</dd>
                <dd className="mt-1 text-xs text-muted-ink">
                  {adoption.active_repositories
                    ? `${adoption.repositories_with_completed_pr_analysis.toLocaleString()} of ${adoption.active_repositories.toLocaleString()} active repositories completed a PR analysis`
                    : "No repositories started an analysis"}
                </dd>
              </div>
              <div className="min-w-0 rounded-lg border-2 border-ink bg-paper p-3">
                <dt className="text-sm font-bold">Returning users</dt>
                <dd className="mt-1 font-mono text-2xl font-black">{adoption.returning_users.toLocaleString()}</dd>
                <dd className="mt-1 text-xs text-muted-ink">
                  {adoption.users_with_completed_manual_analysis.toLocaleString()} users completed a manual analysis.
                  Returning users analyzed different repositories on different UTC dates.
                </dd>
              </div>
            </dl>
            {reporting && (
              <>
                <h4 className="mt-5 text-sm font-black">Product-wide totals</h4>
                <dl className="mt-3 grid gap-3 sm:grid-cols-3">
                  {reportTiles.map(({ label, value }) => (
                    <div key={label} className="min-w-0 rounded-lg border-2 border-ink bg-paper p-3">
                      <dt className="text-sm font-bold">{label}</dt>
                      <dd className="mt-1 break-words font-mono text-2xl font-black">{value.toLocaleString()}</dd>
                    </div>
                  ))}
                </dl>
                <p className="mt-3 text-xs text-muted-ink">
                  Counts use completed analyses. A file counts once per repository if any run flagged it as High or Critical.
                </p>
              </>
            )}
          </div>
        )}
      </Card>
    </section>
  );
}
