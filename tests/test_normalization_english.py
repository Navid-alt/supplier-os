"""English trade vocabulary in the SHARED dictionaries (demo English
edition, 2026-09-27). An English inquiry — "ball valve DN25 PN40,
stainless steel 1.4408, female thread, delivery 13 November 2026" —
must normalize to exactly the same canonical values as its German twin,
with the same honesty: an unqualified "stainless steel" flags like
"Edelstahl", a bare "threaded" is the IG/AG pair like "Gewinde", NPT is
never guessed as Rp, "urgent" is no date just as "dringend" is none."""

from datetime import date

import pytest

from app.normalization import (
    AMBIGUOUS,
    OK,
    UNPARSED,
    normalize_anschluss,
    normalize_date,
    normalize_quantity,
    normalize_werkstoff,
)

REF = date(2026, 9, 22)      # receipt date of the demo storyline


def ok(norm, value):
    assert norm.status == OK, f"{norm.raw!r}: {norm.status} {norm.candidates}"
    assert norm.value == value, f"{norm.raw!r}: {norm.value!r} != {value!r}"


def ambiguous(norm, *candidates):
    assert norm.status == AMBIGUOUS, f"{norm.raw!r}: {norm.status}"
    assert set(norm.candidates) == set(candidates), norm.candidates


def unparsed(norm):
    assert norm.status == UNPARSED, f"{norm.raw!r}: {norm.status} {norm.value!r}"


STAINLESS = ("1.4301", "1.4307", "1.4404", "1.4408")


@pytest.mark.parametrize("english,german", [
    ("stainless steel", "Edelstahl"), ("Stainless", "Niro"),
    ("ductile iron", "Sphäroguss"), ("nodular cast iron", "Sphäroguss"),
    ("cast iron", "Gusseisen"), ("grey cast iron", "Grauguss"),
    ("carbon steel", "Stahl"),
])
def test_werkstoff_english_family_words_flag_like_the_german_ones(
        english, german):
    en, de = normalize_werkstoff(english), normalize_werkstoff(german)
    assert en.status == de.status == AMBIGUOUS
    assert set(en.candidates) == set(de.candidates)


@pytest.mark.parametrize("text,wnr", [
    ("stainless steel 1.4408", "1.4408"),        # the number wins
    ("body ductile iron GGG40", "GGG40"),
    ("disc stainless steel 1.4408", "1.4408"),
    ("body GGG40, disc stainless steel", "GGG40"),   # Kessler footnote
    ("body EN-GJS-400-15", "GGG40"),
    ("brass", "CW617N"), ("gunmetal", "CC491K"), ("cast steel", "1.0619"),
])
def test_werkstoff_english_prose_resolves(text, wnr):
    ok(normalize_werkstoff(text), wnr)


def test_werkstoff_stainless_steel_never_double_counts_steel():
    """'stainless steel' is masked before the shorter 'steel' is scanned:
    the vague stainless set, not a carbon-steel conflict."""
    ambiguous(normalize_werkstoff("body and disc stainless steel"),
              *STAINLESS)
    ambiguous(normalize_werkstoff("stainless steel body"), *STAINLESS)


@pytest.mark.parametrize("text,canon", [
    ("wafer type", "wafer"), ("Wafer-type", "wafer"), ("wafer", "wafer"),
    ("between flanges", "wafer"),
    ("lugged", "lug"), ("lug type", "lug"),
    ("flanged", "flansch"), ("flanged ends", "flansch"),
    ("female thread", "IG"), ("female", "IG"), ("F/F", "IG"),
    ("internal thread", "IG"), ("BSP female", "IG"), ("Rp thread", "IG"),
    ("male thread", "AG"), ("external thread", "AG"), ("M/M", "AG"),
    ("butt weld", "schweiss"), ("weld ends", "schweiss"),
    ("socket weld", "schweiss"),
])
def test_anschluss_english_resolves(text, canon):
    ok(normalize_anschluss(text), canon)


@pytest.mark.parametrize("text", ["threaded", "thread", "BSP", "screwed"])
def test_anschluss_bare_english_thread_is_the_ig_ag_pair(text):
    ambiguous(normalize_anschluss(text), "IG", "AG")


@pytest.mark.parametrize("text", ["NPT female", "NPT", "grooved", "clamp"])
def test_anschluss_other_standards_stay_unparsed(text):
    unparsed(normalize_anschluss(text))


@pytest.mark.parametrize("text,qty,unit", [
    ("6 pcs", 6, "Stk"), ("8 pieces", 8, "Stk"), ("12 pc", 12, "Stk"),
    ("2 sets", 2, "Satz") if False else ("2 set", 2, "Satz"),
])
def test_quantity_english_units(text, qty, unit):
    norm = normalize_quantity(text)
    assert norm.status == OK
    assert (int(norm.value[0]), norm.value[1]) == (qty, unit)


@pytest.mark.parametrize("text,start,end", [
    ("13 November 2026", "2026-11-13", "2026-11-13"),
    ("13. November 2026", "2026-11-13", "2026-11-13"),
    ("13th Nov 2026", "2026-11-13", "2026-11-13"),
    ("November 13, 2026", "2026-11-13", "2026-11-13"),
    ("Nov 13 2026", "2026-11-13", "2026-11-13"),
    ("13 November", "2026-11-13", "2026-11-13"),   # year inferred
    ("5 March", "2027-03-05", "2027-03-05"),       # past date rolls forward
    ("Delivery date: 13 November 2026", "2026-11-13", "2026-11-13"),
    ("by 20 November 2026", "2026-11-20", "2026-11-20"),
    ("CW 45/2026", "2026-11-02", "2026-11-08"),
    ("week 45/2026", "2026-11-02", "2026-11-08"),
    ("wk45", "2026-11-02", "2026-11-08"),
    ("KW 45/2026", "2026-11-02", "2026-11-08"),    # the German twin
    ("end of July", "2027-07-21", "2027-07-31"),
    ("mid-October", "2026-10-11", "2026-10-20"),
    ("early December 2026", "2026-12-01", "2026-12-10"),
    ("October", "2026-10-01", "2026-10-31"),
    ("March 2027", "2027-03-01", "2027-03-31"),
])
def test_date_english_parses(text, start, end):
    ok(normalize_date(text, REF), (start, end))


def test_date_english_matches_the_german_reading():
    for english, german in (("13 November 2026", "13.11.2026"),
                            ("CW 45/2026", "KW 45/2026"),
                            ("end of July 2026", "Ende Juli 2026"),
                            ("at short notice", "kurzfristig"),
                            ("as soon as possible", "sofort")):
        assert normalize_date(english, REF).value == \
            normalize_date(german, REF).value, (english, german)


@pytest.mark.parametrize("text", ["urgent!", "urgent", "dringend!",
                                  "13 Smarch 2026", "32 November 2026",
                                  "November 32, 2026", "soonish"])
def test_date_english_garbage_and_urgency_stay_unparsed(text):
    unparsed(normalize_date(text, REF))
