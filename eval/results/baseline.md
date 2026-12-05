# P3 baseline: raw Whisper vs. current Echo

No live participant: the 3 TORGO speakers kept out of the prior (M02, M05, M03) are simulated
users. Labels: `python eval/torgo_labels.py <TORGO root> --out <TORGO root>/labels.json`
(20 setup + 60 held-out per speaker, fixed seed; kept local, TORGO is academic-use only).
Run: `python eval/baseline.py --labels <TORGO root>/labels.json --clips-dir <TORGO root>`
with NOISE_CLEANUP=off, RERANKER=off, LEARN_ON_FIX=off. 0 failed clips.
Earlier runs today were partial or hit Groq's rate limit and are not used.

## Baseline 2026-12-05 21:45 UTC
raw = `raw-default`; Echo = `echo-claude-sonnet-5-5-noise_off-reranker_off`. Meaning kept = key information in the output; failed/cancelled count as not kept. Preliminary, small sample.

| user | clips | raw kept | Echo kept | fixed | broke | raw WER | Echo WER |
|---|---|---|---|---|---|---|---|
| M02 | 60 | 13/60 | 15/60 | 7 of 47 | 5 of 13 | 0.64 | 0.67 |
| M05 | 60 | 18/60 | 19/60 | 4 of 42 | 3 of 18 | 0.51 | 0.50 |
| M03 | 60 | 53/60 | 52/60 | 3 of 7 | 4 of 53 | 0.05 | 0.08 |
| total | 180 | 84/180 | 86/180 | 14 of 96 | 12 of 84 | 0.40 | 0.41 |

Slide line: fixed 14 of 96 wrong sentences, broke 12 of 84 right ones (Echo vs. raw Whisper, 180 held-out clips).
