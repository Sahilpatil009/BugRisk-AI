"""Accept signed deliveries without waiting for GitHub or running an analysis."""

from datetime import UTC
from typing import Annotated, Literal

from pydantic import AliasPath, AwareDatetime, BaseModel, Field, PositiveInt
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .models import (
    Analysis,
    AnalysisStatus,
    PullRequest,
    PullRequestRun,
    Repository,
    User,
    utcnow,
)

Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


class PullEvent(BaseModel):
    action: Literal["opened", "synchronize"]
    number: int = Field(gt=0, le=2147483647)
    installation: PositiveInt = Field(validation_alias=AliasPath("installation", "id"))
    repo_id: PositiveInt = Field(validation_alias=AliasPath("repository", "id"))
    owner_id: PositiveInt = Field(validation_alias=AliasPath("repository", "owner", "id"))
    owner: str = Field(
        validation_alias=AliasPath("repository", "owner", "login"), pattern=r"^[a-zA-Z0-9-]+$"
    )
    name: str = Field(
        validation_alias=AliasPath("repository", "name"), pattern=r"^[a-zA-Z0-9_.-]+$"
    )
    title: str = Field(validation_alias=AliasPath("pull_request", "title"), max_length=500)
    author: str = Field(validation_alias=AliasPath("pull_request", "user", "login"), max_length=255)
    head: Sha = Field(validation_alias=AliasPath("pull_request", "head", "sha"))
    base: Sha = Field(validation_alias=AliasPath("pull_request", "base", "sha"))
    before: Sha | None = None
    updated: AwareDatetime = Field(validation_alias=AliasPath("pull_request", "updated_at"))


def enqueue_pull_request(db: Session, event: PullEvent, delivery: str) -> tuple[str, str | None]:
    # Serialize first delivery and subsequent pushes even before the PR row exists.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    repository = db.scalar(
        select(Repository)
        .join(User)
        .where(
            Repository.github_repo_id == str(event.repo_id), User.github_id == str(event.owner_id)
        )
        .with_for_update()
    )
    if (
        not repository
        or repository.owner.lower() != event.owner.lower()
        or repository.name.lower() != event.name.lower()
    ):
        return "ignored", None

    if db.scalar(select(PullRequestRun).where(PullRequestRun.delivery_id == delivery)):
        return "duplicate", None

    pr = db.scalar(
        select(PullRequest)
        .where(
            PullRequest.repository_id == repository.id, PullRequest.github_pr_number == event.number
        )
        .with_for_update()
    )
    if pr is None:
        pr = PullRequest(repository_id=repository.id, github_pr_number=event.number)
        db.add(pr)
    else:
        previous = db.get(PullRequestRun, pr.analysis_id) if pr.analysis_id else None
        if delivery == pr.last_delivery_id or (
            pr.head_sha == event.head and pr.base_sha == event.base
        ):
            return "duplicate", None
        if event.action == "opened":
            return "ignored", None
        if previous and previous.event_at:
            last = (
                previous.event_at.astimezone(UTC)
                if previous.event_at.tzinfo
                else previous.event_at.replace(tzinfo=UTC)
            )
            if event.updated < last or (
                event.updated == last and event.before and event.before != pr.head_sha
            ):
                return "ignored", None
        if pr.analysis_id and not previous:
            # Retain the previous job's identity when upgrading a pre-migration SQLite database.
            db.add(
                PullRequestRun(
                    analysis_id=pr.analysis_id,
                    pull_request_id=pr.id,
                    delivery_id=pr.last_delivery_id or f"legacy-{pr.id}",
                    comment_status="UNKNOWN",
                )
            )

    analysis = Analysis(repository_id=repository.id, commit_sha=event.head)
    pr.analysis = analysis
    pr.installation_id = str(event.installation)
    pr.title = event.title
    pr.author = event.author
    pr.html_url = f"https://github.com/{event.owner}/{event.name}/pull/{event.number}"
    pr.base_sha = event.base
    pr.head_sha = event.head
    pr.status = AnalysisStatus.QUEUED
    pr.risk_score = None
    pr.risk_level = None
    pr.changed_files = []
    pr.last_delivery_id = delivery
    pr.updated_at = utcnow()
    db.flush()
    db.add(
        PullRequestRun(
            analysis_id=analysis.id,
            pull_request_id=pr.id,
            delivery_id=delivery,
            event_at=event.updated.astimezone(UTC),
        )
    )
    db.commit()
    return "accepted", analysis.id
