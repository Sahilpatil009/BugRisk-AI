import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import HTTPException

from .config import Settings
from .models import Analysis, FileResult, PullRequest

GITHUB_API = "https://api.github.com"
GITHUB_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def verify_webhook_signature(body: bytes, signature: str | None, secret: str | None) -> bool:
    if (
        not signature
        or not signature.isascii()
        or not secret
        or not signature.startswith("sha256=")
    ):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def app_jwt(settings: Settings) -> str:
    private_key = settings.normalized_github_app_private_key
    if not settings.github_app_id or not private_key:
        raise HTTPException(503, "GitHub App authentication is not configured")
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(
        json.dumps(
            {"iat": now - 60, "exp": now + 540, "iss": settings.github_app_id},
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode()
    key = serialization.load_pem_private_key(private_key.encode(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("GitHub App private key must be an RSA key")
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64url(signature)}"


async def installation_token(settings: Settings, installation_id: str) -> str:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            f"{GITHUB_API}/app/installations/{installation_id}/access_tokens",
            headers={**GITHUB_HEADERS, "Authorization": f"Bearer {app_jwt(settings)}"},
        )
        response.raise_for_status()
        return str(response.json()["token"])


@dataclass(frozen=True)
class PullFiles:
    paths: list[str]
    stats: dict[str, dict[str, int]]


class Superseded(Exception):
    """A newer push replaced the requested revision."""


async def check_head(client: httpx.AsyncClient, url: str, sha: str) -> int:
    response = await client.get(url)
    response.raise_for_status()
    pr = response.json()
    if pr["head"]["sha"] != sha:
        raise Superseded
    return int(pr["changed_files"])


async def pull_request_files(pr: PullRequest, token: str) -> PullFiles:
    repo = pr.repository
    url = f"{GITHUB_API}/repos/{repo.owner}/{repo.name}/pulls/{pr.github_pr_number}"
    headers = {**GITHUB_HEADERS, "Authorization": f"Bearer {token}"}
    paths: list[str] = []
    stats: dict[str, dict[str, int]] = {}
    async with httpx.AsyncClient(timeout=20, headers=headers) as client:
        count = await check_head(client, url, pr.head_sha)
        if count > 3000:
            raise ValueError("GitHub limits the pull request file list to 3000 entries")
        for page in range(1, (count + 99) // 100 + 1):
            response = await client.get(f"{url}/files", params={"per_page": 100, "page": page})
            response.raise_for_status()
            for item in response.json():
                path = item["filename"]
                paths.append(path)
                if path.endswith(".py") and item["status"] != "removed":
                    additions = int(item["additions"])
                    deletions = int(item["deletions"])
                    stats[path] = {
                        "insertions": additions,
                        "deletions": deletions,
                        "lines": additions + deletions,
                    }
        await check_head(client, url, pr.head_sha)
        if len(set(paths)) != count:
            raise ValueError("Incomplete GitHub file list")
    return PullFiles(paths, stats)


REPORT_MARKER = "<!-- bugrisk-ai:change-risk -->"


def safe_path(path: str) -> str:
    return " ".join(path.splitlines()).replace("|", r"\|").replace("`", "'")


def render_pull_request_report(pull_request: Any, analysis: Any, files: list[Any]) -> str:
    if analysis.change_risk_probability is None:
        return (
            f"{REPORT_MARKER}\n## BugRisk AI change-risk report\n\n"
            f"Reviewed `{analysis.commit_sha[:12]}`. No changed Python files to score."
        )
    demo = analysis.model_version == "demo-heuristic-v1"
    label = "Demo change risk (heuristic)" if demo else "Calibrated change risk"
    contribution = "Heuristic weight" if demo else "SHAP"
    risk = round(float(analysis.change_risk_probability) * 100)
    ranked = sorted(files, key=lambda item: item.file_priority_score, reverse=True)[:10]
    rows = "\n".join(
        f"| `{safe_path(item.file_path)}` | {round(item.file_priority_score * 100)}% "
        f"| {item.risk_level.value} |"
        for item in ranked
    )
    if not rows:
        rows = "| No changed Python files were analyzed | - | - |"
    factors: list[str] = []
    if ranked:
        strongest = sorted(
            ranked[0].explanations,
            key=lambda item: abs(item["shap_value"]),
            reverse=True,
        )[:3]
        for factor in strongest:
            feature = factor["feature_name"].replace("_", " ").title()
            factors.append(f"- **{feature}**: {contribution} {factor['shap_value']:+.3f}")
    recommendations = "\n".join(
        f"- {item}" for item in (ranked[0].recommendations[:3] if ranked else [])
    )
    return (
        f"{REPORT_MARKER}\n## BugRisk AI change-risk report\n\n"
        f"**{label}:** {risk}% ({analysis.risk_level.value})  \n"
        f"**Analyzed commit:** `{analysis.commit_sha[:12]}`  \n"
        f"**Changed Python files analyzed:** {len(files)}\n\n"
        "File scores are review-priority rankings, not probabilities that a file "
        "contains a bug.\n\n"
        "| File | Priority | Level |\n| --- | ---: | --- |\n"
        f"{rows}\n\n"
        "### Strongest evidence\n"
        f"{chr(10).join(factors) or '- No model evidence available.'}\n\n"
        "### Recommended checks\n"
        f"{recommendations or '- Complete peer review and focused regression testing.'}\n\n"
        "_Generated by BugRisk AI. Use this report to prioritize review and testing; "
        "it does not guarantee defects._"
    )


async def find_report(client: httpx.AsyncClient, url: str, app_id: str | None) -> str | None:
    # Reconcile an ambiguous POST (e.g. a timeout after GitHub saved the comment).
    page = 1
    while True:
        response = await client.get(url, params={"per_page": 100, "page": page})
        response.raise_for_status()
        comments = response.json()
        for comment in comments:
            author = comment.get("performed_via_github_app") or {}
            if str(author.get("id")) == app_id and comment["body"].startswith(REPORT_MARKER):
                return str(comment["id"])
        if len(comments) < 100:
            return None
        page += 1


async def publish_pull_request_report(
    settings: Settings, pull_request: PullRequest, analysis: Analysis, files: list[FileResult]
) -> str:
    token = await installation_token(settings, pull_request.installation_id)
    headers = {**GITHUB_HEADERS, "Authorization": f"Bearer {token}"}
    body = {"body": render_pull_request_report(pull_request, analysis, files)}
    repo = pull_request.repository
    root = f"{GITHUB_API}/repos/{repo.owner}/{repo.name}"
    number = pull_request.github_pr_number
    url = f"{root}/issues/{number}/comments"
    async with httpx.AsyncClient(timeout=10, headers=headers) as client:
        comment_id = pull_request.github_comment_id or await find_report(
            client, url, settings.github_app_id
        )
        await check_head(client, f"{root}/pulls/{number}", pull_request.head_sha)
        if comment_id:
            response = await client.patch(f"{root}/issues/comments/{comment_id}", json=body)
            if response.status_code != 404:
                response.raise_for_status()
                return str(response.json()["id"])
        response = await client.post(url, json=body)
        response.raise_for_status()
        return str(response.json()["id"])
