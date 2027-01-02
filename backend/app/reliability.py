from datetime import UTC, date, datetime, timedelta
from statistics import median, quantiles

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from .models import Analysis, AnalysisStatus, PullRequest, PullRequestRun, Repository, User, utcnow
from .schemas import AdoptionMetrics, RepositoryReliability, RunReliability

WINDOW_DAYS = 30


def _is_pr_analysis() -> ColumnElement[bool]:
    # Include historical runs as well as any legacy PR's current analysis.
    historical_pr = (
        select(PullRequestRun.analysis_id)
        .join(PullRequest, PullRequest.id == PullRequestRun.pull_request_id)
        .where(
            PullRequestRun.analysis_id == Analysis.id,
            PullRequest.repository_id == Analysis.repository_id,
        )
        .exists()
    )
    current_pr = (
        select(PullRequest.id)
        .where(
            PullRequest.analysis_id == Analysis.id,
            PullRequest.repository_id == Analysis.repository_id,
        )
        .exists()
    )
    return or_(historical_pr, current_pr)


def _analysis_window(now: datetime) -> ColumnElement[bool]:
    return Analysis.created_at.between(now - timedelta(days=WINDOW_DAYS), now)


def repository_reliability(db: Session, repository_id: str) -> RepositoryReliability:
    rows = db.execute(
        select(
            Analysis.status,
            Analysis.created_at,
            Analysis.completed_at,
            _is_pr_analysis(),
        ).where(
            Analysis.repository_id == repository_id,
            _analysis_window(utcnow()),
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


def _utc_date(value: datetime) -> date:
    # SQLite returns stored UTC timestamps without a timezone.
    return (value.astimezone(UTC) if value.tzinfo else value).date()


def adoption_metrics(db: Session) -> AdoptionMetrics:
    is_pr = _is_pr_analysis()
    completed = Analysis.status == AnalysisStatus.COMPLETED
    runs = (
        select(Repository.user_id, Repository.github_repo_id, Analysis.created_at)
        .select_from(Analysis)
        .join(Repository)
        .join(User)
        .where(_analysis_window(utcnow()), User.github_id != "demo-user")
    )
    repo_key = Repository.github_repo_id.distinct()
    active, adopted = db.execute(
        runs.with_only_columns(
            func.count(repo_key),
            func.count(repo_key).filter(completed, is_pr),
        )
    ).one()
    manual = db.execute(
        runs.with_only_columns(
            Repository.user_id,
            func.count(repo_key),
            func.min(Analysis.created_at),
            func.max(Analysis.created_at),
        )
        .where(completed, ~is_pr)
        .group_by(Repository.user_id)
    ).all()
    # Having at least two distinct repos and dates guarantees a pair of runs
    # that differ in both, even when the earliest and latest runs share a repo.
    returning = sum(
        repos > 1 and _utc_date(first) != _utc_date(last) for _, repos, first, last in manual
    )
    return AdoptionMetrics(
        window_days=WINDOW_DAYS,
        active_repositories=active,
        repositories_with_completed_pr_analysis=adopted,
        pr_analysis_adoption_rate=adopted / active if active else None,
        users_with_completed_manual_analysis=len(manual),
        returning_users=returning,
    )
