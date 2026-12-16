"""Drift guard: won is a terminal state (sent -> won can never be undone),
so every UI path that records it asks first. The OutcomePicker did; the
reply proposal's 'Bestätigen: Gewonnen' on the same page called the
outcome endpoint directly — a one-click, unguarded route to the terminal
edge. Pure file scan of ui/src, no DB."""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src"
# a call that records 'won': outcome(<id>, "won") or submit("won")
WON_CALL = re.compile(r"""(outcome\([^)]*|submit\()\s*["']won["']""")
BROWSER_DIALOG = re.compile(r"""(?<![.\w])(?:window\.)?(confirm|prompt|alert)\(""")


def won_sites():
    for path in sorted(UI.rglob("*.ts*")):
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if WON_CALL.search(line):
                yield path, i, lines


def _inside_confirm_dialog_on_confirm(lines: list[str], index: int) -> bool:
    """True when line `index` sits inside an unclosed <ConfirmDialog ...>
    JSX element under its onConfirm handler (never after a closed sibling)."""
    saw_on_confirm = False
    for j in range(index, -1, -1):
        line = lines[j]
        if "onConfirm=" in line:
            saw_on_confirm = True
        if "<ConfirmDialog" in line:
            return saw_on_confirm
        # A closed JSX element before finding <ConfirmDialog means this call is
        # outside any ConfirmDialog (e.g. after an unrelated sibling dialog).
        if j < index and "/>" in line:
            return False
    return False


def test_every_won_click_is_confirmed_first():
    sites = list(won_sites())
    # the scan must see the known entry points, or it guards nothing
    names = {path.name for path, _, _ in sites}
    assert {"OutcomePicker.tsx", "Review.tsx"} <= names, names
    unguarded = [
        f"{path.relative_to(ROOT)}:{i + 1}"
        for path, i, lines in sites
        if not _inside_confirm_dialog_on_confirm(lines, i)
    ]
    assert not unguarded, f"won recorded without a ConfirmDialog: {unguarded}"


def test_no_native_browser_dialogs_in_ui():
    """Confirmations and prompts must use ConfirmDialog, not browser popups."""
    i18n_dir = UI / "i18n"
    found = [
        f"{path.relative_to(ROOT)}:{i + 1}"
        for path in sorted(UI.rglob("*.ts*"))
        if path.parent != i18n_dir
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines())
        if BROWSER_DIALOG.search(line)
    ]
    assert not found, f"native browser dialogs found: {found}"
