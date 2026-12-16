"""Rate-limit hygiene for live provider calls: optional pacing (one live
call at a time across processes via a Redis slot, then a quiet gap),
LLM_RECORD_REUSE (a recording session answers from recordings it holds
and calls live only for misses), and the provider's own reason on a
refused call. Everything defaults off; evals.run refuses reuse."""

import json
import uuid

import httpx
import pytest
from sqlalchemy import text

import app.llm as llm_mod
from app.config import settings

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")

ANSWER = json.dumps({"ok": True})


class FakeResponse:
    def raise_for_status(self):
        pass

    def json(self):
        return {"choices": [{"message": {"content": ANSWER}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


class Clock:
    """monotonic()/sleep() for the pacing loop, advanced by sleeps."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeRedis:
    """SET NX/XX with PX expiry and GET, on the fake clock."""

    def __init__(self, clock):
        self.clock = clock
        self.store = {}

    def _alive(self, key):
        value = self.store.get(key)
        if value and value[1] <= self.clock.now:
            del self.store[key]
            return None
        return value

    def set(self, key, value, nx=False, xx=False, px=None):
        held = self._alive(key)
        if (nx and held) or (xx and not held):
            return None
        self.store[key] = (value, self.clock.now + px / 1000)
        return True

    def get(self, key):
        held = self._alive(key)
        return held[0].encode() if held else None


class Calls(list):
    """Start times of the live calls; carries the fake clock."""
    clock: Clock


@pytest.fixture()
def live(tmp_path, monkeypatch):
    calls = Calls()
    clock = Clock()
    calls.clock = clock

    def post(url, headers=None, json=None, timeout=None):
        calls.append(clock.now)
        clock.now += 7            # the call itself takes 7 s
        return FakeResponse()

    monkeypatch.setattr(llm_mod, "time", clock)
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path / "raw"))
    monkeypatch.setattr(settings, "llm_provider", "kimi")
    monkeypatch.setattr(settings, "llm_endpoint", "http://llm.invalid")
    monkeypatch.setattr(settings, "llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_model", "kimi-k3")
    monkeypatch.setattr(settings, "llm_record_to", "")
    monkeypatch.setattr(settings, "llm_recordings_dir", "")
    monkeypatch.setattr(settings, "llm_record_reuse", False)
    monkeypatch.setattr(settings, "llm_min_interval_seconds", 0.0)
    monkeypatch.setattr(llm_mod.httpx, "post", post)
    return calls


@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def ask(session, marker="a"):
    return llm_mod.chat(session, task="classify",
                        messages=[{"role": "user", "content": f"q {marker}"}])


# ------------------------------------------------------------ pacing

@db
def test_pacing_off_touches_no_redis(live, session, monkeypatch):
    def no_redis():
        raise AssertionError("pacing off must not touch Redis")
    monkeypatch.setattr(llm_mod, "_pace_redis", no_redis)
    ask(session)
    ask(session, "b")
    assert len(live) == 2


@db
def test_pacing_keeps_one_call_at_a_time_and_a_quiet_gap(live, session,
                                                          monkeypatch):
    fake = FakeRedis(live.clock)
    monkeypatch.setattr(llm_mod, "_pace_redis", lambda: fake)
    monkeypatch.setattr(settings, "llm_min_interval_seconds", 30.0)
    ask(session)
    ask(session, "b")
    ask(session, "c")
    # each call starts >= 30 s after the previous one ENDED (7 s calls)
    assert live[1] - live[0] >= 7 + 30
    assert live[2] - live[1] >= 7 + 30


@db
def test_a_stuck_slot_never_blocks_the_call(live, session, monkeypatch,
                                            caplog):
    fake = FakeRedis(live.clock)
    fake.set(llm_mod.PACE_KEY, "someone-else", px=10_000_000)
    monkeypatch.setattr(llm_mod, "_pace_redis", lambda: fake)
    monkeypatch.setattr(settings, "llm_min_interval_seconds", 30.0)
    start = live.clock.now
    with caplog.at_level("WARNING"):
        ask(session)
    assert len(live) == 1
    assert live[0] - start >= llm_mod.PACE_MAX_WAIT_S
    assert "calling anyway" in caplog.text
    # the other holder's slot is untouched by our release
    assert fake.get(llm_mod.PACE_KEY) == b"someone-else"


@db
def test_redis_trouble_calls_unpaced(live, session, monkeypatch, caplog):
    def broken():
        raise ConnectionError("redis down")
    monkeypatch.setattr(llm_mod, "_pace_redis", broken)
    monkeypatch.setattr(settings, "llm_min_interval_seconds", 30.0)
    with caplog.at_level("WARNING"):
        ask(session)
    assert len(live) == 1
    assert "calling unpaced" in caplog.text


# ------------------------------------------------------------ reuse

@db
def test_reuse_answers_from_recordings_and_fills_only_misses(
        live, session, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "llm_record_to", str(tmp_path / "rec"))
    monkeypatch.setattr(settings, "llm_record_reuse", True)
    first = ask(session)
    assert len(live) == 1
    assert len(list((tmp_path / "rec").rglob("*.json"))) == 1
    again = ask(session)                      # recorded: no live call
    assert len(live) == 1
    assert again.text == first.text
    from app.models import LlmCall
    row = session.get(LlmCall, again.llm_call_id)
    assert row.provider == "recorded" and row.success
    ask(session, "new")                       # a miss goes live
    assert len(live) == 2
    assert len(list((tmp_path / "rec").rglob("*.json"))) == 2


@db
def test_without_the_reuse_flag_every_call_is_live(live, session, tmp_path,
                                                   monkeypatch):
    monkeypatch.setattr(settings, "llm_record_to", str(tmp_path / "rec"))
    ask(session)
    ask(session)                              # reuse off: live twice
    assert len(live) == 2


@db
def test_reuse_never_serves_a_refused_request(live, session, tmp_path,
                                              monkeypatch):
    monkeypatch.setattr(settings, "llm_record_to", str(tmp_path / "rec"))
    monkeypatch.setattr(settings, "llm_record_reuse", True)
    ask(session)
    monkeypatch.setattr(llm_mod, "_recording_refusal",
                        lambda s, i: "Kundenanfrage")
    ask(session)
    assert len(live) == 2


@db
def test_a_mismatched_recording_is_refilled_live(live, session, tmp_path,
                                                 monkeypatch):
    monkeypatch.setattr(settings, "llm_record_to", str(tmp_path / "rec"))
    monkeypatch.setattr(settings, "llm_record_reuse", True)
    ask(session)
    (path,) = (tmp_path / "rec").rglob("*.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["model"] = "other"
    path.write_text(json.dumps(data), encoding="utf-8")
    ask(session)
    assert len(live) == 2
    assert json.loads(path.read_text(encoding="utf-8"))["model"] == "kimi-k3"


def test_eval_runner_refuses_a_reusing_recording_session(monkeypatch,
                                                         tmp_path):
    from evals import run as eval_run
    before = eval_run.SCORES_PATH.read_bytes()
    monkeypatch.setattr(settings, "llm_provider", "kimi")
    monkeypatch.setattr(settings, "llm_record_to", str(tmp_path / "rec"))
    monkeypatch.setattr(settings, "llm_record_reuse", True)
    with pytest.raises(SystemExit) as exc:
        eval_run.main(["extract", "--model", "kimi-k3",
                       "--prompt-version", "4"])
    assert "LLM_RECORD_REUSE" in str(exc.value.code)
    with pytest.raises(RuntimeError):
        eval_run.update_scores_json("extract", "kimi-k3", 4, uuid.uuid4(),
                                    {}, mode="live")
    assert eval_run.SCORES_PATH.read_bytes() == before


def test_defaults_are_off():
    from app.config import Settings
    fields = Settings.model_fields
    assert fields["llm_min_interval_seconds"].default == 0.0
    assert fields["llm_record_reuse"].default is False


# ------------------------------------------------------------ 429 reason

@db
def test_a_refused_call_logs_the_providers_reason(live, session,
                                                  monkeypatch):
    request = httpx.Request("POST", "http://llm.invalid/chat/completions")
    body = json.dumps({"error": {"type": "rate_limit_reached_error",
                                 "message": "max RPM: 3"}})

    def throttled(url, headers=None, json=None, timeout=None):
        return httpx.Response(429, request=request,
                              headers={"Retry-After": "20"}, text=body)
    monkeypatch.setattr(llm_mod.httpx, "post", throttled)
    with pytest.raises(llm_mod.LlmCallFailed) as exc:
        ask(session)
    message = str(exc.value)
    assert "429" in message                  # evals' throttle detection
    assert "rate_limit_reached_error" in message
    assert "retry-after: 20" in message
