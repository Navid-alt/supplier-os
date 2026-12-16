"""Company profile for the go/no-go engine (T4e) — deployment config,
not schema: config/company_profile.json (gitignored, single-tenant),
example committed. An ABSENT or empty profile is legal and produces
honest 'unknown' verdicts — the engine never fills a blank with a
guess.

DEMO SCOPE: the fictional demo company (config/company_profile.demo.json)
applies ONLY to procedures `python -m scripts.demo tender` marked with a
demo_scope event — never as the box's profile. The demo used to copy it
to config/company_profile.json, and on a box that also runs the real
radar every real procedure's verdict (and an X84 bidder block) was then
computed from DEMO facts. Such a copy (same facts) is ignored."""

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select

PROFILE_PATH = Path("config/company_profile.json")
DEMO_PROFILE_PATH = (Path(__file__).resolve().parents[2] / "config"
                     / "company_profile.demo.json")
DEMO_SCOPE_EVENT = "demo_scope"

_FIELDS = ("company_name", "street", "pcode", "city", "country",
           "founded_year",
           "annual_revenue_eur", "employees", "certs",
           "haftpflicht_deckung_eur", "pq_registers", "qes_available",
           "russia_declaration_clean", "manufacturer_certs")


def load_profile(path: Path | None = None) -> dict[str, Any]:
    target = path or PROFILE_PATH
    profile: dict[str, Any] = {field: None for field in _FIELDS}
    profile["certs"] = []
    profile["pq_registers"] = []
    profile["manufacturer_certs"] = {}
    if not target.exists():
        return profile
    if target.resolve() != DEMO_PROFILE_PATH and is_demo_profile_copy(
            target):
        return profile        # the old demo's copy is no company's data
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return profile
    for field in _FIELDS:
        if field in data and data[field] is not None:
            profile[field] = data[field]
    return profile


def _facts(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    return {k: v for k, v in data.items() if not str(k).startswith("_")}


def is_demo_profile_copy(path: Path) -> bool:
    """The demo company's facts (comments aside) — what the old demo
    copied into the box's profile."""
    facts = _facts(path)
    return facts is not None and facts == _facts(DEMO_PROFILE_PATH)


def demo_profile() -> dict:
    profile = load_profile(DEMO_PROFILE_PATH)
    profile["demo"] = True
    return profile


def is_demo_procedure(session, procedure) -> bool:
    """Marked by scripts.demo tender (append-only tender_event)."""
    from app.models import TenderEvent
    if procedure is None or getattr(procedure, "id", None) is None:
        return False
    return session.execute(select(TenderEvent.id).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == DEMO_SCOPE_EVENT).limit(1)).first() is not None


def profile_for(session, procedure, profile: dict | None) -> dict:
    """The profile a procedure is judged against: the demo company for a
    demo-scoped procedure, the box's own (given) profile for every other
    one — a demo profile handed in never reaches a real procedure."""
    if is_demo_procedure(session, procedure):
        return demo_profile()
    if profile is None or profile.get("demo"):
        return load_profile()
    return profile


def profile_filled(profile: dict) -> bool:
    return any(profile.get(f) not in (None, [], {})
               for f in _FIELDS if f != "country")
