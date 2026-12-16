"""Shared prompt-pack loading, immutability sync, and JSON schema gating.

All five LLM call points (extract, draft, classify, tender_extract,
tender_draft) store immutable markdown packs under prompts/<task>/<model>/
and validate fenced JSON answers against Pydantic models. Keeping that
plumbing in one module prevents divergence across tasks.
"""

import json
import pathlib
import re
from typing import TypeVar

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import PromptVersion

PROMPTS_DIR = pathlib.Path(__file__).resolve().parent.parent / "prompts"
_DEFAULT_PROMPTS_DIR = PROMPTS_DIR

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")
_FENCE_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)

_ModelT = TypeVar("_ModelT", bound=BaseModel)


def unfence(text: str) -> str:
    """Strip markdown ```json fences even when a reasoning model appends
    trailing prose after the closing fence. If a fenced block exists,
    its content is the answer; otherwise the stripped text is."""
    match = _FENCE_BLOCK_RE.search(text)
    if match:
        return match.group(1).strip()
    return _FENCE_RE.sub("", text.strip())


def fold_ws(text: str) -> str:
    """Collapse whitespace runs and casefold for verbatim-quote checks."""
    return " ".join(text.split()).casefold()


def load_pack(task: str, model: str, version: int,
              *, prompts_dir: pathlib.Path | None = None) -> str:
    root = (
        PROMPTS_DIR
        if prompts_dir is None or prompts_dir == _DEFAULT_PROMPTS_DIR
        else prompts_dir
    )
    path = root / task / model / f"v{version}.md"
    if not path.exists():
        raise FileNotFoundError(f"no prompt pack at {path}")
    return path.read_text(encoding="utf-8")


def sync_prompt_version(session: Session, task: str, model: str,
                        version: int,
                        *, prompts_dir: pathlib.Path | None = None
                        ) -> PromptVersion:
    """Mirror a git-versioned prompt pack into prompt_version so every
    llm_call and eval_run row stays linkable and auditable. Packs are
    immutable once recorded."""
    template = load_pack(task, model, version, prompts_dir=prompts_dir)
    row = session.execute(
        select(PromptVersion).where(
            PromptVersion.task == task,
            PromptVersion.model == model,
            PromptVersion.version == version,
        )
    ).scalars().first()
    if row is None:
        row = PromptVersion(task=task, model=model, version=version,
                            template=template)
        session.add(row)
    elif row.template != template:
        raise RuntimeError(
            f"{task} pack v{version} for {model} changed on disk after "
            "being recorded — packs are immutable, create a new version "
            "instead"
        )
    session.flush()
    return row


def parse_json_model(text: str, model_cls: type[_ModelT],
                     error_cls: type[Exception]) -> _ModelT:
    """Unfence, decode JSON, and validate against `model_cls`, raising
    `error_cls` on any parse or schema violation."""
    cleaned = unfence(text)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise error_cls(f"not JSON: {exc}") from exc
    try:
        return model_cls.model_validate(data)
    except Exception as exc:
        raise error_cls(f"schema violation: {exc}") from exc
