"""P3 with public data (Hayley): build labels.json from TORGO's 3 test speakers.

There is no live participant: TORGO's held-out speakers act as simulated users, as in the
plan's TORGO backup check. The speakers come from eval/prior_torgo.py TEST_SPEAKERS
(M02, M05, M03), which the starting error counts never see.

For each speaker:
  * every prompt with a head-mic recording is a candidate clip;
  * dropped: "xxx" (unusable), non-verbal tasks in [brackets], picture descriptions
    (input/images/*.jpg: no fixed text); "tear [as in ...]" keeps the word "tear";
  * SETUP_PER_SPEAKER random clips (fixed seed) become setup (enrollment, phrase bank,
    error-count seeding, weight tuning); from the rest, up to --heldout-sentences sentences
    and --heldout-words single words become held-out (all, if fewer);
  * each held-out row is tagged seen_text=True if the same text is in that speaker's setup
    clips (the plan reports seen and unseen text separately).

Clip paths are relative to the TORGO root, e.g. "M02/Session1/wav_headMic/0001.wav", so
scripts.confusion_counts works with --clips-dir <TORGO root>. "public" is false for every
clip: TORGO's terms (free for academic, non-profit use) say nothing about public playback.

Usage:
    python eval/torgo_labels.py ~/Desktop/torgo --out ~/Desktop/torgo/labels.json
Also writes labels_<speaker>.json next to --out (one simulated user each).
Python 3.9+, standard library only.
"""
import argparse
import json
import random
import re
from pathlib import Path

TEST_SPEAKERS = ("M02", "M05", "M03")  # keep in step with eval/prior_torgo.py
SETUP_PER_SPEAKER = 20
SEED = 20261205
MICS = ("wav_headMic", "wav_arrayMic")


def clean_prompt(raw: str):
    """The text the speaker was asked to say, or None for unusable / non-verbal prompts."""
    text = " ".join(raw.split())
    if not text or text.lower() == "xxx" or "xxx" in text.lower().split():
        return None
    if text.startswith("[") or "/" in text or text.lower().endswith(".jpg"):
        return None
    text = re.sub(r"\s*\[.*?\]\s*", " ", text).strip()  # 'tear [as in "..."]' -> 'tear'
    return text or None


def find_clips(root: Path, speaker: str):
    rows = []
    for session in sorted((root / speaker).glob("Session*")):
        for prompt in sorted((session / "prompts").glob("*.txt")):
            text = clean_prompt(prompt.read_text(errors="replace"))
            if text is None:
                continue
            for mic in MICS:
                wav = session / mic / f"{prompt.stem}.wav"
                if wav.is_file():
                    rows.append({
                        "clip": wav.relative_to(root).as_posix(),
                        "text": text,
                        "key_info": text,
                        "split": "",
                        "public": False,
                        "public_scope": "",
                        "speaker": speaker,
                        "session": session.name,
                        "mic": mic,
                        "kind": "sentence" if len(text.split()) > 1 else "word",
                        "notes": "",
                    })
                    break
    return rows


def split_speaker(rows, heldout_sentences: int, heldout_words: int, rng: random.Random):
    order = rows[:]
    rng.shuffle(order)
    setup, rest = order[:SETUP_PER_SPEAKER], order[SETUP_PER_SPEAKER:]
    for r in setup:
        r["split"] = "setup"
    setup_texts = {r["text"].lower() for r in setup}
    sentences = [r for r in rest if r["kind"] == "sentence"][:heldout_sentences]
    words = [r for r in rest if r["kind"] == "word"][:heldout_words]
    for r in sentences + words:
        r["split"] = "heldout"
        r["seen_text"] = r["text"].lower() in setup_texts
    return setup + sentences + words


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build labels.json from TORGO's test speakers.")
    ap.add_argument("root", type=Path, help="TORGO folder holding M02/, M03/, M05/ ...")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--speakers", nargs="+", default=list(TEST_SPEAKERS))
    ap.add_argument("--heldout-sentences", type=int, default=40, help="per speaker (cost control)")
    ap.add_argument("--heldout-words", type=int, default=20, help="per speaker (cost control)")
    a = ap.parse_args(argv)

    root = a.root.expanduser().resolve()
    rng = random.Random(SEED)
    everything = []
    for spk in a.speakers:
        rows = find_clips(root, spk)
        if len(rows) <= SETUP_PER_SPEAKER:
            raise SystemExit(f"{spk}: only {len(rows)} usable clips under {root / spk}")
        chosen = split_speaker(rows, a.heldout_sentences, a.heldout_words, rng)
        out = a.out.with_name(f"labels_{spk}.json")
        out.write_text(json.dumps(chosen, indent=2, ensure_ascii=False) + "\n")
        held = [r for r in chosen if r["split"] == "heldout"]
        print(f"{spk}: {len(rows)} usable, {SETUP_PER_SPEAKER} setup, {len(held)} held-out "
              f"({sum(r['kind'] == 'sentence' for r in held)} sentences, "
              f"{sum(r['kind'] == 'word' for r in held)} words, "
              f"{sum(r['seen_text'] for r in held)} seen text) -> {out.name}")
        everything += chosen
    a.out.write_text(json.dumps(everything, indent=2, ensure_ascii=False) + "\n")
    print(f"All speakers: {len(everything)} rows -> {a.out}")


if __name__ == "__main__":
    main()
