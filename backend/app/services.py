import asyncio
import logging
from typing import Any

import httpx
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from .analyzer import RepositorySnapshot, analyze_repository
from .auth import decrypt_token
from .config import Settings, get_settings
from .database import SessionLocal
from .github_app import (
    Superseded,
    installation_token,
    publish_pull_request_report,
    pull_request_files,
)
from .models import (
    Analysis,
    AnalysisStatus,
    FileResult,
    ModelExplanation,
    Prediction,
    PullRequest,
    PullRequestRun,
    Recommendation,
    utcnow,
)
from .recommendation_rewriter import rewrite_recommendations
from .risk import ModelService, file_priority, recommendations, risk_level

logger = logging.getLogger(__name__)


def _sync_pr(db: Session, analysis: Analysis, **values: Any) -> None:
    # Only the latest run can advance the PR or write its scores.
    current = db.scalar(
        update(PullRequest)
        .where(PullRequest.analysis_id == analysis.id)
        .values(status=analysis.status, updated_at=utcnow(), **values)
        .returning(PullRequest.id)
    )
    if not current:
        raise Superseded


def _pull_snapshot(
    db: Session, analysis: Analysis, pr: PullRequest, settings: Settings
) -> RepositorySnapshot:
    repo = analysis.repository
    db.commit()
    token = asyncio.run(installation_token(settings, pr.installation_id))
    changes = asyncio.run(pull_request_files(pr, token))
    _sync_pr(db, analysis, changed_files=changes.paths)
    db.commit()
    if not changes.stats:
        return RepositorySnapshot(pr.head_sha, {}, [])
    return analyze_repository(
        f"https://github.com/{repo.owner}/{repo.name}.git",
        repo.default_branch,
        token,
        pr.head_sha,
        changed_paths=list(changes.stats),
        base_sha=pr.base_sha,
        pull_request_number=pr.github_pr_number,
        pull_stats=changes.stats,
    )


def process_analysis(analysis_id: str) -> None:
    settings = get_settings()
    is_pull = False
    with SessionLocal() as db:
        try:
            claimed = db.scalar(
                update(Analysis)
                .where(Analysis.id == analysis_id, Analysis.status == AnalysisStatus.QUEUED)
                .values(status=AnalysisStatus.ANALYZING, error_message=None)
                .returning(Analysis)
            )
            if claimed is None:
                return
            analysis = claimed
            run = db.get(PullRequestRun, analysis.id)
            pr = db.scalar(select(PullRequest).where(PullRequest.analysis_id == analysis.id))
            is_pull = run is not None or pr is not None
            if run and not pr:
                raise Superseded
            if pr:
                if not run:
                    db.add(
                        PullRequestRun(
                            analysis_id=analysis.id,
                            pull_request_id=pr.id,
                            delivery_id=pr.last_delivery_id or f"legacy-{pr.id}",
                        )
                    )
                _sync_pr(db, analysis)
                snapshot = _pull_snapshot(db, analysis, pr, settings)
            else:
                db.commit()
                repo = analysis.repository
                token = decrypt_token(repository_user_token(repo), settings)
                snapshot = analyze_repository(
                    repo.url, repo.default_branch, token, analysis.commit_sha
                )

            analysis.commit_sha = snapshot.commit_sha
            if snapshot.files:
                analysis.status = AnalysisStatus.PREDICTING
                if pr:
                    _sync_pr(db, analysis)
                db.commit()
                _predict(db, analysis, snapshot, settings)
            analysis.status = AnalysisStatus.COMPLETED
            analysis.completed_at = utcnow()
            if pr:
                _sync_pr(
                    db,
                    analysis,
                    risk_score=analysis.change_risk_probability,
                    risk_level=analysis.risk_level,
                )
            db.commit()
        except Exception as exc:
            db.rollback()
            if isinstance(exc, Superseded):
                message = "Superseded by a newer pull request revision."
            elif is_pull:
                logger.warning("PR analysis %s failed (%s)", analysis_id, type(exc).__name__)
                message = "Could not analyze this revision. Check GitHub App access and PR limits."
            else:
                logger.exception("analysis_failed", extra={"analysis_id": analysis_id})
                message = str(exc)[:1000]
            failed = db.get(Analysis, analysis_id)
            if failed:
                failed.status = AnalysisStatus.FAILED
                failed.error_message = message
                failed.completed_at = utcnow()
                db.execute(
                    update(PullRequest)
                    .where(PullRequest.analysis_id == analysis_id)
                    .values(status=AnalysisStatus.FAILED, updated_at=utcnow())
                )
                db.execute(
                    update(PullRequestRun)
                    .where(PullRequestRun.analysis_id == analysis_id)
                    .values(comment_status="SKIPPED")
                )
                db.commit()
            return
    if is_pull:
        publish_report(analysis_id)


def _predict(
    db: Session, analysis: Analysis, snapshot: RepositorySnapshot, settings: Settings
) -> None:
    model = ModelService(settings.model_path)
    prediction = model.predict(snapshot.commit_features)
    priorities: list[float] = []
    for metrics in snapshot.files:
        score = file_priority(prediction.probability, metrics)  # type: ignore[arg-type]
        priorities.append(score)
        deterministic_actions = recommendations(
            prediction.explanations,
            metrics,  # type: ignore[arg-type]
        )
        actions = rewrite_recommendations(deterministic_actions, prediction.explanations, settings)
        recommendation_source = "llm" if actions != deterministic_actions else "deterministic"
        file_result = FileResult(
            analysis_id=analysis.id,
            file_path=str(metrics["file_path"]),
            file_priority_score=score,
            risk_level=risk_level(score),
            loc=int(metrics["loc"]),
            complexity=float(metrics["complexity"]),
            code_churn=int(metrics["code_churn"]),
            commit_count=int(metrics["commit_count"]),
            contributor_count=int(metrics["contributor_count"]),
            file_age_days=int(metrics["file_age_days"]),
            lines_added=int(metrics["lines_added"]),
            lines_deleted=int(metrics["lines_deleted"]),
            dependency_count=int(metrics["dependency_count"]),
            explanations=prediction.explanations,
            recommendations=actions,
        )
        db.add(file_result)
        db.flush()
        stored_prediction = Prediction(
            file_id=file_result.id,
            model_version=prediction.model_version,
            change_risk_probability=prediction.probability,
        )
        db.add(stored_prediction)
        db.flush()
        db.add_all(
            [
                ModelExplanation(prediction_id=stored_prediction.id, **factor)
                for factor in prediction.explanations
            ]
            + [
                Recommendation(
                    prediction_id=stored_prediction.id,
                    text=action,
                    source=recommendation_source,
                )
                for action in actions
            ]
        )
    analysis.change_risk_probability = prediction.probability
    analysis.overall_priority_score = max(priorities, default=prediction.probability)
    analysis.risk_level = risk_level(prediction.probability)
    analysis.model_version = prediction.model_version


def publish_report(analysis_id: str) -> None:
    """Serialize comment creation per PR independently of webhook intake."""
    with SessionLocal() as db:
        if db.get_bind().dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        run = db.get(PullRequestRun, analysis_id)
        if not run:
            return
        if db.get_bind().dialect.name == "postgresql":
            db.execute(
                text("select pg_advisory_xact_lock(hashtext(:pr))"), {"pr": run.pull_request_id}
            )
            db.refresh(run)
        if run.comment_status != "PENDING":
            return
        pr = db.get(PullRequest, run.pull_request_id)
        if not pr or pr.analysis_id != analysis_id:
            run.comment_status = "SKIPPED"
            db.commit()
            return
        analysis = pr.analysis
        if not analysis or analysis.status != AnalysisStatus.COMPLETED:
            return
        for attempt in range(2):
            try:
                pr.github_comment_id = asyncio.run(
                    publish_pull_request_report(get_settings(), pr, analysis, list(analysis.files))
                )
                run.comment_status = "POSTED"
                break
            except Superseded:
                run.comment_status = "SKIPPED"
                break
            except Exception as exc:
                transient = isinstance(exc, httpx.TransportError) or (
                    isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500
                )
                if transient and attempt == 0:
                    continue
                logger.warning("PR comment %s failed (%s)", analysis_id, type(exc).__name__)
                run.comment_status = "FAILED"
                break
        db.commit()


def repository_user_token(repository) -> str | None:
    user = repository_user(repository)
    return user.encrypted_github_token if user else None


def repository_user(repository):
    from .models import User

    db = Session.object_session(repository)
    return db.get(User, repository.user_id) if db else None
