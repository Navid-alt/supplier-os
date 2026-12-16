"""CI gate: no prompt pack ships without an eval score.

Convention (from Session 1): prompt packs live at
    prompts/<task>/<model>/v<N>.md
and evals/scores.json maps "task/model/vN" -> {"eval_run": "...", ...}.

A prompt file with no matching scores entry fails CI. Empty prompts/
directory (foundation state) passes — the gate exists BEFORE the first
prompt does, which is the whole point.
"""

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROMPTS = ROOT / "prompts"
SCORES = ROOT / "evals" / "scores.json"

packs = sorted(
    p for p in PROMPTS.rglob("v*.md") if p.is_file()
)
if not packs:
    print("prompt-eval gate: no prompt packs yet — pass")
    sys.exit(0)

scores = {}
if SCORES.exists():
    scores = json.loads(SCORES.read_text())

missing = []
not_live = []
for p in packs:
    key = "/".join(p.relative_to(PROMPTS).with_suffix("").parts)
    entry = scores.get(key)
    if entry is None:
        missing.append(key)
        continue
    # Only a LIVE run faced the model. A "--replay golden" self-test
    # synthesizes its predictions FROM the gold labels; a "--replay
    # <file>" run grades whatever the file holds (the gold labels dumped
    # to JSON pass it at 100%). Letting either satisfy the gate meant a
    # pack could ship having never once faced the model, which is the
    # whole point of eval-first. Entries written before the mode was
    # recorded carry no "mode" key and are grandfathered — those packs
    # were qualified live before the mode existed.
    mode = entry.get("mode")
    if mode is not None and mode != "live":
        not_live.append((key, mode))

if missing or not_live:
    print("prompt-eval gate: FAIL")
    for m in missing:
        print(f"  - {m}: no eval run")
    for m, mode in not_live:
        print(f"  - {m}: only a '{mode}' run, never scored live against "
              f"the model")
    sys.exit(1)

print(f"prompt-eval gate: {len(packs)} pack(s), all scored — pass")
for p in packs:
    key = "/".join(p.relative_to(PROMPTS).with_suffix("").parts)
    entry = scores[key]
    print(f"  {key}: {entry.get('mode') or 'live (grandfathered)'}"
          f", overall {entry.get('overall')}")
sys.exit(0)
