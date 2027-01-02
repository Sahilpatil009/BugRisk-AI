import base64
import json
from contextlib import closing
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.auth import ensure_demo_user
from app.database import Base, get_db
from app.main import app, settings
from app.models import (
    Analysis,
    AnalysisStatus,
    FileResult,
    PullRequest,
    PullRequestRun,
    Repository,
    RiskLevel,
    User,
)
from app.reliability import adoption_metrics


def test_adoption_window_and_access(tmp_path, monkeypatch):
    now = datetime(2026, 12, 30, 12, tzinfo=UTC)
    monkeypatch.setattr("app.reliability.utcnow", lambda: now)
    monkeypatch.setattr(settings, "adoption_admin_github_ids", " 1001, 9000 ")
    monkeypatch.setattr(settings, "demo_mode", False)
    engine = create_engine(f"sqlite:///{tmp_path / 'adoption.db'}")
    Base.metadata.create_all(engine)

    def scoped_db():
        with Session(engine) as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, scoped_db)

    with Session(engine) as db:
        empty = adoption_metrics(db)
        assert empty.pr_analysis_adoption_rate is None
        assert empty.active_repositories == empty.returning_users == 0
        assert set(empty.reporting.model_dump().values()) == {0}

        def account(github_id):
            user = User(github_id=github_id, github_username=f"user-{github_id}")
            db.add(user)
            db.flush()
            return user

        def repository(owner, github_repo_id):
            repo = Repository(
                user_id=owner.id,
                github_repo_id=github_repo_id,
                name=github_repo_id,
                owner="fixture",
                url=f"https://github.com/fixture/{github_repo_id}",
            )
            db.add(repo)
            db.flush()
            return repo

        def run(repo, days, status=AnalysisStatus.COMPLETED, hours=0):
            analysis = Analysis(
                repository_id=repo.id,
                status=status,
                created_at=now - timedelta(days=days, hours=hours),
            )
            db.add(analysis)
            db.flush()
            return analysis

        def link_pr(repo, current, history=None):
            pr = PullRequest(
                repository_id=repo.id,
                analysis_id=current.id,
                github_pr_number=1,
                installation_id="1",
                title="Fixture",
                author="fixture",
                html_url=f"{repo.url}/pull/1",
                base_sha="a",
                head_sha="b",
            )
            db.add(pr)
            db.flush()
            if history is not None:
                db.add(
                    PullRequestRun(
                        analysis_id=history.id,
                        pull_request_id=pr.id,
                        delivery_id=history.id,
                    )
                )

        admin = account("1001")
        repo_a, repo_b = (repository(admin, key) for key in ("a", "b"))
        # Both UTC dates and repositories differ somewhere, even though the
        # first and last runs are on the same repository.
        first_a = run(repo_a, 30)
        run(repo_b, 30)
        latest_a = run(repo_a, 1)
        link_pr(repo_b, run(repo_b, 1, AnalysisStatus.FAILED), run(repo_b, 2))

        same_day = account("1002")
        shared_a, repo_c = (repository(same_day, key) for key in ("a", "c"))
        run(shared_a, 2)
        run(repo_c, 2, hours=4)
        shared_a_pr = run(shared_a, 1)
        link_pr(shared_a, shared_a_pr)  # Legacy link, with no run history.

        automation = account("1003")
        shared_b, repo_d = (repository(automation, key) for key in ("b", "d"))
        run(shared_b, 2)
        run(shared_b, 3)
        failed = run(repo_d, 1, AnalysisStatus.FAILED)
        link_pr(repo_d, failed, run(repo_d, 31))
        run(repo_d, 1, AnalysisStatus.QUEUED)
        out_of_window = repository(automation, "out-of-window")
        run(out_of_window, 31)
        future = run(out_of_window, -1)

        pr_only_repo = repository(account("1004"), "e")
        pr_only = run(pr_only_repo, 1)
        link_pr(pr_only_repo, pr_only, pr_only)
        # The same GitHub PR through a second owner's connection.
        link_pr(shared_b, run(shared_b, 1))
        demo_repo = repository(ensure_demo_user(db), "demo-fixture")
        demo_run = run(demo_repo, 1)
        link_pr(demo_repo, demo_run)
        db.add_all(
            FileResult(
                analysis_id=analysis.id, file_path=path, file_priority_score=90, risk_level=level
            )
            for analysis, path, level in (
                (first_a, "shared.py", RiskLevel.HIGH),
                (latest_a, "shared.py", RiskLevel.LOW),
                (shared_a_pr, "shared.py", RiskLevel.CRITICAL),
                (pr_only, "shared.py", RiskLevel.CRITICAL),
                (latest_a, "medium.py", RiskLevel.MEDIUM),
                (failed, "failed.py", RiskLevel.HIGH),
                (future, "future.py", RiskLevel.HIGH),
                (demo_run, "demo.py", RiskLevel.HIGH),
            )
        )

        admin_id, non_admin_id = admin.id, same_day.id
        db.commit()

    def sign_in(client, user_id):
        payload = base64.b64encode(json.dumps({"user_id": user_id}).encode())
        client.cookies.set(
            "session", TimestampSigner(settings.session_secret).sign(payload).decode()
        )

    # This endpoint needs only the seeded test database, not model startup.
    with closing(TestClient(app, base_url="https://testserver")) as client:
        assert client.get("/metrics/adoption").status_code == 401
        sign_in(client, non_admin_id)
        assert client.get("/metrics/adoption").status_code == 403
        sign_in(client, admin_id)
        response = client.get("/metrics/adoption")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        assert response.json() == {
            "window_days": 30,
            "active_repositories": 5,
            "repositories_with_completed_pr_analysis": 3,
            "pr_analysis_adoption_rate": 0.6,
            "users_with_completed_manual_analysis": 3,
            "returning_users": 1,
            "reporting": {
                "repositories_analyzed": 4,
                "pull_requests_analyzed": 3,
                "high_priority_files_flagged": 2,
            },
        }
        monkeypatch.setattr(settings, "adoption_admin_github_ids", "")
        assert client.get("/metrics/adoption").status_code == 403
