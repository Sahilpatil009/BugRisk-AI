import ast
import base64
import math
import os
import tempfile
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from git import Repo
from radon.complexity import cc_visit  # type: ignore[import-untyped]


@dataclass
class RepositorySnapshot:
    commit_sha: str
    commit_features: dict[str, float]
    files: list[dict[str, float | int | str]]


def _dependencies(source: str) -> int:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 0
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
    return len(imports)


def _entropy(values: list[int]) -> float:
    total = sum(values)
    if not total:
        return 0.0
    return -sum((value / total) * math.log2(value / total) for value in values if value)


def _clone_environment(token: str | None) -> dict[str, str]:
    env = os.environ.copy()
    if token:
        credential = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env.update(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {credential}",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
    return env


def analyze_repository(
    url: str,
    branch: str,
    token: str | None = None,
    commit_sha: str | None = None,
    *,
    changed_paths: list[str] | None = None,
    base_sha: str | None = None,
    pull_request_number: int | None = None,
    pull_stats: dict[str, dict[str, int]] | None = None,
) -> RepositorySnapshot:
    with tempfile.TemporaryDirectory(prefix="bugrisk-") as directory:
        if pull_request_number is not None:
            if not commit_sha or changed_paths is None:
                raise ValueError("A PR requires its head and changed paths")
            # Fetch the base repository's pull ref, including heads from forks.
            with Repo.init(directory) as repo:
                repo.create_remote("origin", url)
                with repo.git.custom_environment(**_clone_environment(token)):
                    repo.git.fetch("origin", f"refs/pull/{pull_request_number}/head", depth=100)
                if repo.git.rev_parse("FETCH_HEAD") != commit_sha:
                    raise ValueError("The pull request head has changed")
                return _analyze_clone(
                    repo, directory, commit_sha, changed_paths, base_sha, pull_stats
                )
        with Repo.clone_from(
            url,
            directory,
            branch=branch,
            env=_clone_environment(token),
            multi_options=["--depth=100"],
        ) as repo:
            return _analyze_clone(repo, directory, commit_sha, changed_paths, base_sha)


def _diff_stats(
    repo: Repo, base_sha: str, head_sha: str, changed_paths: list[str] | None
) -> dict[str, dict[str, int]]:
    arguments = ["--numstat", f"{base_sha}..{head_sha}"]
    if changed_paths:
        arguments.extend(["--", *changed_paths])
    output = repo.git.diff(*arguments)
    result: dict[str, dict[str, int]] = {}
    for line in output.splitlines():
        added, deleted, path = line.split("\t", 2)
        result[path] = {
            "insertions": int(added) if added.isdigit() else 0,
            "deletions": int(deleted) if deleted.isdigit() else 0,
            "lines": (int(added) if added.isdigit() else 0)
            + (int(deleted) if deleted.isdigit() else 0),
        }
    return result


def _analyze_clone(
    repo: Repo,
    directory: str,
    commit_sha: str | None,
    changed_paths: list[str] | None = None,
    base_sha: str | None = None,
    pull_stats: dict[str, dict[str, int]] | None = None,
) -> RepositorySnapshot:
    if commit_sha:
        repo.git.checkout(commit_sha)
    head = repo.head.commit
    root = Path(directory).resolve()
    if changed_paths is None:
        candidates = (path for path in root.rglob("*.py") if ".git" not in path.parts)
    else:
        candidates = (root / path for path in changed_paths if path.endswith(".py"))
    python_paths = [
        path
        for path in candidates
        if path.is_file() and path.resolve() == path and path.is_relative_to(root)
    ]
    if not python_paths:
        if changed_paths is not None:
            return RepositorySnapshot(head.hexsha, {}, [])
        raise ValueError("No Python files were found in the selected repository")
    if changed_paths is not None and len(python_paths) > 500:
        raise ValueError("Pull request exceeds the 500 Python file limit")

    commits = list(repo.iter_commits(max_count=100))
    author_counts = Counter(str(commit.author.email or commit.author.name) for commit in commits)
    head_author = str(head.author.email or head.author.name)
    stats: Mapping[str, Mapping[str, int]]
    if pull_stats is not None:
        stats = {
            path.relative_to(root).as_posix(): pull_stats[path.relative_to(root).as_posix()]
            for path in python_paths
        }
    elif base_sha:
        stats = _diff_stats(repo, base_sha, head.hexsha, changed_paths)
    else:
        stats = {
            str(path): {
                "insertions": values["insertions"],
                "deletions": values["deletions"],
                "lines": values["lines"],
            }
            for path, values in head.stats.files.items()
        }
    changes = [int(value.get("lines", 0)) for value in stats.values()]
    added = sum(int(value.get("insertions", 0)) for value in stats.values())
    deleted = sum(int(value.get("deletions", 0)) for value in stats.values())
    now = datetime.now(UTC)
    commit_features = {
        "lines_added": float(added),
        "lines_deleted": float(deleted),
        "files_changed": float(max(len(stats), 1)),
        "code_churn": float(added + deleted),
        "commit_entropy": _entropy(changes),
        "developer_experience": float(author_counts[head_author]),
        "file_age_days": 0.0,
        "commit_frequency": float(
            sum(1 for commit in commits if (now - commit.committed_datetime).days <= 30)
        ),
        "contributor_count": float(len(author_counts)),
        "complexity": 0.0,
        "previous_defects": float(
            sum(
                1
                for commit in commits
                if any(word in commit.message.lower() for word in ("fix", "bug", "defect"))
            )
        ),
    }

    file_results: list[dict[str, float | int | str]] = []
    complexities: list[float] = []
    ages: list[int] = []
    for path in python_paths[:500]:
        relative = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8", errors="ignore")
        history = list(repo.iter_commits(paths=relative, max_count=100))
        contributors = {str(commit.author.email or commit.author.name) for commit in history}
        first_date = history[-1].committed_datetime if history else head.committed_datetime
        age_days = max((now - first_date).days, 0)
        complexity = float(sum(block.complexity for block in cc_visit(source)))
        file_stats: Any = stats.get(relative, {})
        lines_added = int(file_stats.get("insertions", 0))
        lines_deleted = int(file_stats.get("deletions", 0))
        previous_defects = sum(
            1
            for commit in history
            if any(word in commit.message.lower() for word in ("fix", "bug", "defect"))
        )
        item: dict[str, float | int | str] = {
            "file_path": relative,
            "loc": sum(1 for line in source.splitlines() if line.strip()),
            "complexity": round(complexity, 2),
            "code_churn": lines_added + lines_deleted,
            "commit_count": len(history),
            "contributor_count": len(contributors),
            "file_age_days": age_days,
            "lines_added": lines_added,
            "lines_deleted": lines_deleted,
            "dependency_count": _dependencies(source),
            "previous_defects": previous_defects,
        }
        file_results.append(item)
        complexities.append(complexity)
        ages.append(age_days)

    commit_features["complexity"] = float(sum(complexities) / max(len(complexities), 1))
    commit_features["file_age_days"] = float(sum(ages) / max(len(ages), 1))
    return RepositorySnapshot(head.hexsha, commit_features, file_results)
