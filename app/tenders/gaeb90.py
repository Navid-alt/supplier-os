"""GAEB 90 (legacy .d81/.d83) parser — the fixed-line format municipal
supply LVs still ship in. Byte-verified against real files (2026-08-03
probe): every line nominally 80 chars — cols 1-2 Satzart, cols 3-74
payload, cols 75-80 sequential line number; encoding cp850 (0x81=ü,
0xFC=³); terminators LF or CRLF in the wild.

Records used here (1-based columns):
  21  position: OZ 3-11 (space-padded per the ZA00 mask — inner spaces
      are structure, collapsed to dots for display), POSART 12-14,
      col 22 'X' = QUANTITY OPEN (flag, never zero), Menge 24-34
      (11 digits, implied 3 decimals), Einheit 35-38
  25  Kurztext, cols 3-72; multiple lines join with a space
  26  Langtext, text cols 6-60 (the historic 55-char wrap); repeated
      lines join with a space
  31/33/99  group/Los/file end — close the open position

Everything else (T-blocks, prices, groups, vendor records) is skipped;
a real converter-produced file may omit the 99 end record entirely.
"""

import re
from decimal import Decimal, InvalidOperation

# German-letter byte frequencies decide the codepage: cp850 defines all
# 256 bytes, so a hard-coded cp850 decode of a cp1252 or UTF-8 file can
# NEVER fail — it silently turns every umlaut into mojibake and the
# harvest loses each umlaut-bearing dictionary term (Rückschlagklappe,
# Gehäuse, ...). The GAEB ecosystem itself moved to declared ANSI with
# GAEB 2000; 90-format files in the wild carry all three encodings.
_CP850_GERMAN = frozenset({0x81, 0x84, 0x94, 0x8E, 0x99, 0x9A, 0xE1})
_CP1252_GERMAN = frozenset({0xE4, 0xF6, 0xFC, 0xDF, 0xC4, 0xD6, 0xDC})


def _decode(payload: bytes) -> list[str]:
    high = [b for b in payload if b >= 0x80]
    if high:
        try:
            text = payload.decode("utf-8")     # strict: only real UTF-8
        except UnicodeDecodeError:
            cp850_votes = sum(b in _CP850_GERMAN for b in high)
            cp1252_votes = sum(b in _CP1252_GERMAN for b in high)
            codec = "cp1252" if cp1252_votes > cp850_votes else "cp850"
            text = payload.decode(codec, errors="replace")
    else:
        text = payload.decode("ascii", errors="replace")
    # CR-only terminators exist in the wild (classic Mac transfer
    # artifacts); leaving them uncut merged the whole file into one
    # 'line' that silently parsed as almost nothing
    return [line for line in
            text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            if line.strip()]


def _oz(raw: str) -> str | None:
    stripped = raw.strip()
    if not stripped:
        return None
    return re.sub(r"\s+", ".", stripped)


def parse_gaeb90(payload: bytes) -> list[dict]:
    positions: list[dict] = []
    current: dict | None = None

    def close():
        nonlocal current
        if current is not None:
            current["short_text"] = " ".join(current.pop("short", [])) \
                or None
            current["long_text"] = " ".join(current.pop("long", [])) or None
            positions.append(current)
            current = None

    for line in _decode(payload):
        record = line[0:2]
        if record == "21":
            close()
            quantity = None
            quantity_open = len(line) > 21 and line[21] == "X"
            raw_qty = line[23:34].strip() if len(line) > 23 else ""
            if not quantity_open and raw_qty.isdigit():
                try:
                    quantity = Decimal(raw_qty) / 1000
                except InvalidOperation:
                    quantity = None
            # POSART cols 12-14 (spec: NNN normal, ANN Alternativ-,
            # NEN/NMN Bedarfs-, GNN Grund-, NNL Leitposition): the file
            # explicitly declares non-firm demand — dropping the field
            # made every Alternativ-/Eventualposition read as ordered
            # quantity
            posart = line[11:14].strip() if len(line) > 11 else ""
            pos_kind = None
            if posart and posart != "NNN":
                pos_kind = {
                    "ANN": "Alternativposition",
                    "NEN": "Bedarfsposition",
                    "NMN": "Bedarfsposition",
                    "GNN": "Grundposition",
                    "NNL": "Leitposition",
                }.get(posart, f"Positionsart {posart}")
            current = {
                "rn": _oz(line[2:11]),
                "quantity": quantity,
                "unit": line[34:38].strip() or None if len(line) > 34
                else None,
                "quantity_open": quantity_open,
                "pos_kind": pos_kind,
                "short": [], "long": [],
            }
        elif record == "25" and current is not None:
            text = line[2:72].strip()
            if text:
                current["short"].append(text)
        elif record == "26" and current is not None:
            text = line[5:60].strip()
            if text:
                current["long"].append(text)
        elif record in ("10", "11", "12", "20", "24", "31", "33", "99"):
            # group/Los boundaries, Hinweistext (20) and sub-description
            # (24) all END the open position — otherwise their 25/26 text
            # lines bleed into the previous position (measured on a real
            # sanitary LV: a group Hinweistext 'Rohrleitungen grundiert'
            # landed inside the preceding valve position)
            unterbeschreibung = record == "24"
            close()
            if unterbeschreibung and positions:
                # the 24-block (own Menge/Einheit/texts) belongs to the
                # position it follows; we do not model sub-positions —
                # but dropping it SILENTLY hid scope the position
                # carries, so the position at least says so
                positions[-1]["has_unterbeschreibung"] = True
    close()
    return positions
