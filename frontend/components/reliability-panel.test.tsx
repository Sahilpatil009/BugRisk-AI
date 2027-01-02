import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { api, ApiError } from "@/lib/api";

import { ReliabilityPanel } from "./reliability-panel";

vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  api: vi.fn(),
}));

const reliability = {
    window_days: 30,
    all_runs: {
      total_runs: 5, finished_runs: 4, completed_runs: 3, completion_rate: 0.75,
      timed_runs: 3, median_duration_seconds: 20, p95_duration_seconds: 29,
    },
    pull_request_runs: {
      total_runs: 0, finished_runs: 0, completed_runs: 0, completion_rate: null,
      timed_runs: 0, median_duration_seconds: null, p95_duration_seconds: null,
    },
};

it("shows repository-wide metrics and the empty PR timing state for a regular user", async () => {
  vi.mocked(api).mockImplementation(async (path) => {
    if (path === "/metrics/adoption") throw new ApiError("Restricted", 403);
    return reliability;
  });

  const view = render(<ReliabilityPanel repositoryId="repo" scope="all_runs" revision="" />);
  expect(await screen.findByText("75%")).toBeVisible();
  expect(screen.getByText("20 s")).toBeVisible();
  expect(screen.getByText("29 s")).toBeVisible();

  view.rerender(<ReliabilityPanel repositoryId="repo" scope="pull_request_runs" revision="" />);
  expect(screen.getByRole("heading", { name: "PR analysis reliability" })).toBeVisible();
  expect(screen.getByText("0")).toBeVisible();
  expect(screen.getByText("No finished runs")).toBeVisible();
  expect(screen.getAllByText("—")).toHaveLength(3);
  expect(screen.queryByRole("heading", { name: "Product adoption" })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Product-wide totals" })).not.toBeInTheDocument();
  expect(screen.queryByText("Unable to load adoption metrics.")).not.toBeInTheDocument();
});

it("shows product-wide adoption and returning-user totals for an authorized user", async () => {
  vi.mocked(api).mockImplementation(async (path) => path === "/metrics/adoption" ? {
    window_days: 30,
    active_repositories: 4,
    repositories_with_completed_pr_analysis: 2,
    pr_analysis_adoption_rate: 0.5,
    users_with_completed_manual_analysis: 3,
    returning_users: 1,
    reporting: {
      repositories_analyzed: 4,
      pull_requests_analyzed: 3,
      high_priority_files_flagged: 0,
    },
  } : reliability);

  render(<ReliabilityPanel repositoryId="repo" scope="pull_request_runs" revision="" />);
  expect(await screen.findByRole("heading", { name: "Product adoption" })).toBeVisible();
  expect(screen.getByText("50%")).toBeVisible();
  expect(screen.getByText("2 of 4 active repositories completed a PR analysis")).toBeVisible();
  expect(screen.getByText("Returning users")).toBeVisible();
  expect(screen.getByText("1")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Product-wide totals" })).toBeVisible();
  for (const [label, value] of [
    ["Distinct repositories analyzed", "4"],
    ["Distinct PRs analyzed", "3"],
    ["High-priority files flagged", "0"],
  ]) {
    expect(screen.getByText(label).nextElementSibling).toHaveTextContent(value);
  }
});
