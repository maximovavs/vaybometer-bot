"""Deterministic morning R1 contract tests; no provider or Telegram transport."""
import sys
import unittest
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import cy_morning_cycle as cycle

DAY = "2026-12-10"
ENV = {"GITHUB_EVENT_NAME": "schedule", "GITHUB_EVENT_SCHEDULE": '10 5 * * *',
       "GITHUB_RUN_ATTEMPT": "1", "WORK_DATE": ""}

def clock(day, hhmm):
    return datetime.fromisoformat(f"{day}T{hhmm}:00+02:00")

class MorningContractTests(unittest.TestCase):
    def anchored(self, now=None):
        c = cycle.resolve_cycle(ENV, now or clock(DAY, "10:00"))
        return c, dict(ENV, **{cycle.ANCHOR: c.target_date, cycle.ANCHOR_SCHEDULE: c.schedule})

    def test_open_then_noon_and_midnight(self):
        c, env = self.anchored()
        self.assertEqual(cycle.active_cycle(env, now=clock(DAY, "11:59")).target_date, DAY)
        for now in (clock(DAY, "12:00"), clock(DAY, "19:19"), clock("2026-12-11", "00:01"), clock("2026-12-11", "10:00")):
            self.assertRaisesRegex(cycle.MorningCycleError, "slot_expired", c.require_open, now)

    def test_optional_image_budget_no_deadline_extension(self):
        c, _ = self.anchored()
        self.assertTrue(c.optional_image_budget_open(clock(DAY, "11:50")))
        self.assertFalse(c.optional_image_budget_open(clock(DAY, "11:51")))
        self.assertFalse(c.optional_image_budget_open(clock(DAY, "11:59")))
        self.assertRaisesRegex(cycle.MorningCycleError, "slot_expired", c.optional_image_budget_open, clock(DAY, "12:00"))
        recovery = cycle.resolve_cycle(dict(ENV, GITHUB_EVENT_SCHEDULE="5 12 * * *"), clock(DAY, "12:10"))
        self.assertTrue(recovery.optional_image_budget_open(clock(DAY, "14:09")))
        self.assertRaisesRegex(cycle.MorningCycleError, "slot_expired", recovery.optional_image_budget_open, clock(DAY, "14:10"))

    def test_production_late_run(self):
        for when in (clock(DAY, "19:19"), clock(DAY, "00:46")):
            with self.assertRaisesRegex(cycle.MorningCycleError, "slot_expired"):
                cycle.resolve_cycle(ENV, when)

    def test_fail_closed_inputs(self):
        c, env = self.anchored()
        for changes in ({cycle.ANCHOR: ""}, {cycle.ANCHOR: "20261210"},
                        {cycle.ANCHOR_SCHEDULE: ""}, {"GITHUB_RUN_ATTEMPT": "2"},
                        {"GITHUB_RUN_ATTEMPT": ""}, {"GITHUB_EVENT_SCHEDULE": ""},
                        {"WORK_DATE": DAY}, {"GITHUB_EVENT_NAME": "", "GITHUB_ACTIONS": "true"}):
            with self.assertRaises(cycle.MorningCycleError):
                cycle.active_cycle(dict(env, **changes), now=clock(DAY, "10:00"))
        with self.assertRaisesRegex(cycle.MorningCycleError, "naive_clock"):
            cycle.resolve_cycle(ENV, datetime(2026, 12, 10, 10))
        self.assertIsNone(cycle.active_cycle({"GITHUB_EVENT_NAME": "workflow_dispatch", "WORK_DATE": "2026-10-01"}))
        self.assertIsNone(cycle.active_cycle({}))
        self.assertIsNone(cycle.active_cycle({"GITHUB_EVENT_NAME": "pull_request"}))

    def test_payload_identity(self):
        c, _ = self.anchored()
        text = "<b>🌅 Кипр сегодня (10.12.2026)</b>\nПрогноз"
        c.require_text(text)
        c.require_metadata({"forecast_date": DAY, "target_date": DAY})
        for bad in (text.replace("10.12", "11.12"), "No header", text + "\n" + text):
            self.assertRaises(cycle.MorningCycleError, c.require_text, bad)
        self.assertRaises(cycle.MorningCycleError, c.require_metadata, {"forecast_date": "2026-12-11"})

    def test_cy_recovery_windows(self):
        for schedule, early, end in (("45 9 * * *", "09:45", "12:00"),
                                     ("15 8 * * *", "08:15", "14:10"),
                                     ("5 12 * * *", "12:05", "14:10")):
            env = dict(ENV, GITHUB_EVENT_SCHEDULE=schedule)
            c = cycle.resolve_cycle(env, clock("2026-12-10", early))
            self.assertEqual(c.target_date, DAY)
            self.assertRaisesRegex(cycle.MorningCycleError, "slot_expired", c.require_open, clock(DAY, end))
        with self.assertRaisesRegex(cycle.MorningCycleError, "slot_expired"):
            cycle.resolve_cycle(dict(ENV, GITHUB_EVENT_SCHEDULE="45 9 * * *"), clock(DAY, "00:46"))

    def test_dst(self):
        for day, offset in (("2026-03-29", 3), ("2026-10-25", 2)):
            dt = datetime.fromisoformat(day + f"T05:10:00+0{offset}:00")
            c = cycle.resolve_cycle(ENV, dt)
            self.assertEqual(c.target_date, day)
            self.assertEqual(c.require_open(dt).utcoffset().total_seconds(), offset * 3600)

    def test_real_photo_retry_expires_without_second_send(self):
        import asyncio
        import tempfile
        from unittest.mock import patch
        import cyprus_photo_delivery as photo
        c, _ = self.anchored()
        class Definite429(Exception):
            retry_after = 0
        calls = []
        class FakeBot:
            async def send_photo(self, **kw):
                calls.append(kw["photo"].read())
                raise Definite429()
        times = iter((clock(DAY, "11:59"), clock(DAY, "12:00")))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"photo.png"
            path.write_bytes(b"fixture")
            receipt = Path(tmp)/f"{DAY}-morning.json"
            pending = photo.arm_pending(receipt, DAY, "morning")
            with patch.object(photo, "_RetryAfter", Definite429):
                with self.assertRaisesRegex(cycle.MorningCycleError, "slot_expired"):
                    asyncio.run(photo.send_photo_with_retry(FakeBot(), chat_id=1,
                        image_path=path, caption="fixture", reservation=pending,
                        before_attempt=lambda: c.require_open(next(times))))
            self.assertEqual(calls, [b"fixture"])
            self.assertFalse(receipt.exists())
            self.assertFalse(pending.exists())  # definite rejection, no uncertain retry

    def test_real_text_chunks_stop_on_expiry_and_ambiguous_ack(self):
        import ast
        import asyncio
        import logging
        from types import SimpleNamespace
        from typing import Callable
        source = (ROOT/"safe_test_post.py").read_text("utf-8")
        tree = ast.parse(source)
        names = {"_send_telegram_message_with_retry", "_send_telegram_text_chunks"}
        defs = ast.Module(body=[node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                                 and node.name in names], type_ignores=[])
        self.assertEqual(len(defs.body), 2)
        ns = dict(Bot=object, Callable=Callable, asyncio=asyncio, logging=logging,
                  _CY_RETRY_AFTER=None, constants=SimpleNamespace(ParseMode=SimpleNamespace(HTML="HTML")))
        exec(compile(defs, "actual_sender", "exec"), ns)
        send = ns["_send_telegram_text_chunks"]
        c, _ = self.anchored()
        calls = []
        partial = []
        class FakeBot:
            async def send_message(self, **kw):
                calls.append(kw["text"])
                return SimpleNamespace(message_id=7)
        # Both the chunk check and the per-attempt check precede a send.
        times = iter((clock(DAY, "11:59"), clock(DAY, "11:59"), clock(DAY, "12:00")))
        with self.assertRaisesRegex(cycle.MorningCycleError, "slot_expired"):
            asyncio.run(send(FakeBot(), chat_id=1, chunks=["a", "b"], add_test_label=False,
                partial_message_ids=partial, before_chunk=lambda: c.require_open(next(times)),
                require_confirmed_ids=True))
        self.assertEqual(calls, ["a"])
        self.assertEqual(partial, [7])
        class UnknownBot:
            async def send_message(self, **kw):
                calls.append(kw["text"])
                raise TimeoutError("reply lost")
        calls.clear()
        with self.assertRaises(TimeoutError):
            asyncio.run(send(UnknownBot(), chat_id=1, chunks=["a", "b"], add_test_label=False,
                before_chunk=lambda: c.require_open(clock(DAY, "10:00")), require_confirmed_ids=True))
        self.assertEqual(calls, ["a"])

    def test_workflow_and_publisher_wiring(self):
        source = (ROOT/".github/workflows/daily_post.yml").read_text("utf-8")
        for start, end in (("  morning:", "  evening:"), ("  morning_image_recovery:", "  evening_image_recovery:")):
            job = source.split(start, 1)[1].split(end, 1)[0]
            self.assertLess(job.index("actions/checkout@v4"), job.index("cy_morning_cycle.py --github-env"))
            self.assertLess(job.index("cy_morning_cycle.py --github-env"), job.index("Restore .cache"))
        publisher = (ROOT/"safe_test_post.py").read_text("utf-8")
        for marker in ("morning_cycle.require_text(final_result.text)", "morning_cycle.require_metadata(metadata)",
                       '"before_attempt": morning_cycle.require_open', '"before_chunk": _morning_before_chunk',
                       "morning_cycle.require_target(text_target_date)"):
            self.assertIn(marker, publisher)

if __name__ == "__main__":
    unittest.main(verbosity=2)
