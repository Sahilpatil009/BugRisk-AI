from datetime import timedelta
from statistics import median, quantiles

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models import Analysis, AnalysisStatus, PullRequest, PullRequestRun, utcnow
from .schemas import RepositoryReliability, RunReliability

WINDOW_DAYS = 30


def repository_reliability(db: Session, repository_id: str) -> RepositoryReliability:
    now = utcnow()
    # Include historical runs as well as any legacy PR's current analysis.
    historical_pr = (
        select(PullRequestRun.analysis_id)
        .join(PullRequest, PullRequest.id == PullRequestRun.pull_request_id)
        .where(
            PullRequestRun.analysis_id == Analysis.id, PullRequest.repository_id == repository_id
        )
        .exists()
    )
    current_pr = (
        select(PullRequest.id)
        .where(PullRequest.analysis_id == Analysis.id, PullRequest.repository_id == repository_id)
        .exists()
    )
    rows = db.execute(
        select(
            Analysis.status,
            Analysis.created_at,
            Analysis.completed_at,
            or_(historical_pr, current_pr),
        ).where(
            Analysis.repository_id == repository_id,
            Analysis.created_at >= now - timedelta(days=WINDOW_DAYS),
            Analysis.created_at <= now,
        )
    ).all()

    def summarize(pr_only: bool) -> RunReliability:
        total = completed = finished = 0
        durations: list[float] = []
        for status, created_at, completed_at, is_pr in rows:
            if pr_only and not is_pr:
                continue
            total += 1
            finished += status in (AnalysisStatus.COMPLETED, AnalysisStatus.FAILED)
            if status == AnalysisStatus.COMPLETED:
                completed += 1
                if completed_at is not None and completed_at >= created_at:
                    durations.append((completed_at - created_at).total_seconds())
        p95 = None
        if durations:
            p95 = (
                durations[0]
                if len(durations) == 1
                else quantiles(durations, n=20, method="inclusive")[-1]
            )
        return RunReliability(
            total_runs=total,
            finished_runs=finished,
            completed_runs=completed,
            completion_rate=completed / finished if finished else None,
            timed_runs=len(durations),
            median_duration_seconds=median(durations) if durations else None,
            p95_duration_seconds=p95,
        )

    return RepositoryReliability(
        window_days=WINDOW_DAYS, all_runs=summarize(False), pull_request_runs=summarize(True)
    )
