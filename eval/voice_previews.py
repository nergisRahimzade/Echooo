"""P4 Choose the voice (Hayley + Backend): one round of ElevenLabs Voice Design previews.

The person who will use the voice (today: a consenting team member, said so on stage) writes
how they want to sound (20-1,000 characters). One round of previews reads a short paragraph they
approved (100-1,000 characters). They pick one or reject all; rejecting all is a valid result.

    python eval/voice_previews.py --description "A warm, calm adult voice ..." \\
                                  --text "Hello, I'm using Echo today. ..."
    open eval/results/voice_previews/

Writes preview_1.mp3, preview_2.mp3, ... and previews.json (the generated_voice_id of each).
Nothing is saved as a voice here. To keep the chosen one, the backend saves it to the demo user
(B2) with POST /voices/personal {voice_name, voice_description, generated_voice_id} and that
user's token; the command to send them is printed at the end.

Reads ELEVENLABS_API_KEY from backend/.env (or the environment). Standard library only.
Each run spends ElevenLabs credits: one round, as the plan says.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_DIR = EVAL_DIR.parent
OUT_DIR = EVAL_DIR / "results" / "voice_previews"
API = "https://api.elevenlabs.io/v1/text-to-voice/design"


def api_key() -> str:
    if os.environ.get("ELEVENLABS_API_KEY"):
        return os.environ["ELEVENLABS_API_KEY"].strip()
    for env in (REPO_DIR / "backend" / ".env", REPO_DIR / ".env"):
        if env.exists():
            for line in env.read_text().splitlines():
                if line.strip().startswith("ELEVENLABS_API_KEY="):
                    value = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if value:
                        return value
    raise SystemExit("ELEVENLABS_API_KEY is not set in backend/.env")


def check_lengths(description: str, text: str | None) -> None:
    if not 20 <= len(description) <= 1000:
        raise SystemExit(f"--description must be 20-1,000 characters (it is {len(description)})")
    if text is not None and not 100 <= len(text) <= 1000:
        raise SystemExit(f"--text must be 100-1,000 characters (it is {len(text)})")


def design(description: str, text: str | None, key: str) -> dict:
    body = {"voice_description": description}
    body.update({"text": text} if text else {"auto_generate_text": True})
    req = urllib.request.Request(API, data=json.dumps(body).encode(), method="POST", headers={
        "xi-api-key": key, "Content-Type": "application/json", "User-Agent": "echo-voice-previews/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise SystemExit(f"ElevenLabs refused ({e.code}): {e.read().decode(errors='replace')[:300]}") from None


def save_previews(result: dict, description: str, out_dir: Path) -> list[dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    for i, p in enumerate(result.get("previews", []), 1):
        f = out_dir / f"preview_{i}.mp3"
        f.write_bytes(base64.b64decode(p["audio_base_64"]))
        saved.append({"preview": i, "file": f.name, "generated_voice_id": p["generated_voice_id"],
                      "seconds": p.get("duration_secs")})
    (out_dir / "previews.json").write_text(json.dumps(
        {"voice_description": description, "text": result.get("text"), "previews": saved}, indent=2) + "\n")
    return saved


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="P4: one round of Voice Design previews")
    ap.add_argument("--description", required=True, help="how the voice should sound (20-1,000 characters)")
    ap.add_argument("--text", help="the paragraph the previews read, approved by the user (100-1,000 characters)")
    ap.add_argument("--out", default=str(OUT_DIR))
    a = ap.parse_args(argv)
    check_lengths(a.description, a.text)
    saved = save_previews(design(a.description, a.text, api_key()), a.description, Path(a.out))
    if not saved:
        raise SystemExit("ElevenLabs returned no previews")
    print(f"{len(saved)} previews in {a.out}:")
    for s in saved:
        print(f"  {s['file']}  generated_voice_id={s['generated_voice_id']}")
    print("\nListen, then pick one or reject all. To keep preview N, the backend runs (demo user's token):")
    print('  curl -X POST "$BACKEND/voices/personal" -H "Authorization: Bearer $TOKEN" '
          '-H "Content-Type: application/json" \\\n'
          f'       -d \'{{"voice_name": "Echo demo voice", "voice_description": {json.dumps(a.description)}, '
          '"generated_voice_id": "<id of preview N>"}\'')
    return 0


if __name__ == "__main__":
    sys.exit(main())
