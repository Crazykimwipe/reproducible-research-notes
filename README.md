# Reproducible research notes

## Matrix multiplication

- [A 57-addition lower bound for a catalogue of 62,029 formulas](rank23-catalogue/paper.pdf). The bound covers the specified catalogue and its basis transformations. Run `python rank23-catalogue/verify-rank23.pyz` for the included checks. For the catalogue run, pass `--archive FILE` with the [pinned upstream tarball](https://github.com/dronperminov/rank23_3x3_dataset/archive/500c2942cf213d8506a9be76118d3c8d06ba5c05.tar.gz).
- [Five characteristic-two components for 47-product 4×4 matrix multiplication](rank47-components/paper.pdf). The obstruction applies at the five named binary representatives. Run `python rank47-components/verify-rank47.pyz` to replay the certificates.

## Software experiments

- [Changed-line coverage](changed-line-coverage/diff_gate.py). On a replay of Haliax PR 180, changing Git diff context from 0 to 3 changes the measured coverage from 15/19 to 16/20. The 80% threshold was imposed in the experiment. To reproduce, run [prepare.py](changed-line-coverage/corpus/haliax-180/prepare.py) and then [replay.py](changed-line-coverage/corpus/haliax-180/replay.py) with Python. [Recorded results](changed-line-coverage/corpus/haliax-180/observed.json).
- [Comparing candidate patches](patch-comparison/contrast.py). Given pass/fail labels and Git revisions for the same task, identify identical trees or pairs differing by one line in one regular file. Run `python patch-comparison/contrast.py --repo . --pass-ref A --fail-ref B` with local revisions. A one-line difference is a candidate for a behavioral test.

The two manuscripts are research drafts. The software entries are research tools.
