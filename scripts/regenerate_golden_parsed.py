"""Regenerate golden parsed.txt files from the REAL parsers (ratified
2026-07-20): the extraction eval must consume text the pipeline actually
produces, not a hand-written simulation. Reviewers inspect the diff.

Only cases whose artifact exists AND has a real parser are regenerated;
the scan/photo simulations stay until real artifacts
arrive. Run inside the api container (Tesseract present):

    docker compose exec api python -m scripts.regenerate_golden_parsed
"""

import pathlib

from app.parsing import parse_attachment

CASES = pathlib.Path(__file__).resolve().parent.parent / "evals" / "golden_cases"

ARTIFACTS = {
    "excel_hostile_grid": ("input.xlsx", ""),
    "excel_hostile_footnotes": ("input.xlsx", ""),
    "pdf_native_bestellung": ("input.pdf", "application/pdf"),
    # pdf_scan_fax / photo_baustelle: real artifacts pending — once
    # input.pdf / input.jpg exist, add them here and regenerate.
}

if __name__ == "__main__":
    for case, (fname, mime) in ARTIFACTS.items():
        path = CASES / case / fname
        if not path.exists():
            print(f"{case}: {fname} missing — skipped")
            continue
        result = parse_attachment(fname, mime, path.read_bytes())
        if result.status != "parsed":
            raise SystemExit(f"{case}: parser returned {result.status} "
                             f"({result.error})")
        (CASES / case / "parsed.txt").write_text(result.text + "\n",
                                                 encoding="utf-8")
        print(f"{case}: parsed.txt regenerated via {result.parser} "
              f"({len(result.text)} chars)")
