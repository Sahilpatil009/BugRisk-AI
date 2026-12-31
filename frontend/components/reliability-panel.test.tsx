import "@testing-library/jest-dom/vitest";
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { api } from "@/lib/api";

import { ReliabilityPanel } from "./reliability-panel";

vi.mock("@/lib/api", () => ({ api: vi.fn() }));

it("shows repository-wide metrics and the empty PR timing state", async () => {
  vi.mocked(api).mockResolvedValue({
    window_days: 30,
    all_runs: {
      total_runs: 5, finished_runs: 4, completed_runs: 3, completion_rate: 0.75,
      timed_runs: 3, median_duration_seconds: 20, p95_duration_seconds: 29,
    },
    pull_request_runs: {
      total_runs: 0, finished_runs: 0, completed_runs: 0, completion_rate: null,
      timed_runs: 0, median_duration_seconds: null, p95_duration_seconds: null,
    },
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
});
