#!/usr/bin/env python3
"""Deterministic FX/quiz slot acceptance; providers and Telegram are mocked.

Run on full checkout via canonical CI. The excerpt replay adapter is NOT used
by this test or by the production workflow.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from contextlib import ExitStack
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

# Keep an independent deny-and-record guard for this new regression suite.
# Asyncio may create local socketpairs; no DNS, external connections or subprocesses.
NETWORK_ATTEMPTS = []

def _audit(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto",
                 "subprocess.Popen", "os.system", "os.posix_spawn", "os.exec"}:
        NETWORK_ATTEMPTS.append(event)
        raise AssertionError(f"FX R1 offline guard denied {event}")

sys.addaudithook(_audit)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TELEGRAM_TOKEN", "offline-test-token")
import cy_fx_cycle as cycle
import cyprus_culture_quiz as quiz
import cyprus_fx_delivery as delivery
import post_cy_fx_market_pulse as pulse

DAY = date(2026, 12, 9)
ENV = {"GITHUB_EVENT_NAME": "schedule", "GITHUB_EVENT_SCHEDULE": "10 10 * * *",
       "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "offline", "WORK_DATE": ""}


def dt(value):
    return datetime.fromisoformat(value)


def blocked(fn, reason):
    try:
        fn()
    except cycle.FxCycleError as exc:
        assert exc.reason == reason, str(exc)
    else:
        raise AssertionError(f"expected block: {reason}")


def cycle_contract():
    ontime = dt("2026-12-09T10:10:00+02:00")
    late = dt("2026-12-09T23:59:59+02:00")
    expired = dt("2026-12-10T01:26:37+02:00")
    assert cycle.resolve_fx_cycle(ENV, ontime).slot_date == DAY
    assert cycle.resolve_fx_cycle(ENV, late).slot_date == DAY
    blocked(lambda: cycle.resolve_fx_cycle(ENV, expired), "slot_expired")
    anchored = {**ENV, cycle.ANCHOR: DAY.isoformat()}
    active = cycle.active_fx_cycle(anchored, now=ontime)
    assert active.slot_date == DAY
    blocked(lambda: active.require_open(expired), "slot_expired")
    blocked(lambda: active.require_open(dt("2026-12-10T10:11:00+02:00")), "slot_expired")
    blocked(lambda: active.require_target(date(2026, 12, 10)), "target_date_mismatch")
    blocked(lambda: cycle.resolve_fx_cycle(anchored, ontime), "anchor_already_set")
    for overrides, reason in [({"GITHUB_RUN_ATTEMPT": "2"}, "scheduled_rerun_or_attempt_unknown"),
                              ({"GITHUB_RUN_ATTEMPT": ""}, "scheduled_rerun_or_attempt_unknown"),
                              ({"WORK_DATE": "2026-12-09"}, "scheduled_date_override"),
                              ({"GITHUB_EVENT_SCHEDULE": ""}, "unexpected_schedule"),
                              ({cycle.ANCHOR: "20261209"}, "anchor_missing_or_invalid"),
                              ({cycle.ANCHOR: ""}, "anchor_missing_or_invalid"),
                              ({cycle.ANCHOR: "2026-12-10"}, "before_slot")]:
        blocked(lambda: cycle.active_fx_cycle({**anchored, **overrides}, now=ontime), reason)
    blocked(lambda: cycle.active_fx_cycle(anchored, now=ontime.replace(tzinfo=None)), "naive_clock")
    assert cycle.active_fx_cycle({"GITHUB_EVENT_NAME": "workflow_dispatch"}) is None
    # An unanchored event in the next open window cannot be distinguished.
    assert cycle.resolve_fx_cycle(ENV, dt("2026-12-10T10:11:00+02:00")).slot_date == date(2026, 12, 10)
    with tempfile.TemporaryDirectory() as td:
        target = Path(td)/"github-env"
        with patch.dict(os.environ, {**ENV, cycle.ANCHOR: ""}, clear=True), patch.object(cycle, "utc_now", return_value=ontime):
            assert cycle.main(["--github-env", str(target)]) == 0
        assert target.read_text() == "CY_FX_SLOT_DATE=2026-12-09\n"
        with patch.dict(os.environ, {**ENV, cycle.ANCHOR: ""}, clear=True), patch.object(cycle, "utc_now", return_value=expired):
            assert cycle.main(["--github-env", str(Path(td)/"expired")]) == 3
        assert not (Path(td)/"expired").exists()


def dst_contract():
    for day, utc_slot, utc_next_midnight in [
        (date(2026, 3, 29), "2026-03-29T07:10:00+00:00", "2026-03-29T21:00:00+00:00"),
        (date(2026, 10, 25), "2026-10-25T08:10:00+00:00", "2026-10-25T22:00:00+00:00"),
    ]:
        c = cycle.resolve_fx_cycle(ENV, dt(utc_slot))
        assert c.slot_date == day
        assert c.require_open(dt(utc_slot)).strftime("%H:%M") == "10:10"
        blocked(lambda: c.require_open(dt(utc_next_midnight)), "slot_expired")
    # Previous local day is still the expired occurrence before the next 10:10.
    blocked(lambda: cycle.resolve_fx_cycle(ENV, dt("2026-03-29T01:30:00+00:00")), "slot_expired")
    for utc_time in ("2026-10-25T00:30:00+00:00", "2026-10-25T01:30:00+00:00"):
        blocked(lambda: cycle.resolve_fx_cycle(ENV, dt(utc_time)), "slot_expired")


def fx_call(root, *, first, last=None, attempt="1", manual=False, ambiguous=False,
            existing=False, date_arg=None, anchor=DAY.isoformat(), expect_error=None):
    first = dt(first); last = dt(last) if last else first
    receipt_dir = root/"fx"
    env = {**ENV, "GITHUB_EVENT_NAME": "workflow_dispatch" if manual else "schedule",
           "GITHUB_RUN_ATTEMPT": attempt, cycle.ANCHOR: anchor, "CHANNEL_ID": "123",
           "CY_FX_DELIVERY_DIR": str(receipt_dir)}
    if existing:
        receipt_dir.mkdir(parents=True, exist_ok=True)
        (receipt_dir/f"{anchor}.json").write_text("malformed or prior receipt", "utf-8")
    send = AsyncMock(side_effect=TimeoutError("delivery unknown") if ambiguous else None,
                     return_value=SimpleNamespace(message_id=91))
    build = Mock(return_value=("FX", {"as_of": "2026-12-09"}, {}))
    save = Mock()
    fake_pendulum = SimpleNamespace(timezone=lambda name: cycle.TZ,
                                    now=lambda tz: first.astimezone(tz),
                                    parse=lambda value: SimpleNamespace(in_tz=lambda tz: dt(value).astimezone(tz)))
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, env, clear=False))
        stack.enter_context(patch.object(sys, "argv", ["post_cy_fx_market_pulse.py"] + (["--date", date_arg] if date_arg else [])))
        stack.enter_context(patch.object(cycle, "utc_now", side_effect=[first, last]))
        for name, value in {
            "TOKEN": "offline", "TZ_STR": "Asia/Nicosia", "pendulum": fake_pendulum,
            "_fx_cache_paths": Mock(return_value=(root/"cache", root/"inter")),
            "_build_fx_message_eur": build, "replace_ruble_summary": Mock(return_value="FX"),
            "build_market_pulse_block": Mock(return_value="pulse"), "inject_market_pulse": Mock(return_value="FX pulse"),
            "_normalize_cbr_date": Mock(return_value="2026-12-09"), "_compute_fx_force": Mock(return_value=True),
            "_should_publish": Mock(return_value=True), "resolve_chat_id": Mock(return_value="123"),
            "Bot": Mock(return_value=SimpleNamespace(send_message=send)), "_save_caches": save,
        }.items():
            stack.enter_context(patch.object(pulse, name, value))
        if expect_error:
            blocked(lambda: asyncio.run(pulse.main()), expect_error)
        elif ambiguous:
            try:
                asyncio.run(pulse.main())
            except TimeoutError:
                pass
            else:
                raise AssertionError("ambiguous send was silently retried or accepted")
        else:
            asyncio.run(pulse.main())
    return build.call_count, send.await_count, save.call_count, receipt_dir


def fx_guard_and_receipts():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        first = "2026-12-09T10:10:00+02:00"
        expired = "2026-12-10T01:26:37+02:00"
        r = fx_call(root/"expired", first=expired, expect_error="slot_expired")
        assert r[:3] == (0, 0, 0) and not r[3].exists()
        r = fx_call(root/"cross", first="2026-12-09T23:59:59+02:00", last="2026-12-10T00:00:00+02:00", expect_error="slot_expired")
        assert r[:3] == (1, 0, 0) and not r[3].exists()
        r = fx_call(root/"rerun", first=first, attempt="2", expect_error="scheduled_rerun_or_attempt_unknown")
        assert r[:3] == (0, 0, 0)
        r = fx_call(root/"override", first=first, date_arg=first, expect_error="scheduled_date_override")
        assert r[:3] == (0, 0, 0)
        r = fx_call(root/"existing", first=first, existing=True, expect_error="fx_receipt_exists")
        assert r[:3] == (0, 0, 0) and (r[3]/f"{DAY}.json").read_text() == "malformed or prior receipt"
        r = fx_call(root/"normal", first=first, last="2026-12-09T15:15:00+02:00")
        assert r[:3] == (1, 1, 1)
        assert delivery.valid_fx_delivery_receipt(r[3]/f"{DAY}.json", DAY)
        assert fx_call(root/"normal", first=first, expect_error="fx_receipt_exists")[:3] == (0, 0, 0)
        r = fx_call(root/"manual", first=expired, manual=True, date_arg=first)
        assert r[:3] == (1, 1, 1) and delivery.valid_fx_delivery_receipt(r[3]/f"{DAY}.json", DAY)
        r = fx_call(root/"ambiguous", first=first, ambiguous=True)
        assert r[:3] == (1, 1, 0) and not r[3].exists()
        # Do not retry an uncertain Telegram delivery through a GitHub rerun.
        assert fx_call(root/"ambiguous", first=first, attempt="2", expect_error="scheduled_rerun_or_attempt_unknown")[:3] == (0, 0, 0)


def write_fx(root, day):
    path = root/"fx"/f"{day}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"publication_date": str(day), "chat_type": "production",
                                "telegram_message_id": 91, "sent_at_utc": "2026-12-09T10:10:00Z"}), "utf-8")


def quiz_call(root, instants, *, attempt="1", anchor=DAY.isoformat(), event="schedule", fail=False, naive=False):
    times = [dt(x) for x in instants]
    if naive:
        times[0] = times[0].replace(tzinfo=None)
    clock = Mock(side_effect=times)
    send = AsyncMock(side_effect=TimeoutError("poll unknown") if fail else None,
                     return_value=SimpleNamespace(message_id=92, poll=SimpleNamespace(id="p92")))
    selected = SimpleNamespace(question_id="offline-fixture")
    with patch.object(quiz, "load_verified_questions", return_value=[]), \
         patch.object(quiz, "select_question", return_value=selected), \
         patch.object(quiz, "assemble_payload", return_value=quiz.QuizPayload("offline question", ("A", "B"), 0, "")):
        result = asyncio.run(quiz.deliver_quiz(
            slot="fx_economy", enabled=True, event_name=event, event_schedule=cycle.SCHEDULE,
            chat_id="123", token="offline", bank_path=Path("v2026-10-exam-core-v5/questions.jsonl"),
            bank_version="v2026-10-exam-core-v5", anchor_date_text="2026-10-07",
            weather_receipt_dir=root/"weather", fx_receipt_dir=root/"fx", quiz_receipt_dir=root/"quiz",
            clock=clock, send_poll=send, run_id="offline", run_attempt=attempt,
            cycle_env={cycle.ANCHOR: anchor}))
    return result, send.await_count


def quiz_shared_slot_and_ambiguity():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        on = "2026-12-09T10:11:00+02:00"
        late = "2026-12-09T23:59:59+02:00"
        expired = "2026-12-10T00:00:00+02:00"
        for sub in ("normal", "before_reserve", "before_send", "ambiguous", "cross", "rerun", "naive"):
            write_fx(root/sub, DAY)
        # Even with a valid NEXT-day FX receipt, this run may not occupy tomorrow.
        write_fx(root/"cross", date(2026, 12, 10))
        r, count = quiz_call(root/"cross", [expired])
        assert r["result"] == "quiz_skipped_slot_expired" and count == 0 and not (root/"cross"/"quiz").exists()
        r, count = quiz_call(root/"before_reserve", [late, expired])
        assert r["stage"] == "before_reservation" and count == 0 and not (root/"before_reserve"/"quiz").exists()
        r, count = quiz_call(root/"before_send", [late, late, expired])
        assert r["stage"] == "before_send" and count == 0
        saved = json.loads(Path(r["receipt_path"]).read_text())
        assert saved["state"] == "aborted_slot_expired" and saved["publication_date"] == str(DAY) and "telegram_message_id" not in saved
        r, count = quiz_call(root/"normal", [on]*3)
        assert r["result"] == "quiz_sent" and count == 1
        saved = json.loads(Path(r["receipt_path"]).read_text())
        assert saved["state"] == "sent" and saved["publication_date"] == str(DAY)
        assert r["quiz_hashtag_status"] == saved["quiz_hashtag_status"] == "unconfirmed"
        assert saved["telegram_message_id"] == 92 and saved["poll_id"] == "p92"
        r, count = quiz_call(root/"normal", [on])
        assert r["result"] == "quiz_skipped_receipt_exists" and count == 0
        r, count = quiz_call(root/"ambiguous", [on]*3, fail=True)
        assert r["result"] == "quiz_failed_non_fatal" and count == 1
        assert json.loads(Path(r["receipt_path"]).read_text())["state"] == "reserved"
        r, count = quiz_call(root/"ambiguous", [on])
        assert r["result"] == "quiz_skipped_receipt_exists" and count == 0
        r, count = quiz_call(root/"rerun", [on], attempt="2")
        assert r["reason"] == "scheduled_rerun_or_attempt_unknown" and count == 0
        r, count = quiz_call(root/"naive", [on], naive=True)
        assert r["reason"] == "naive_clock" and count == 0
        r, count = quiz_call(root/"missing", [on])
        assert r["result"] == "quiz_skipped_fx_not_delivered" and count == 0
        write_fx(root/"corrupt", DAY)
        (root/"corrupt"/"fx"/f"{DAY}.json").write_text("not a receipt")
        r, count = quiz_call(root/"corrupt", [on])
        assert r["result"] == "quiz_skipped_fx_not_delivered" and count == 0
        # Actual mocked FX delivery helper produces the prior-day receipt.
        r = fx_call(root/"between", first=late)
        assert delivery.valid_fx_delivery_receipt(r[3]/f"{DAY}.json", DAY)
        r, count = quiz_call(root/"between", [expired])
        assert r["result"] == "quiz_skipped_slot_expired" and count == 0
        r, count = quiz_call(root/"manual", [], event="workflow_dispatch")
        assert r["result"] == "quiz_skipped_non_production" and count == 0


def workflow_contract():
    workflow = (ROOT/".github/workflows/daily_post.yml").read_text("utf-8")
    noon = workflow.split("\n  noon_fx:\n", 1)[1]
    anchor = noon.index("Anchor Cyprus scheduled FX cycle")
    assert noon.index("actions/checkout@v4") < anchor < noon.index("Restore .cache") < noon.index("Install dependencies")
    assert 'python3 cy_fx_cycle.py --github-env "$GITHUB_ENV"' in noon
    assert "github.event.schedule == '10 10 * * *'" in noon
    assert noon.index("Post FX Market Pulse only") < noon.index("Post Cyprus Culture FX economy quiz")
    assert "always()" not in noon[noon.index("Post Cyprus Culture FX economy quiz"):]


def main():
    for test in (cycle_contract, dst_contract, fx_guard_and_receipts, quiz_shared_slot_and_ambiguity, workflow_contract):
        test()
        print(f"PASS {test.__name__}")
    assert not NETWORK_ATTEMPTS, NETWORK_ATTEMPTS
    print("PASS FX R1 zero prohibited network/subprocess attempts")


if __name__ == "__main__":
    main()
