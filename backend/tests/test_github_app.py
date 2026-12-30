import hashlib
import hmac
import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from git import Actor, Repo

from app.analyzer import analyze_repository
from app.auth import current_user
from app.database import SessionLocal
from app.github_app import render_pull_request_report, verify_webhook_signature
from app.main import app, settings
from app.models import Analysis, PullRequestRun, Repository, User
from app.services import process_analysis, publish_report


def _signature(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_webhook_signature_rejects_missing_and_tampered_payloads():
    body = b'{"action":"opened"}'
    assert verify_webhook_signature(body, _signature(body, "secret"), "secret")
    assert not verify_webhook_signature(body + b"x", _signature(body, "secret"), "secret")
    assert not verify_webhook_signature(body, None, "secret")


@pytest.fixture
def connected(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "github_webhook_secret", "webhook-secret")
    monkeypatch.setattr(settings, "github_app_id", "77")
    monkeypatch.setattr(settings, "inline_worker", False)
    monkeypatch.setattr(settings, "llm_rewrite_url", None)
    monkeypatch.setattr(settings, "model_path", tmp_path / "demo.joblib")
    identifier = str(uuid.uuid4().int % 10**12 + 1)
    user = User(github_username=f"owner-{identifier}", github_id=identifier)
    with SessionLocal() as db:
        db.add(user)
        db.flush()
        repo = Repository(
            user_id=user.id,
            github_repo_id=identifier,
            owner=user.github_username,
            name="example",
            url="https://github.com/test/example.git",
        )
        db.add(repo)
        db.commit()
    app.dependency_overrides[current_user] = lambda: user
    try:
        with TestClient(app) as client:
            yield client, repo
    finally:
        app.dependency_overrides.pop(current_user, None)
        with SessionLocal() as db:
            db.delete(db.get(Repository, repo.id))
            db.delete(db.get(User, user.id))
            db.commit()


def send(client, repo, delivery, head="a" * 40, action="opened", second=1, owner_id=None):
    payload = {
        "action": action,
        "installation": {"id": 77},
        "number": 12,
        "repository": {
            "id": int(repo.github_repo_id),
            "name": repo.name,
            "owner": {"id": owner_id or int(repo.github_repo_id), "login": repo.owner},
        },
        "pull_request": {
            "title": "Add risky change",
            "user": {"login": "octocat"},
            "head": {"sha": head},
            "base": {"sha": "b" * 40},
            "updated_at": f"2026-01-01T00:00:{second:02}Z",
        },
    }
    body = json.dumps(payload).encode()
    return client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": f"{repo.id}-{delivery}",
            "X-Hub-Signature-256": _signature(body, "webhook-secret"),
        },
    )


def current(client, repo):
    response = client.get(f"/repositories/{repo.id}/pull-requests")
    assert response.status_code == 200
    return response.json()[0]


def test_rapid_push_keeps_old_job_scoped_and_rejects_replay(connected, monkeypatch):
    client, repo = connected
    assert send(client, repo, "first").status_code == 202
    first = current(client, repo)["analysis_id"]
    assert send(client, repo, "second", "c" * 40, "synchronize", 3).json()["status"] == "accepted"
    assert send(client, repo, "first").json()["status"] == "duplicate"
    assert send(client, repo, "third", "c" * 40, "synchronize", 3).json()["status"] == "duplicate"
    assert send(client, repo, "late", "d" * 40, "synchronize", 2).json()["status"] == "ignored"
    latest = current(client, repo)
    assert latest["head_sha"] == "c" * 40
    assert latest["analysis_id"] != first
    assert latest["changed_files"] == []

    def unexpected(*args, **kwargs):
        pytest.fail("Superseded work must never run as a whole-repository analysis")

    monkeypatch.setattr("app.services.analyze_repository", unexpected)
    process_analysis(first)
    with SessionLocal() as db:
        assert db.get(PullRequestRun, first).comment_status == "SKIPPED"
        assert "Superseded" in db.get(Analysis, first).error_message
    assert current(client, repo)["status"] == "QUEUED"


def test_webhook_owner_validation_and_payloads(connected):
    client, repo = connected
    assert send(client, repo, "invalid", "bad-sha").status_code == 400
    assert send(client, repo, "other", owner_id=99999999999999).json()["status"] == "ignored"
    assert send(client, repo, "ignored", action="closed").json()["status"] == "ignored"
    assert client.get(f"/repositories/{repo.id}/pull-requests").json() == []
    for body, event, status in [(b"bad", "pull_request", 400), (b"{}", "ping", 202)]:
        response = client.post(
            "/webhooks/github",
            content=body,
            headers={
                "X-GitHub-Event": event,
                "X-Hub-Signature-256": _signature(body, "webhook-secret"),
            },
        )
        assert response.status_code == status


@pytest.fixture
def github(monkeypatch):
    state = {"head": "a" * 40, "files": [], "comments": [], "writes": [], "mode": "ok"}

    async def token(*args):
        return "installation-test"

    monkeypatch.setattr("app.services.installation_token", token)
    monkeypatch.setattr("app.github_app.installation_token", token)

    def handler(request):
        assert request.headers["Authorization"] == "Bearer installation-test"
        path = request.url.path
        if path.endswith("/pulls/12"):
            return httpx.Response(
                200, json={"head": {"sha": state["head"]}, "changed_files": len(state["files"])}
            )
        if path.endswith("/pulls/12/files"):
            start = (int(request.url.params["page"]) - 1) * 100
            return httpx.Response(200, json=state["files"][start : start + 100])
        if request.method == "GET" and path.endswith("/issues/12/comments"):
            return httpx.Response(200, json=state["comments"])
        if request.method in ("POST", "PATCH"):
            state["writes"].append((request.method, path))
            if state["mode"] == "blocked":
                return httpx.Response(403)
            comment = {
                "id": 42,
                "body": json.loads(request.content)["body"],
                "performed_via_github_app": {"id": 77},
            }
            if request.method == "POST":
                state["comments"].append(comment)
                if state["mode"] == "timeout":
                    raise httpx.ReadTimeout("Response lost")
            else:
                assert path.endswith("/issues/comments/42")
                state["comments"][0] = comment
            return httpx.Response(200, json=comment)
        pytest.fail(f"Unexpected GitHub request {path}")

    original = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )
    return state


def test_open_and_push_analyze_git_ref_and_edit_one_comment(
    connected, github, monkeypatch, tmp_path
):
    client, repo = connected
    monkeypatch.setattr(settings, "inline_worker", True)
    author = Actor("Test", "dev@example.org")
    source = tmp_path / "origin"
    source.mkdir()

    def local_clone(url, branch, token, commit, **kwargs):
        assert url == f"https://github.com/{repo.owner}/example.git"
        assert token == "installation-test"
        return analyze_repository(str(source), branch, token, commit, **kwargs)

    monkeypatch.setattr("app.services.analyze_repository", local_clone)
    with Repo.init(source) as git:
        (source / "unchanged.py").write_text("x = 5\n", encoding="utf8")
        git.index.add(["unchanged.py"])
        git.index.commit("base", author=author, committer=author)
        github["files"] = [{"filename": f"notes{i}.md", "status": "modified"} for i in range(99)]
        github["files"] += [
            {"filename": "removed.py", "status": "removed"},
            {"filename": "changed.py", "status": "added", "additions": 7, "deletions": 2},
        ]
        runs = []
        for i, action in enumerate(("opened", "synchronize"), 1):
            (source / "changed.py").write_text(f"x = {i}\n", encoding="utf8")
            git.index.add(["changed.py"])
            head = git.index.commit(action, author=author, committer=author).hexsha
            git.git.update_ref("refs/pull/12/head", head)
            github["head"] = head
            assert send(client, repo, action, head, action, i).status_code == 202
            result = current(client, repo)
            assert result["status"] == "COMPLETED"
            assert result["comment_status"] == "POSTED"
            assert len(result["changed_files"]) == 101
            runs.append(result["analysis_id"])
            files = client.get(f"/analyses/{runs[-1]}/files").json()["items"]
            assert [item["file_path"] for item in files] == ["changed.py"]
            assert files[0]["code_churn"] == 9
            assert files[0]["recommendations"]
            assert head[:12] in github["comments"][0]["body"]
            assert "Demo change risk (heuristic)" in github["comments"][0]["body"]
            assert "SHAP" not in github["comments"][0]["body"]
        assert runs[0] != runs[1]
        assert len(github["comments"]) == 1
        assert [method for method, _ in github["writes"]] == ["POST", "PATCH"]
        assert client.get(f"/analyses/{runs[0]}/files").json()["total"] == 1


def test_failed_comment_can_be_retried_without_rescoring(connected, github):
    client, repo = connected
    github["mode"] = "blocked"
    send(client, repo, "first")
    run = current(client, repo)["analysis_id"]
    process_analysis(run)
    item = current(client, repo)
    assert item["status"] == "COMPLETED"
    assert item["risk_score"] is None
    assert item["comment_status"] == "FAILED"
    route = f"/analyses/{run}/retry-comment"
    app.dependency_overrides[current_user] = lambda: User(id="someone-else")
    assert client.post(route).status_code == 404
    assert client.get(f"/repositories/{repo.id}/pull-requests").status_code == 404
    app.dependency_overrides[current_user] = lambda: User(id=repo.user_id)
    github["mode"] = "ok"
    assert client.post(route).status_code == 202
    assert current(client, repo)["comment_status"] == "POSTED"
    assert "No changed Python files" in github["comments"][0]["body"]
    assert client.post(route).status_code == 409
    publish_report(run)
    assert len(github["comments"]) == 1


def test_lost_response_reuses_created_comment(connected, github):
    client, repo = connected
    github["mode"] = "timeout"
    send(client, repo, "first")
    process_analysis(current(client, repo)["analysis_id"])
    assert current(client, repo)["comment_status"] == "POSTED"
    assert [method for method, _ in github["writes"]] == ["POST", "PATCH"]
    assert len(github["comments"]) == 1


def test_worker_ignores_head_changed_before_webhook_arrives(connected, github):
    client, repo = connected
    send(client, repo, "first")
    run = current(client, repo)["analysis_id"]
    github["head"] = "c" * 40

    process_analysis(run)

    assert current(client, repo)["status"] == "FAILED"
    assert current(client, repo)["comment_status"] == "SKIPPED"
    assert github["writes"] == []

    send(client, repo, "second", github["head"], "synchronize", 2)
    process_analysis(current(client, repo)["analysis_id"])
    assert current(client, repo)["status"] == "COMPLETED"
    assert current(client, repo)["comment_status"] == "POSTED"


def test_invalid_webhook_signature_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "github_webhook_secret", "webhook-secret")
    with TestClient(app) as client:
        response = client.post(
            "/webhooks/github",
            content=b"{}",
            headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": "sha256=bad"},
        )
    assert response.status_code == 401


def test_pull_request_report_preserves_risk_semantics():
    class Level:
        value = "HIGH"

    class AnalysisStub:
        model_version = "apachejit-xgboost-v2"
        change_risk_probability = 0.71
        risk_level = Level()
        commit_sha = "a" * 40

    class FileStub:
        file_path = "src/risky.py"
        file_priority_score = 0.83
        risk_level = Level()
        explanations = [{"feature_name": "code_churn", "feature_value": 20, "shap_value": 0.2}]
        recommendations = ["Add regression coverage."]

    report = render_pull_request_report(object(), AnalysisStub(), [FileStub()])
    assert "Calibrated change risk" in report
    assert "review-priority rankings" in report
    assert "probabilities that a file contains a bug" in report
