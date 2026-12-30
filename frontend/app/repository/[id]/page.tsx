import { AppShell } from "@/components/app-shell";
import { RepositoryClient } from "@/components/repository-client";

export default async function RepositoryPage({ params, searchParams }: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ analysis?: string }>;
}) {
  const [{ id }, { analysis }] = await Promise.all([params, searchParams]);
  return (
    <AppShell>
      <RepositoryClient key={analysis ?? id} repositoryId={id} analysisId={analysis} />
    </AppShell>
  );
}

