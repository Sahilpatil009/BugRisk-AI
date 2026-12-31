from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import ensure_demo_user
from app.database import SessionLocal
from app.main import app
from app.models import Analysis, AnalysisStatus, PullRequest, PullRequestRun, Repository, User


def test_reliability_window_historical_pr_runs_and_ownership(monkeypatch):
    now = datetime(2026, 12, 30, tzinfo=UTC)
    monkeypatch.setattr("app.reliability.utcnow", lambda: now)
    identifier = str(uuid4())
    with SessionLocal() as db:
        owner = ensure_demo_user(db)
        other = User(github_id=identifier, github_username=identifier)
        db.add(other)
        db.flush()
        repo, empty, private = [
            Repository(
                user_id=user_id,
                github_repo_id=f"{identifier}-{name}",
                name=name,
                owner="fixture",
                url=f"https://github.com/fixture/{name}",
            )
            for name, user_id in (
                ("reliability", owner.id),
                ("empty", owner.id),
                ("private", other.id),
            )
        ]
        db.add_all([repo, empty, private])
        db.flush()
        runs = []
        for days, status, seconds in [
            (30, AnalysisStatus.COMPLETED, 10),
            (2, AnalysisStatus.COMPLETED, 30),
            (1, AnalysisStatus.FAILED, 50),
            (1, AnalysisStatus.PREDICTING, None),
            (31, AnalysisStatus.COMPLETED, 300),
            (-1, AnalysisStatus.COMPLETED, 300),
            (1, AnalysisStatus.COMPLETED, None),
        ]:
            created = now - timedelta(days=days)
            runs.append(
                Analysis(
                    repository_id=repo.id,
                    status=status,
                    created_at=created,
                    completed_at=created + timedelta(seconds=seconds)
                    if seconds is not None
                    else None,
                )
            )
        db.add_all(runs)
        db.flush()
        pr = PullRequest(
            repository_id=repo.id,
            analysis_id=runs[1].id,
            github_pr_number=1,
            installation_id="1",
            title="Example",
            author="fixture",
            html_url="https://github.com/fixture/reliability/pull/1",
            base_sha="a",
            head_sha="b",
        )
        db.add(pr)
        db.flush()
        db.add_all(
            [
                PullRequestRun(analysis_id=run.id, pull_request_id=pr.id, delivery_id=str(uuid4()))
                for run in (runs[0], runs[1], runs[4])
            ]
        )
        repo_id, empty_id, private_id = repo.id, empty.id, private.id
        db.commit()

    with TestClient(app) as client:
        response = client.get(f"/repositories/{repo_id}/reliability")
        assert response.status_code == 200
        assert response.json() == {
            "window_days": 30,
            "all_runs": {
                "total_runs": 5,
                "finished_runs": 4,
                "completed_runs": 3,
                "completion_rate": 0.75,
                "timed_runs": 2,
                "median_duration_seconds": 20,
                "p95_duration_seconds": 29,
            },
            "pull_request_runs": {
                "total_runs": 2,
                "finished_runs": 2,
                "completed_runs": 2,
                "completion_rate": 1,
                "timed_runs": 2,
                "median_duration_seconds": 20,
                "p95_duration_seconds": 29,
            },
        }
        empty_stats = client.get(f"/repositories/{empty_id}/reliability").json()["all_runs"]
        assert empty_stats["total_runs"] == 0
        assert empty_stats["completion_rate"] is None
        assert empty_stats["median_duration_seconds"] is None
        assert empty_stats["p95_duration_seconds"] is None
        assert client.get(f"/repositories/{private_id}/reliability").status_code == 404
