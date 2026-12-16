"""The prompt-eval gate (scripts/check_prompt_evals.py, CI) passes on the
merged tree and names every pack it judged — one per LLM call point
(extract, draft, classify, tender_extract, tender_draft). Pure file scan."""

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_gate_passes_and_lists_every_pack():
    run = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_prompt_evals.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=ROOT)
    assert run.returncode == 0, run.stdout + run.stderr
    packs = sorted("/".join(p.relative_to(ROOT / "prompts")
                            .with_suffix("").parts)
                   for p in (ROOT / "prompts").rglob("v*.md"))
    assert {"extract/kimi-k3/v4", "draft/kimi-k3/v1", "classify/kimi-k3/v1",
            "tender_extract/kimi-k3/v3", "tender_draft/kimi-k3/v1"} <= set(
        packs)
    for key in packs:
        assert f"  {key}:" in run.stdout, key


def _gate_on(tmp_path, entries):
    """The gate script run over a temporary tree: one pack per entry."""
    import json
    import shutil
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "check_prompt_evals.py",
                tmp_path / "scripts")
    (tmp_path / "evals").mkdir()
    (tmp_path / "evals" / "scores.json").write_text(json.dumps(entries))
    for key in entries:
        pack = (tmp_path / "prompts" / key).with_suffix(".md")
        pack.parent.mkdir(parents=True, exist_ok=True)
        pack.write_text("pack")
    return subprocess.run(
        [sys.executable, str(tmp_path / "scripts" / "check_prompt_evals.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=tmp_path)


def test_gate_accepts_only_live_or_grandfathered_entries(tmp_path):
    """A pack scored only by a predictions-file replay never faced the
    model — the gold labels dumped to JSON pass it at 100%. It fails the
    gate exactly like a --replay golden self-test."""
    run = _gate_on(tmp_path, {
        "extract/m/v1": {"mode": "live", "overall": 1.0},
        "extract/m/v2": {"overall": 1.0},                    # grandfathered
        "extract/m/v3": {"mode": "replay", "overall": 1.0},
        "extract/m/v4": {"mode": "self-test", "overall": 1.0},
    })
    assert run.returncode == 1, run.stdout
    assert "extract/m/v3: only a 'replay' run" in run.stdout
    assert "extract/m/v4: only a 'self-test' run" in run.stdout
    assert "extract/m/v1" not in run.stdout
    assert "extract/m/v2" not in run.stdout
