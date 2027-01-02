# Architecture

```text
Browser -> Next.js dashboard -> FastAPI -> PostgreSQL / Supabase
GitHub PR -> signed webhook ----^             |
       ^                                      +-> pull request state
       +---- updated risk comment <--- GitHub App installation token
                                  |
                                  +-> analysis queue <- Python worker
                                                        |
                                   temporary Git clone + metrics
                                                        |
                                 calibrated model -> SHAP -> file priorities
```

## Risk contract

`change_risk_probability` is the calibrated supervised-model output for a commit. ApacheJIT's
`buggy` label is commit-level, so BugRisk AI does not relabel individual files as known buggy
examples. `file_priority_score` combines 55% change risk with 45% bounded file evidence. It is
used only for ranking review attention.

Risk bands are `LOW` at 0–30%, `MEDIUM` above 30–60%, `HIGH` above 60–80%, and `CRITICAL` above
80–100%.

## Analysis lifecycle

The API inserts `QUEUED` and immediately returns an analysis identifier. A worker claims queued
rows, transitions through `ANALYZING` and `PREDICTING`, then writes files and marks the analysis
`COMPLETED`. Exceptions are stored as sanitized `FAILED` messages. Demo mode can run the same
processor as a FastAPI background task for simple local use.

Repository source is cloned into an OS temporary directory and removed on success or failure.
Private credentials are passed through Git's process environment as an HTTP header, not embedded
in a clone URL.

For pull requests, the webhook verifies the signature, records the delivery, and queues the PR
head SHA. The worker uses a short-lived GitHub App installation token to fetch the changed paths
and the pull ref. It verifies the head SHA and scores only changed Python files present at that
revision. The dashboard links to the exact analysis in the PR report. Each new revision updates
the same GitHub comment. If delivery fails, the repository owner can retry the comment from the
dashboard without rerunning the analysis.

## Persistence and isolation

SQLite provides a credential-free demo. Production uses `DATABASE_URL` with PostgreSQL/Supabase.
Repository and analysis detail queries include the authenticated user owner condition.
The SQL migration additionally enables RLS based on the transaction-local
`app.current_user_id`. A trusted backend service role may bypass RLS for OAuth bootstrap
and worker processing while API ownership checks remain mandatory.

## Product adoption metrics

The reliability panel shows aggregate product adoption to GitHub accounts allowlisted by the
backend. All figures cover analyses queued in the rolling 30-day UTC window and exclude the
demo account.

- **PR analysis adoption** is the number of unique GitHub repositories with a completed PR
  analysis divided by the number with any analysis created in the window, regardless of its
  current status. Multiple installations, users, and PR revisions do not increase the
  repository count. The panel shows a dash when there are no active repositories.
- **Returning users** counts owners with completed manual analyses of different GitHub
  repositories on different UTC dates within the window. The panel also shows the total users
  with a completed manual analysis. Repository ownership and persisted PR-run links provide
  attribution and exclude automated runs. The app does not persist login or session history,
  so this is a repeat analysis measure and cannot establish a return visit or a new login.
  Both qualifying runs must be in the window.
- **Distinct repositories analyzed** counts GitHub repository IDs with a completed analysis.
- **Distinct PRs analyzed** counts GitHub repository ID and PR number pairs with a completed
  analysis, including historical revisions and legacy PR links.
- **High-priority files flagged** counts GitHub repository ID and file path pairs that received
  a High or Critical priority in any completed analysis. Repeat runs and duplicate repository
  connections count once. Renamed paths count separately.

The API returns aggregate counts only and requires the existing trusted PostgreSQL role used
by the worker. Repository access and RLS policies are unchanged.

## Provider-neutral recommendation extension

The MVP recommendation engine is deterministic and based only on SHAP evidence and file metrics.
A future LLM adapter may rewrite those actions into friendlier prose, but it must accept and
return a schema that contains no writable score fields. Invalid or unavailable provider output
falls back to the deterministic actions.

## Phase 6 research extension (CodeBERT)

The deployed model consumes only the 11 git/code metrics. To test whether source-code semantics
add signal, `ml/embeddings` reconstructs the changed source files for historical ApacheJIT commits
from the public Apache GitHub mirrors (one bulk `git log --name-only` plus one bulk
`git cat-file --batch` per mirror) and encodes each changed file with CodeBERT. The commit vector
is the L2-normalized mean of its changed-file vectors, cached by content hash.
`ml/training/train_codebert.py` trains an MLP on metrics + embedding and a metrics-only XGBoost on
the exact same rows, using the identical temporal split, Platt calibration, and F2 threshold
protocol, then writes `codebert_comparison.json`. This stays out of the live `/predict` path until
the comparison justifies the extra inference cost. See
[docs/research/codebert-vs-metrics.md](research/codebert-vs-metrics.md).
