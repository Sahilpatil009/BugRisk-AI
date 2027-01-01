# Phase 7 GRU and GraphSAGE ablation

The full Phase 7 ablation ran on a Colab Tesla T4 using the exact Phase 6
train, validation, and test commits. Adding GRU history to the metrics and
CodeBERT model improved mean test PR-AUC by **0.0480**. The resulting model
scored **0.8185**, compared with **0.7437** for the Phase 7 XGBoost baseline.
Adding GraphSAGE reduced mean PR-AUC by **0.0022** in this configuration.

[Completed Colab run](https://colab.research.google.com/drive/11gFOSwIkWp9tRVMJHG_evdHW9BfXwYda) ·
[Reproduction notebook](../../ml/notebooks/phase7_colab.ipynb) ·
[Full metrics JSON](phase7-ablation-full.json) ·
[Split fingerprints](phase7-split-fingerprints.json)

## Dataset and split verification

ApacheJIT labels whether a commit was bug-inducing. The benchmark used the same
7,895 source-resolved commits and cached CodeBERT embeddings as Phase 6.

| Project | Commits |
| --- | ---: |
| Apache Hadoop HDFS | 2,441 |
| Apache Hadoop MapReduce | 795 |
| Apache Kafka | 2,374 |
| Apache Spark | 1,453 |
| Apache ZooKeeper | 832 |

| Chronological split | Commits | Buggy commits |
| --- | ---: | ---: |
| Training | 4,735 | 3,251 |
| Validation | 1,579 | 942 |
| Test | 1,581 | 669 |

The split is chronological within each project (60/20/20). After joining the
dataset and the required inputs, the notebook verifies counts, positive labels,
and the SHA-256 digest of commit IDs in returned order for each split. The
digest uses ASCII commit IDs separated by a single newline, with no trailing
newline.

## Method

- Compare metrics-only XGBoost with four incremental MLP configurations.
  The MLPs use 11 code and Git metrics and, where enabled, cached 768-dimensional
  CodeBERT vectors, a GRU history encoder, and a changed-file GraphSAGE encoder.
- Give the GRU up to five strictly earlier commits from the same project.
  Of the evaluated commits, 7,892 had prior history. The graph contains up to
  eight changed source files per commit. Of the evaluated snapshots, 4,140 had
  at least one detected edge.
- Fit feature scaling on training data. Run seeds 42, 43, and 44, with up to
  40 epochs and early-stopping patience of six for neural variants.
  Use validation PR-AUC for neural checkpoint selection, Platt calibration on
  validation predictions, and a validation F2-based decision threshold.
  Report held-out test metrics for every variant.

## Test results

Values are mean ± population standard deviation across the three seeds. PR-AUC
is reported as average precision.

| Variant | PR-AUC | ROC-AUC | Precision | Recall | F1 | F2 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| XGBoost (metrics) | 0.7437 ± 0.0016 | 0.8022 ± 0.0010 | 0.5284 ± 0.0128 | 0.9352 ± 0.0063 | 0.6751 ± 0.0087 | 0.8103 ± 0.0023 |
| MLP (metrics) | 0.7719 ± 0.0017 | 0.8114 ± 0.0014 | 0.5543 ± 0.0077 | 0.9183 ± 0.0079 | 0.6912 ± 0.0037 | 0.8116 ± 0.0017 |
| MLP (metrics + CodeBERT) | 0.7705 ± 0.0031 | 0.8130 ± 0.0018 | 0.5519 ± 0.0036 | 0.9228 ± 0.0007 | 0.6907 ± 0.0028 | 0.8134 ± 0.0015 |
| MLP (metrics + CodeBERT + GRU) | **0.8185 ± 0.0064** | **0.8469 ± 0.0033** | 0.5380 ± 0.0066 | **0.9552 ± 0.0042** | 0.6883 ± 0.0045 | **0.8269 ± 0.0014** |
| MLP (metrics + CodeBERT + GRU + GraphSAGE) | 0.8163 ± 0.0093 | 0.8426 ± 0.0058 | 0.5298 ± 0.0195 | 0.9517 ± 0.0159 | 0.6803 ± 0.0122 | 0.8204 ± 0.0016 |

- Adding CodeBERT to the metrics MLP moved PR-AUC by −0.0014, while recall
  increased by 0.0045.
- Adding the GRU to the metrics and CodeBERT model improved PR-AUC by 0.0480
  and recall by 0.0324, with a precision decrease of 0.0139. Relative to the
  Phase 7 XGBoost baseline, the GRU variant gained 0.0748 PR-AUC.
- Adding GraphSAGE reduced PR-AUC by 0.0022 and recall by 0.0035. These
  differences are descriptive and small relative to the seed-to-seed spread.
  The sequential ablation leaves standalone GraphSAGE and metrics-plus-GRU
  configurations untested.

## Scope and limitations

The scores describe the source-resolved subset of five Apache projects.
They do not establish generalization to new projects, language distributions,
or the live Python PR workload. The benchmark evaluates commit-level labels.
The comparison also leaves end-to-end serving cost unmeasured. The live app
continues to use the pinned XGBoost artifact.

## Reproduce in Colab

1. Run the [Phase 6 Colab notebook](https://colab.research.google.com/drive/1jqyy7bztMFRn2KlE6LWnfMwvIEUDcoES)
   if these files are missing from `My Drive/BugRisk-Phase6`.
   - `processed.csv`
   - `sources/sources.parquet`
   - `embeddings/embeddings.npz`
   - `run_metadata.json`
   - `codebert_comparison.json`
2. Open [`phase7_colab.ipynb`](../../ml/notebooks/phase7_colab.ipynb) in Colab,
   select a hosted T4 GPU, and run all cells. The notebook checks out research
   revision [`b30cdee`](https://github.com/Sahilpatil009/BugRisk-AI/commit/b30cdeeb72e2495d83050625cf49e565e03bdc58),
   prepares the GRU and graph inputs, and stops before training if the split
   fingerprints differ. Exact cohort identity is enforced. Floating-point
   results can vary across Colab runtime and dependency versions.
3. Confirm the final cell verifies all five variants and prints the Drive output
   directory under `My Drive/BugRisk-Phase7/runs`. Disconnect and delete the
   Colab runtime.

The full metrics JSON is a byte-for-byte copy of the original Colab
`ablation.json`. Its SHA-256 is
`8b90e0c9be43433b7f4d21e17b40efe657aed21d00bbf3393c2565b33fb288d6`.
It contains all 15 per-seed results, decision thresholds, confusion matrices,
and input checksums. Its `phase6_split_counts` matches the checked-in split
fingerprints. The original research checkpoint is in `My Drive/BugRisk-Phase7`.
The original Colab runtime skipped MLflow logging because MLflow was absent.
