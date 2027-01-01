# Phase 6 — CodeBERT + Metrics vs. Metrics-Only Baseline

**Completed.** The five-project comparison ran in Colab on a hosted Tesla T4.
The notebook saved `codebert_comparison.json` to `My Drive/BugRisk-Phase6`. The
production XGBoost model remains in place.
[Colab notebook and run output](https://colab.research.google.com/drive/1jqyy7bztMFRn2KlE6LWnfMwvIEUDcoES)

## Question

The PRD (section 17 / roadmap phase 6) asks whether adding **source-code
semantics** to the git/code metrics improves defect prediction:

> Compare: XGBoost metrics only vs. CodeBERT + metrics. Evaluate whether
> CodeBERT improves defect prediction.

## Setup

- **Data**: the 15-project ApacheJIT input (106,674 commits). ApacheJIT carries
  per-commit metrics but no source text, so the
  extraction stage (`ml/embeddings/extract.py`) clones the public Apache
  GitHub mirrors and records the post-change content of every source file
  (.java/.py/.scala/.kt, capped at 8 files per commit, 20,000 chars per file)
  touched by each dataset commit.
- **Embeddings**: `microsoft/codebert-base` (768-d), mean-pooled over token
  positions, L2-normalized per file; the commit vector is the L2-normalized
  mean of its changed-file vectors. File encodings are cached by content hash
  so re-runs are incremental.
- **Models** (same evaluation cohort for both research variants):
  - Baseline: XGBoost (300 trees, depth 5, lr 0.05) on the 11 git/code
    metrics — the same hyperparameters as `ml/training/train.py`.
  - CodeBERT model: 2-layer MLP (779 → 256 → 1, dropout 0.3, Adam, 1e-3,
    early stopping on validation PR-AUC) on the 11 metrics + 768-d embedding.
- **Evaluation protocol**: per-project temporal 60/20/20 split (no shuffling
  across time), Platt calibration on validation probabilities, recall-aware
  F2 threshold chosen on validation. Metrics: precision, recall, F1, F2,
  ROC-AUC, PR-AUC, confusion matrix.
- **Five-project cohort**: ZooKeeper, Spark, Hadoop MapReduce, Hadoop HDFS, and
  Kafka contributed 8,916 ApacheJIT candidate commits.
  Both models are trained **only on commits whose source resolved in the
  mirrors**, so the comparison is on identical rows.

## Extraction and evaluation cohort

Resolution of dataset commit SHAs against the public mirrors, from
`resolution.json`:

| Project | Dataset commits | SHAs resolved | Commits with source |
| --- | ---: | ---: | ---: |
| apache/zookeeper | 839 | 836 | 832 |
| apache/spark | 1,465 | 1,457 | 1,453 |
| apache/hadoop-mapreduce | 1,321 | 796 | 795 |
| apache/hadoop-hdfs | 2,907 | 2,446 | 2,441 |
| apache/kafka | 2,384 | 2,377 | 2,374 |
| **Total** | **8,916** | **7,912** | **7,895** |

Both models used the same 7,895 commits and the same temporal splits: 4,735 training
commits, 1,579 validation commits, and 1,581 test commits. The test set contained 669
buggy commits. The results apply to the commits with available source. Hadoop had the
largest coverage gaps. The run used `microsoft/codebert-base`, 256 tokens per file,
an embedding batch size of 32, and training seed 42. The metrics scaler was fitted on
training commits. Phase 7 reused all three [ordered split fingerprints](phase7-split-fingerprints.json).

## Results

Both models were calibrated and selected their decision thresholds on validation data.
The table reports held-out test results. The difference is CodeBERT + metrics minus
metrics-only XGBoost.

| Metric | XGBoost (metrics only) | CodeBERT + metrics (MLP) | Δ |
| --- | ---: | ---: | ---: |
| Precision | 0.5216 | 0.4671 | −0.0545 |
| Recall | 0.9372 | 0.9656 | +0.0284 |
| F1 | 0.6702 | 0.6296 | −0.0406 |
| F2 (recall-weighted) | 0.8084 | 0.7958 | −0.0126 |
| ROC-AUC | 0.8014 | 0.7840 | −0.0174 |
| PR-AUC (average precision) | 0.7415 | 0.7194 | −0.0221 |
| Decision threshold | 0.18 | 0.14 | |

Confusion matrices in `[[TN, FP], [FN, TP]]` order were `[[337, 575], [42, 627]]`
for XGBoost and `[[175, 737], [23, 646]]` for CodeBERT + metrics. CodeBERT caught
19 more buggy commits and flagged 162 more clean commits. XGBoost had the higher
PR-AUC, F1, and F2 in this comparison.

Median warm batch scoring took 0.0152 ms per commit for XGBoost and 0.0051 ms for
the MLP with embeddings already available. These measurements exclude CodeBERT
encoding and cannot establish end-to-end prediction latency.

## Interpretation notes

- PR-AUC and recall are the headline metrics here because the buggy class is
  the minority in the test split and, per the PRD, missing a high-risk change is more costly
  than flagging a clean one.
- A null or negative result is a valid, publishable finding: it would mean
  the git/code metrics already capture most of the signal CodeBERT adds at
  this scale, and it sets the ablation baseline for phase 7.
- CodeBERT adds meaningful inference cost (one forward pass per changed file
  vs. an XGBoost predict over 11 numbers), so the metric gap has to justify
  the latency/disk cost before it is promoted into the live `/predict` path.

## How to reproduce

Use the linked Colab notebook to reproduce the reported run. It checks out
`d4ea303`, applies the research-only patch embedded in the notebook, checks the
ApacheJIT input checksum, and saves extraction counts and split fingerprints
alongside the metrics.

Use a hosted GPU and verify the reproduced split fingerprints against the
checked-in JSON before comparing metrics. The follow-up [Phase 7 report](phase7-ablation.md)
documents the GRU and GraphSAGE ablation on these same commits.
