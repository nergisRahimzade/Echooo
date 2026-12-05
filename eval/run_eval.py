"""L8 Learning test (Nergis): replay held-out clips with fixes from labels.json, learning off vs. on.

Does learning help? Replay each user's test clips in session order, as the live app would see
them, with the same code (L4 phrase-bank guesses, L5 reranker, L7 lessons):

  start    phrase bank = the setup clips' texts; error counts = seeded from the setup clips (L3)
  per clip guesses + reranker -> where the right sentence ranks; Echo's pick = the top guess
           then apply the fix from the label (the user confirms the true text):
             the true text joins the phrase bank (always, as in the live app)
             learning ON only: its Whisper guesses are aligned with it and added to the counts

Reported for learning OFF and ON:
  repeat-error rate = earlier-fixed words wrong again / earlier-fixed words seen again
  rank of the right sentence (first, top 5, missing, mean rank, MRR), and meaning kept when the
  labels give key information
  each split into REPEATED sentences (said before: setup or an earlier clip) and NEW ones.

Users:
  participant  labels.json: split "setup" (about 20) and the held-out rest, in labels order
               (or by an "order" field). Cached Whisper output: --setup-cache / --heldout-cache.
  TORGO        the 3 test speakers kept out of the prior (M02, M05, M03), from the P5 cache
               eval/cache/torgo/<speaker>/<clip>.json: the first 20 verbal clips are setup.
               Run with the TORGO prior and without it (--prior both).

Offline and free: only cached Whisper output is read (fill it with eval/phrase_bank_recall.py or
eval/cache_torgo.py), and Claude is not called, so "Echo's pick" here is the reranker's top guess.
The fixes are simulated from the labels; say so wherever the numbers are shown.
No weight or threshold is tuned here: the weights are the ones L5 chose on setup clips.

Usage (from the repo root):
    python eval/run_eval.py [--labels eval/labels.json] [--torgo] [--prior torgo|none|both]
Writes eval/results/learning_test.json and appends the tables to eval/results/learning_log.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_DIR = EVAL_DIR.parent
sys.path.insert(0, str(REPO_DIR / "backend"))
sys.path.insert(0, str(EVAL_DIR))

import metrics  # noqa: E402
import prior_torgo  # noqa: E402

from app.services import confusion  # noqa: E402
from app.services.confusion import ConfusionModel  # noqa: E402
from app.services.learn_on_fix import lesson  # noqa: E402
from app.services.rerank import TOP_K, build_guesses, features_for, load_weights, order  # noqa: E402
from app.text import normalize  # noqa: E402

DEFAULT_LABELS = EVAL_DIR / "labels.json"
DEFAULT_SETUP_CACHE = EVAL_DIR / "cache" / "setup"
DEFAULT_HELDOUT_CACHE = EVAL_DIR / "cache" / "heldout"
DEFAULT_OUT = EVAL_DIR / "results" / "learning_test.json"
DEFAULT_LOG = EVAL_DIR / "results" / "learning_log.md"
TORGO_SETUP = 20  # TORGO: first 20 verbal clips of each test speaker act as enrollment
HELDOUT_SPLITS = {"heldout", "held-out", "held_out", "test"}


@dataclass
class Clip:
    name: str
    truth: str
    whisper: list  # strings or {"text", "readings"}
    sound: list = field(default_factory=list)  # [{"text", "score"}], when cached
    key: str | list | None = None

    @property
    def whisper_texts(self) -> list[str]:
        return [w["text"] if isinstance(w, dict) else w for w in self.whisper if (w["text"] if isinstance(w, dict) else w)]


@dataclass
class SimUser:
    name: str
    lang: str
    setup: list[Clip]
    test: list[Clip]
    missing: int = 0  # labelled clips without cached Whisper output


# --- Loading users ---------------------------------------------------------------------------------

def _entries(labels: list | dict) -> list[dict]:
    entries = labels if isinstance(labels, list) else [{"clip": k, **v} for k, v in labels.items()]
    if any("order" in e for e in entries):
        entries = sorted(entries, key=lambda e: e.get("order", float("inf")))  # stable: ties keep file order
    return entries


def _read(cache_dir: Path, clip: str) -> dict | None:
    path = cache_dir / f"{Path(clip).stem}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def participant(labels: list | dict, setup_cache: Path, heldout_cache: Path, lang: str = "en") -> SimUser:
    setup, test, missing = [], [], 0
    for e in _entries(labels):
        split = str(e.get("split", "")).strip().lower()
        clip, text = e.get("clip") or e.get("file"), e.get("text") or e.get("true_text")
        if not clip or not text or (split != "setup" and split not in HELDOUT_SPLITS):
            continue
        record = _read(setup_cache if split == "setup" else heldout_cache, clip)
        if record is None:
            missing += 1
            continue
        c = Clip(clip, text, record.get("candidates", []), record.get("sound_matches", []), e.get("key") or e.get("key_info"))
        (setup if split == "setup" else test).append(c)
    return SimUser("participant", lang, setup, test, missing)


def torgo_users(cache_dir: Path, speakers=prior_torgo.TEST_SPEAKERS, n_setup: int = TORGO_SETUP) -> list[SimUser]:
    if set(speakers) & set(prior_torgo.PRIOR_SPEAKERS):
        raise ValueError("TORGO prior speakers cannot be test users")
    users = []
    for spk in speakers:
        clips = [Clip(f"{s}/{c}", prompt, texts) for s, c, prompt, texts in prior_torgo.iter_cache(cache_dir, [spk])]
        if clips:
            users.append(SimUser(f"TORGO {spk}", "en", clips[:n_setup], clips[n_setup:]))
    return users


# --- The replay --------------------------------------------------------------------------------------

def _nested(counts: Counter) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for (p, q), n in counts.items():
        if n > 0:
            out.setdefault(p, {})[q] = n
    return out


def replay(user: SimUser, learning: bool, prior, weights, k: int = TOP_K) -> dict:
    """One pass over the user's test clips. Returns per-clip rows and summaries."""
    bank: dict[str, float] = {}
    said: set[str] = set()
    counts: Counter = Counter()
    for c in user.setup:  # setup: enrollment phrases + L3 seed, the same for OFF and ON
        bank[c.truth] = bank.get(c.truth, 0.0) + 1.0
        said.add(normalize(c.truth))
        counts.update(lesson(c.truth, c.whisper_texts, user.lang))

    fixed: set[str] = set()
    rows = []
    for c in user.test:
        model = ConfusionModel(_nested(counts), prior)
        truth_key = normalize(c.truth)
        guesses = build_guesses(c.whisper, bank, model, user.lang, c.sound)
        feats = features_for(guesses, model, bank, user.lang)
        ranked = [guesses[i] for i in order(feats, weights)]
        keys = [g.key for g in ranked]
        rank = keys.index(truth_key) + 1 if truth_key in keys else None
        pick = ranked[0].text if ranked else ""

        words = metrics.tokens(c.truth)
        wrong = metrics.wrong_positions(c.truth, pick)
        seen_again = [i for i, w in enumerate(words) if w in fixed]
        rows.append({
            "clip": c.name,
            "tag": "repeated" if truth_key in said else "new",
            "rank": rank,
            "pick_right": rank == 1,
            "fixed_words_seen": len(seen_again),
            "fixed_words_wrong": sum(1 for i in seen_again if i in wrong),
            "key_info_kept": metrics.key_info_kept(pick, c.key),
            "wer": round(metrics.wer(c.truth, pick), 4),
        })
        # The fix from the label: the user confirms the true text.
        fixed |= {words[i] for i in wrong}
        bank[c.truth] = bank.get(c.truth, 0.0) + 1.0
        said.add(truth_key)
        if learning:
            counts.update(lesson(c.truth, c.whisper_texts, user.lang))

    return {"learning": "on" if learning else "off", "rows": rows, **{tag: summarize(rows, tag, k) for tag in ("all", "repeated", "new")}}


def summarize(rows: list[dict], tag: str, k: int = TOP_K) -> dict:
    rs = [r for r in rows if tag == "all" or r["tag"] == tag]
    seen = sum(r["fixed_words_seen"] for r in rs)
    wrong = sum(r["fixed_words_wrong"] for r in rs)
    kept = [r["key_info_kept"] for r in rs]
    return {
        **metrics.rank_summary([r["rank"] for r in rs], k),
        "fixed_words_seen": seen,
        "fixed_words_wrong": wrong,
        "repeat_error_rate": metrics.rate(wrong, seen),
        "meaning_kept": metrics.meaning_kept(kept, len(rs)) if any(x is not None for x in kept) else None,
    }


def compare(user: SimUser, prior, prior_name: str, weights) -> dict:
    off = replay(user, False, prior, weights)
    on = replay(user, True, prior, weights)
    return {
        "user": user.name,
        "prior": prior_name,
        "setup_clips": len(user.setup),
        "test_clips": len(user.test),
        "missing": user.missing,
        "off": off,
        "on": on,
        "verdict": metrics.w1_verdict(on["all"]["first"], off["all"]["first"]),
    }


# --- Report ----------------------------------------------------------------------------------------

def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def table(result: dict) -> str:
    head = (f"### {result['user']} (prior: {result['prior']}; setup {result['setup_clips']}, test {result['test_clips']}"
            + (f", no cached Whisper output: {result['missing']}" if result["missing"] else "") + ")")
    lines = [head, "", "| Sentences | Learning | Right sentence first | In top 5 | Not in the list | Mean rank | Repeat-error rate | Meaning kept |",
             "|---|---|---|---|---|---|---|---|"]
    for tag in ("all", "repeated", "new"):
        for mode in ("off", "on"):
            s = result[mode][tag]
            lines.append(
                f"| {tag} ({s['clips']}) | {mode.upper()} | {s['first']} | {s[f'top{TOP_K}']} | {s['missing']} | "
                f"{s['mean_rank'] if s['mean_rank'] is not None else 'n/a'} | "
                f"{_pct(s['repeat_error_rate'])} ({s['fixed_words_wrong']}/{s['fixed_words_seen']}) | {_pct(s['meaning_kept'])} |"
            )
    lines += ["", f"W1 (LEARN_ON_FIX): {result['verdict']}", ""]
    return "\n".join(lines)


def report(results: list[dict]) -> str:
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    out = [f"## Learning test (L8), {stamp}", "",
           "Preliminary. Simulated fixes from labels.json; Echo's pick = the reranker's top guess (no Claude call); "
           "weights from L5 (setup clips only). TORGO rows are a backup check.", ""]
    out += [table(r) for r in results]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="L8: replay held-out clips with learning off vs. on.")
    ap.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    ap.add_argument("--setup-cache", type=Path, default=DEFAULT_SETUP_CACHE)
    ap.add_argument("--heldout-cache", type=Path, default=DEFAULT_HELDOUT_CACHE)
    ap.add_argument("--lang", default="en")
    ap.add_argument("--torgo", action="store_true", help="also run the 3 TORGO test speakers")
    ap.add_argument("--torgo-cache", type=Path, default=prior_torgo.DEFAULT_CACHE_DIR)
    ap.add_argument("--prior", choices=["torgo", "none", "both"], default="both")
    ap.add_argument("--prior-file", type=Path, default=confusion.DEFAULT_PRIOR_PATH)
    ap.add_argument("--weights", type=Path, help="default: data/reranker_weights.json (L5), else all 1")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--log", type=Path, default=DEFAULT_LOG)
    args = ap.parse_args(argv)

    users = []
    if args.labels.exists():
        users.append(participant(json.loads(args.labels.read_text(encoding="utf-8")), args.setup_cache, args.heldout_cache, args.lang))
    else:
        print(f"No {args.labels}: skipping the participant.")
    if args.torgo:
        users += torgo_users(args.torgo_cache)
    users = [u for u in users if u.test]
    if not users:
        print("Nothing to replay: no test clips with cached Whisper output.")
        return 1

    weights = load_weights(args.weights)
    priors = ["torgo", "none"] if args.prior == "both" else [args.prior]
    results = [compare(u, confusion.load_prior(args.prior_file, mode=p), p, weights) for u in users for p in priors]

    text = report(results)
    print(text)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"created_at": datetime.now(UTC).isoformat(timespec="seconds"), "weights": list(weights), "results": results}, indent=1), encoding="utf-8")
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open("a", encoding="utf-8") as f:
        f.write(text + "\n")
    print(f"Saved {args.out} and appended to {args.log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
