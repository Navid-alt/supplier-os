"""Unit tests for shared utilities extracted in Step 3:
app.prompt_packs, app.time_utils, app.tenders.safexml helpers, and
app.workers.queue chain matching."""

from datetime import datetime, timezone

import pytest
from pydantic import BaseModel

from app.prompt_packs import fold_ws, parse_json_model, unfence
from app.tenders import safexml
from app.time_utils import VIENNA, vienna_day_iso
from app.workers.queue import _matches_func


class _Sample(BaseModel):
    name: str
    count: int


class _SampleError(Exception):
    pass


def test_unfence_handles_plain_fenced_and_trailing_prose():
    assert unfence('{"a": 1}') == '{"a": 1}'
    assert unfence('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert unfence('```json\n{"a": 1}\n```\nHere is my explanation.') == '{"a": 1}'


def test_parse_json_model_validates_and_wraps_errors():
    parsed = parse_json_model('```json\n{"name": "x", "count": 2}\n```',
                              _Sample, _SampleError)
    assert parsed == _Sample(name="x", count=2)

    with pytest.raises(_SampleError, match="not JSON"):
        parse_json_model("not valid json", _Sample, _SampleError)

    with pytest.raises(_SampleError, match="schema violation"):
        parse_json_model('{"name": "x"}', _Sample, _SampleError)


def test_fold_ws_collapses_and_casefolds():
    assert fold_ws("  Hallo\n\tWelt  ") == "hallo welt"


def test_vienna_day_iso_handles_midnight_boundary_and_none():
    assert vienna_day_iso(None) is None
    # 2026-06-10 22:30 UTC == 2026-06-11 00:30 Europe/Vienna (CEST, UTC+2)
    moment = datetime(2026, 6, 10, 22, 30, tzinfo=timezone.utc)
    assert moment.astimezone(VIENNA).day == 11
    assert vienna_day_iso(moment) == "2026-06-11"


def test_safexml_local_name_and_subtree_text():
    assert safexml.local_name("{urn:example:ns}Award") == "Award"
    assert safexml.local_name("PlainTag") == "PlainTag"
    root = safexml.fromstring(b"<root>  Hello  <b>  world </b>\n ! </root>")
    assert safexml.subtree_text(root) == "Hello world !"


def test_queue_matches_func_avoids_partial_suffix_collisions():
    assert _matches_func("app.workers.intake.poll_intake", "poll_intake")
    assert _matches_func("app.workers.intake.poll_intake", ".poll_intake")
    assert _matches_func("poll_intake", "poll_intake")
    assert not _matches_func("app.workers.intake.other_poll_intake", "poll_intake")
    assert not _matches_func(None, "poll_intake")
    assert not _matches_func(None, "")
    assert not _matches_func("", "")


def test_has_matching_job_handles_empty_missing_corrupt_and_redis_errors(monkeypatch):
    from types import SimpleNamespace

    from redis.exceptions import ConnectionError as RedisConnectionError
    from rq.job import Job

    from app.workers import queue as q_mod

    # Empty job_ids returns False without calling Job.fetch_many
    fetch_calls = []
    monkeypatch.setattr(
        Job, "fetch_many",
        classmethod(lambda cls, ids, connection=None: fetch_calls.append(ids) or []),
    )
    assert q_mod._has_matching_job([], "poll_intake") is False
    assert fetch_calls == []

    # None entries + corrupt job.func_name are skipped, valid match behind them wins
    class _CorruptJob:
        @property
        def func_name(self):
            raise ValueError("corrupt pickle payload")

    good = SimpleNamespace(func_name="app.workers.intake.poll_intake")
    monkeypatch.setattr(
        Job, "fetch_many",
        classmethod(lambda cls, ids, connection=None: [None, _CorruptJob(), good]),
    )
    assert q_mod._has_matching_job(["j1", "j2", "j3"], "poll_intake") is True

    # Corrupt hash inside fetch_many falls back per-ID and still finds valid job
    def _broken_fetch_many(cls, ids, connection=None):
        raise ValueError("malformed job hash")

    def _per_id_fetch(cls, jid, connection=None):
        if jid == "bad":
            raise ValueError("corrupt hash")
        return good

    monkeypatch.setattr(Job, "fetch_many", classmethod(_broken_fetch_many))
    monkeypatch.setattr(Job, "fetch", classmethod(_per_id_fetch))
    assert q_mod._has_matching_job(["bad", "good"], "poll_intake") is True

    # Redis I/O errors propagate visibly rather than being swallowed
    def _redis_down(cls, ids, connection=None):
        raise RedisConnectionError("redis unreachable")

    monkeypatch.setattr(Job, "fetch_many", classmethod(_redis_down))
    with pytest.raises(RedisConnectionError):
        q_mod._has_matching_job(["j1"], "poll_intake")


def test_prompt_packs_missing_and_both_prompts_dir_monkeypatches(tmp_path, monkeypatch):
    from app import extraction, prompt_packs

    with pytest.raises(FileNotFoundError):
        prompt_packs.load_pack("extract", "nonexistent-model", 999,
                               prompts_dir=tmp_path)

    # Patching prompt_packs.PROMPTS_DIR redirects extraction.load_pack
    pack = tmp_path / "extract" / "test-m" / "v1.md"
    pack.parent.mkdir(parents=True)
    pack.write_text("from-shared", encoding="utf-8")
    monkeypatch.setattr(prompt_packs, "PROMPTS_DIR", tmp_path)
    assert extraction.load_pack("test-m", 1) == "from-shared"

    # Patching extraction.PROMPTS_DIR directly also works (and overrides)
    other = tmp_path / "other"
    other_pack = other / "extract" / "test-m" / "v1.md"
    other_pack.parent.mkdir(parents=True)
    other_pack.write_text("from-caller", encoding="utf-8")
    monkeypatch.setattr(extraction, "PROMPTS_DIR", other)
    assert extraction.load_pack("test-m", 1) == "from-caller"


def test_drafting_parse_draft_handles_trailing_prose_after_fence():
    from app.drafting import DraftResult, _parse_draft

    raw = '```json\n{"subject": "Rückfrage", "body": "Bitte DN angeben."}\n```\nHinweis: erstellt.'
    assert _parse_draft(raw) == DraftResult(
        subject="Rückfrage", body="Bitte DN angeben."
    )


def test_request_schemas_edge_cases():
    from pydantic import ValidationError

    from app.schemas import (
        ChooseMatchRequest,
        KpiBaselineRequest,
        LoginLinkRequest,
    )

    # Anti-enumeration: null / non-string email coerces to "" -> 200 ACK
    assert LoginLinkRequest.model_validate({"email": None}).email == ""
    assert LoginLinkRequest.model_validate({"email": 123}).email == ""
    assert LoginLinkRequest.model_validate({}).email == ""

    # KpiBaselineRequest: accepts German comma decimal + ISO date string
    ok = KpiBaselineRequest.model_validate(
        {"value_hours": "36,5", "measured_on": "2026-09-25"}
    )
    assert ok.value_hours == "36,5"

    # Rejects JSON booleans for value_hours and epoch ints/booleans for date
    with pytest.raises(ValidationError):
        KpiBaselineRequest.model_validate(
            {"value_hours": True, "measured_on": "2026-09-25"}
        )
    with pytest.raises(ValidationError):
        KpiBaselineRequest.model_validate(
            {"value_hours": 10, "measured_on": 0}
        )
    with pytest.raises(ValidationError):
        KpiBaselineRequest.model_validate(
            {"value_hours": 10, "measured_on": True}
        )

    # ChooseMatchRequest rejects malformed UUID cleanly at schema layer
    with pytest.raises(ValidationError):
        ChooseMatchRequest.model_validate({"candidate_id": "not-a-uuid"})


def test_logging_config_scrubs_pii_and_handles_invalid_level():
    import logging

    from app.logging_config import (
        RequestIdFilter,
        ScrubbingFormatter,
        configure_logging,
    )

    formatter = ScrubbingFormatter("%(levelname)s %(name)s: %(message)s")
    record = logging.LogRecord(
        name="app.test",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="failed for %s with %s",
        args=("buyer@example.com", "https://box.test/auth?token=secret123"),
        exc_info=None,
    )
    rendered = formatter.format(record)
    assert "buyer@example.com" not in rendered
    assert "secret123" not in rendered
    assert "[entfernt]" in rendered
    assert "token=[entfernt]" in rendered

    # configure_logging falls back cleanly on invalid LOG_LEVEL values
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    try:
        root.handlers = []
        root.setLevel(logging.NOTSET)
        configure_logging(level="NOT_A_REAL_LEVEL")
        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0].formatter, ScrubbingFormatter)
        assert any(isinstance(f, RequestIdFilter) for f in root.handlers[0].filters)
        assert root.level == logging.INFO
    finally:
        root.handlers = saved_handlers
        root.setLevel(saved_level)


def test_request_id_middleware_and_log_correlation():
    import logging

    from fastapi.testclient import TestClient

    from app.logging_config import (
        LOG_FORMAT,
        RequestIdFilter,
        ScrubbingFormatter,
        request_id_var,
    )
    from app.main import app

    client = TestClient(app)

    # Generated when absent
    r1 = client.get("/health")
    assert r1.status_code == 200
    assert len(r1.headers["x-request-id"]) == 12

    # Valid inbound X-Request-ID is echoed verbatim
    r2 = client.get("/health", headers={"X-Request-ID": "trace-abc_123.4"})
    assert r2.headers["x-request-id"] == "trace-abc_123.4"

    # Malformed inbound X-Request-ID (spaces / special chars / >64 chars) is replaced
    r3 = client.get("/health", headers={"X-Request-ID": "bad id; drop=1"})
    assert r3.headers["x-request-id"] != "bad id; drop=1"
    assert len(r3.headers["x-request-id"]) == 12
    r4 = client.get("/health", headers={"X-Request-ID": "a" * 65})
    assert len(r4.headers["x-request-id"]) == 12

    # Inner auth/middleware rejections still receive X-Request-ID (LIFO outermost)
    r_unauth = client.get("/inquiries", headers={"X-Request-ID": "trace-401"})
    assert r_unauth.status_code == 401
    assert r_unauth.headers["x-request-id"] == "trace-401"

    # Standalone ScrubbingFormatter(LOG_FORMAT) works without RequestIdFilter
    formatter = ScrubbingFormatter(LOG_FORMAT)
    token = request_id_var.set("req-42")
    try:
        rec = logging.LogRecord(
            name="app.test", level=logging.INFO, pathname=__file__, lineno=1,
            msg="hello", args=(), exc_info=None,
        )
        assert "[req-42]" in formatter.format(rec)
        # Filter also stamps record explicitly
        rec2 = logging.LogRecord(
            name="app.test", level=logging.INFO, pathname=__file__, lineno=1,
            msg="world", args=(), exc_info=None,
        )
        assert RequestIdFilter().filter(rec2) is True
        assert rec2.request_id == "req-42"
    finally:
        request_id_var.reset(token)
    assert request_id_var.get() == "-"


def test_review_queries_has_zero_imports_from_app_review():
    import ast
    import pathlib

    src = (
        pathlib.Path(__file__).resolve().parent.parent
        / "app" / "review_queries.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(src)
    offending = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            offending.extend(
                alias.name
                for alias in node.names
                if alias.name == "app.review"
                or alias.name.startswith("app.review.")
            )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "app.review" or mod.startswith("app.review."):
                offending.append(f"from {mod}")
            elif mod in ("app", "") and any(a.name == "review" for a in node.names):
                offending.append(f"from {mod or '.'} import review")
            elif node.level > 0 and mod == "review":
                offending.append("from .review")
    assert not offending, offending


def test_evidence_rules_has_zero_runtime_db_imports():
    import ast
    import pathlib

    src = (
        pathlib.Path(__file__).resolve().parent.parent
        / "app" / "tenders" / "evidence_rules.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(src)
    pkg = ("app", "tenders")
    forbidden = ("sqlalchemy", "app.models", "app.db")

    def _matches_forbidden(target: str) -> bool:
        return any(target == f or target.startswith(f + ".") for f in forbidden)

    def _is_type_checking(node: ast.If) -> bool:
        test = node.test
        return (
            (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING")
            or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")
        )

    def _resolve_from(node: ast.ImportFrom) -> str:
        mod = node.module or ""
        if node.level == 0:
            return mod
        # level=1 -> current package ("app.tenders"), level=2 -> parent ("app")
        base_depth = len(pkg) - (node.level - 1)
        base = pkg[:max(0, base_depth)]
        return ".".join((*base, mod)) if mod else ".".join(base)

    offending: list[str] = []

    def _visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and _is_type_checking(node):
            # Skip static-only TYPE_CHECKING body, but still check runtime else branch
            for child in node.orelse:
                _visit(child)
            return
        if isinstance(node, ast.Import):
            offending.extend(
                alias.name
                for alias in node.names
                if _matches_forbidden(alias.name)
            )
            return
        if isinstance(node, ast.ImportFrom):
            resolved = _resolve_from(node)
            if resolved and _matches_forbidden(resolved):
                offending.append(f"from {resolved}")
            for alias in node.names:
                qualified = f"{resolved}.{alias.name}" if resolved else alias.name
                if _matches_forbidden(qualified):
                    offending.append(f"from {resolved or '.'} import {alias.name}")
            return
        for child in ast.iter_child_nodes(node):
            _visit(child)

    _visit(tree)
    assert not offending, offending


def test_response_schemas_preserve_aliases_ints_and_extra_keys():
    from app.main import app
    from app.response_schemas import (
        InquiryListItem,
        KpiMetricValues,
        ReadinessResponse,
        ReviewBundleResponse,
    )

    # ReadinessResponse matches both ready and degraded readiness() shapes
    ready = ReadinessResponse.model_validate({
        "status": "ready",
        "checks": {"db": "ok", "redis": "ok", "workers": "ok"},
        "workers_alive": 2,
        "failed_jobs": {"intake": 0, "parsing": 1},
        "failed_total": 1,
    })
    assert ready.workers_alive == 2 and ready.failed_total == 1
    degraded = ReadinessResponse.model_validate({
        "status": "degraded",
        "checks": {"db": "ok", "redis": "down", "workers": "unknown"},
        "workers_alive": None,
        "failed_jobs": None,
        "failed_total": None,
    })
    assert degraded.workers_alive is None and degraded.failed_jobs is None

    # Alias "from" on ReviewEventItem survives serialization
    bundle = ReviewBundleResponse.model_validate({
        "inquiry": {
            "id": "i1", "status": "in_review", "sender_email": None,
            "product_family": None, "created_at": "2026-09-25T10:00:00+00:00",
            "delivery_address": None,
        },
        "events": [{
            "from": "pricing", "to": "in_review", "actor": "worker:pricing",
            "at": "2026-09-25T10:00:00+00:00", "detail": None,
        }],
        "stale_messages": 0,
        "unclassified_replies": 0,
    })
    dumped = bundle.model_dump(by_alias=True)
    assert dumped["events"][0]["from"] == "pricing"
    assert "from_state" not in dumped["events"][0]

    # Nested extra keys (e.g. merged followup badges) are preserved
    item = InquiryListItem.model_validate({
        "id": "i1", "status": "sent", "created_at": "2026-09-25T10:00:00+00:00",
        "badges": {
            "duplicate_suspect": False, "alerts": 0, "unpriced": 0,
            "stale_messages": False, "reply_after_send": False,
            "custom_followup_flag": True,
        },
    })
    assert item.model_dump()["badges"]["custom_followup_flag"] is True

    # Integer KPI counts stay int, never coerced to float
    metrics = KpiMetricValues.model_validate({
        "inquiries_received": 5, "drafts_created": 4, "quotes_sent": 3,
        "corrections_total": 1, "guardrail_alerts": 2, "guardrail_catches": 1,
    }).model_dump()
    for key in ("inquiries_received", "drafts_created", "quotes_sent",
                "corrections_total", "guardrail_alerts", "guardrail_catches"):
        assert type(metrics[key]) is int

    # OpenAPI advertises the typed response schemas and alias contract
    schema = app.openapi()
    schemas = schema["components"]["schemas"]
    for name in ("HealthResponse", "ReadinessResponse", "WhoAmIResponse",
                 "StatusAckResponse", "InquiryListItem",
                 "ReviewBundleResponse", "KpiMetricsResponse",
                 "TenderProcedureDetailResponse"):
        assert name in schemas, name
    event_props = schemas["ReviewEventItem"]["properties"]
    assert "from" in event_props and "from_state" not in event_props
