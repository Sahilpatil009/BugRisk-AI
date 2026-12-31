import "@testing-library/jest-dom/vitest";
import { act, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { api } from "@/lib/api";
import type { GitHubRepository } from "@/lib/types";

import { DashboardClient } from "./dashboard-client";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/api")>(),
  api: vi.fn(),
}));

it("renders the workspace while the GitHub picker is still loading", async () => {
  const connected = {
    id: "repo", github_repo_id: "1", owner: "demo", name: "demo-shop",
    default_branch: "main", url: "https://github.com/demo/demo-shop", is_private: false,
  };
  let resolvePicker!: (repositories: GitHubRepository[]) => void;
  const picker = new Promise<GitHubRepository[]>((resolve) => { resolvePicker = resolve; });
  vi.mocked(api).mockImplementation(async (path) => {
    if (path === "/repositories") return [connected];
    if (path === "/analyses") return [];
    if (path === "/repositories/github") return picker;
    throw new Error(`Unexpected request: ${path}`);
  });

  render(<DashboardClient />);
  expect(await screen.findByRole("heading", { name: "demo-shop" })).toBeVisible();
  expect(screen.queryByRole("combobox")).toBeNull();
  await act(async () => resolvePicker([connected]));
  expect(screen.getByRole("option", { name: "demo/demo-shop · connected" })).toBeVisible();
});
