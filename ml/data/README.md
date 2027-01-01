# ApacheJIT data

The `research` DVC remote is backed by the [BugRisk-DVC Google Drive folder](https://drive.google.com/drive/folders/17sx3e3zJOi2ceI1IPFAcPl4f_k1KpeGI).
Use a Google account with access to the folder. On first use, DVC prompts for
Google authorization. Keep credentials in local DVC configuration or your
credential store.

From a clean checkout, install the Drive backend and restore the four outputs
pinned in `dvc.lock`:

```sh
python -m pip install 'dvc[gdrive]==3.67.1'
dvc pull -r research acquire preprocess train
dvc status acquire preprocess train
```

This restores the raw and processed ApacheJIT CSVs and the baseline training
model and metrics under `ml/artifacts`. Use `dvc.lock` to verify their checksums.
The baseline training model is a research artifact. The production build pins a
separate release asset and checksum in [the backend Dockerfile](../../backend/Dockerfile).

If Google blocks the default DVC OAuth client, download the `files` folder
from the Drive link above and extract it into a local mirror. The mirror root
must contain `files/md5/`. Override the remote in the ignored local config
and rerun the pull:

```sh
dvc remote modify --local research url /path/to/mirror
dvc pull -r research acquire preprocess train
dvc status acquire preprocess train
```

To regenerate the baseline instead, install the backend ML dependencies and run
`dvc repro train`. The acquisition stage downloads ApacheJIT from Zenodo. The
preprocessing stage maps ApacheJIT fields into BugRisk AI's feature schema.
The [Phase 7 report](../../docs/research/phase7-ablation.md) documents the separate
Colab workflow and its cached Phase 6 inputs.

