"""R6 Golden Set and delivery regressions. All approvals are synthetic only."""
import ast
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from cyprus_night_minimum import (CaptureApproval, MARKER, R4_ARCHIVE_SHA,
                                  prepare_night_delivery, qualify_night, render_night)

UTC = timezone.utc
CY = ZoneInfo("Asia/Nicosia")
DAY = date(2027, 1, 15)
NOW = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]
GOLDEN = json.loads((ROOT / "tests/fixtures/cyprus_night_r6_golden.json").read_text())


def synthetic(value=-3.0, *, day=DAY, now=NOW, mutation="none"):
    start = datetime.combine(day, time(18), CY).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(9), CY).astimezone(UTC)
    ts = list(range(int(start.timestamp()), int(end.timestamp()), 3600))
    obj = dict(timezone="GMT", utc_offset_seconds=0, latitude=34.916,
               longitude=32.823, elevation=1500,
               hourly_units={"time": "unixtime", "temperature_2m": "°C"},
               hourly={"time": ts, "temperature_2m": [value] * len(ts)})
    if mutation == "missing_hour":
        ts.pop(3); obj["hourly"]["temperature_2m"].pop(3)
    elif mutation == "duplicate_hour":
        ts[3] = ts[2]
    elif mutation == "daily_only":
        obj.pop("hourly"); obj["daily"] = {"temperature_2m_min": [value]}
    elif mutation == "missing_value":
        obj["hourly"]["temperature_2m"][3] = None
    body = json.dumps(obj, ensure_ascii=False).encode()
    digest = hashlib.sha256(body).hexdigest()
    retrieved = now - timedelta(seconds=901 if mutation == "stale_capture" else 30)
    url = "https://api.open-meteo.com/v1/forecast?" + urlencode(dict(
        latitude="34.916", longitude="32.823", hourly="temperature_2m",
        timezone="GMT", timeformat="unixtime", temperature_unit="celsius",
        start_date=start.date().isoformat(), end_date=end.date().isoformat()))
    cap = dict(method="GET", status="CAPTURED", http_status=200, tls_connected=True,
               body_complete=True, credentials_used=False, get_invocations=1,
               retries=0, redirects_followed=0, content_encoding="identity",
               content_type="application/json", declared_content_length=len(body),
               capture_basis="http.client HTTP entity bytes, not packet trace",
               body_bytes=len(body), body_sha256=digest, url=url,
               request_started_at_utc=(retrieved-timedelta(seconds=2)).isoformat(),
               headers_received_at_utc=(retrieved-timedelta(seconds=1)).isoformat(),
               retrieved_at_utc=retrieved.isoformat())
    approval = CaptureApproval(digest, retrieved, (34.916,32.823,1500),
                               "SYNTHETIC_SITE", "SYNTHETIC_MODEL",
                               retrieved-timedelta(hours=1), "SYNTHETIC_RUN", "SYNTHETIC_SOURCE",
                               900, 21600, "UNAVAILABLE")
    changes = {
        "unknown_model": {"model_id": ""}, "unknown_model_run": {"model_run_at": None},
        "future_model": {"model_run_at": now}, "stale_model": {"model_run_at": now-timedelta(hours=7)},
        "unknown_site": {"site_review_id": ""}, "wrong_elevation": {"grid": (34.916,32.823,1100)},
        "wrong_grid": {"grid": (34.9,32.9,1500)}, "missing_source_review": {"source_review_id": ""},
        "wrong_digest": {"body_sha256": "0" * 64}, "warning_conflict": {"warning_state": "CONFLICT"},
        "stale_warning": {"warning_state": "NO_CONTRADICTION", "warning_checked_at": now-timedelta(seconds=1801), "warning_review_id": "SYNTHETIC_WARNING"},
        "reviewed_warning": {"warning_state": "NO_CONTRADICTION", "warning_checked_at": now-timedelta(seconds=60), "warning_review_id": "SYNTHETIC_WARNING"},
    }
    if mutation in changes:
        approval = replace(approval, **changes[mutation])
    elif mutation == "missing_approval":
        approval = None
    elif mutation == "tampered_capture":
        body += b" "
    elif mutation == "cache":
        cap["status"] = "CACHE_STALE"
    return body, cap, approval


def title(mode="morning", day=DAY):
    target = day + timedelta(days=mode == "evening")
    return f"<b>🌅 Кипр {'завтра' if mode=='evening' else 'сегодня'} ({target:%d.%m.%Y})</b>"


BASE = title() + "\n✨ VayboMeter: 5.4/10\n⚠️ Штормовое предупреждение\nДневной прогноз без изменений.\n#Кипр"


class NightIntegration(unittest.TestCase):
    def test_golden_cases(self):
        self.assertEqual(len(GOLDEN), 26)
        self.assertEqual(len({case["id"] for case in GOLDEN}), 26)
        for case in GOLDEN:
            with self.subTest(case=case["id"]):
                body, cap, approval = synthetic(case["min_c"], mutation=case["mutation"])
                now = datetime.combine(DAY, time(18,1), CY).astimezone(UTC) if case["mutation"] == "night_started" else NOW
                result = qualify_night(DAY, body, cap, approval, as_of=now)
                self.assertEqual(result.reason, case["expected"])
                self.assertEqual(result.air_freezing_signal, case["signal"])
                self.assertEqual(result.frost_status, "UNKNOWN")
                self.assertEqual(result.road_ice_status, "UNKNOWN")
                if case["signal"] == "UNKNOWN":
                    self.assertIsNone(result.forecast_sample_min_c)
                    self.assertNotIn("Open-Meteo", render_night(result))
                else:
                    self.assertEqual(result.forecast_sample_min_c, case["min_c"])
                    self.assertIn("гололёд не исключён", render_night(result))
                    self.assertIn("температуры воздуха (2 м)", render_night(result))
                self.assertNotIn("дороги безопасны", render_night(result))

    def prepare(self, **kw):
        body, cap, approval = synthetic()
        args = dict(enabled=True, image_only=False, mode="morning", base_date=DAY,
                    target_date=DAY.isoformat(), slot_date=DAY, text=BASE, chunks=[BASE],
                    splitter=lambda x: [x], clock=lambda: NOW,
                    source=lambda day, now: (body, cap), approval=approval)
        args.update(kw)
        return prepare_night_delivery(**args)

    def test_off_does_not_read_clock_source_or_split(self):
        def forbidden(*args): raise AssertionError("OFF must not call dependencies")
        result = self.prepare(enabled=False, clock=forbidden, source=forbidden, splitter=forbidden)
        self.assertEqual((result.text, result.chunks, result.block), (BASE, (BASE,), None))

    def test_image_only_same(self):
        def forbidden(*args): raise AssertionError("image recovery must not call dependencies")
        self.assertIsNone(self.prepare(image_only=True, clock=forbidden, source=forbidden).block)

    def test_default_no_registry_no_numeric(self):
        def forbidden(*args): raise AssertionError("no approval: no source read")
        result = self.prepare(source=forbidden, approval=None)
        self.assertEqual(result.reason, "SOURCE_OR_APPROVAL_NOT_REGISTERED")
        self.assertIsNone(result.decision.forecast_sample_min_c)
        self.assertIn("надёжной оценки", result.block)

    def test_historical_r4_never_approved(self):
        body = (ROOT / "tests/fixtures/night_minimum_troodos_r4.json").read_bytes()
        self.assertEqual(hashlib.sha256(body).hexdigest(), R4_ARCHIVE_SHA)
        _, cap, approval = synthetic()
        result = qualify_night(DAY, body, cap, replace(approval, body_sha256=R4_ARCHIVE_SHA), as_of=NOW)
        self.assertEqual(result.reason, "HISTORICAL_R4_NOT_APPROVED")
        self.assertIsNone(result.forecast_sample_min_c)

    def test_same_night_morning_evening_and_absolute_dates(self):
        morning = self.prepare()
        evening_text = title("evening") + "\nШторм\n#Кипр"
        evening = self.prepare(mode="evening", target_date=(DAY+timedelta(days=1)).isoformat(), text=evening_text, chunks=[evening_text])
        self.assertEqual(morning.block, evening.block)
        self.assertIn("15.01.2027 18:00 — 16.01.2027 09:00", evening.block)

    def test_slot_mismatch_and_wrong_header(self):
        for override in ({"slot_date": DAY-timedelta(days=1)}, {"target_date": "2027-01-16"}, {"text": title("evening")}, {"text": BASE+"\n"+title()}, {"mode": "unknown"}):
            with self.subTest(override=override):
                self.assertIsNone(self.prepare(**override).block)

    def test_delayed_evening_after_night_start(self):
        now = datetime.combine(DAY, time(18,15), CY).astimezone(UTC)
        def forbidden(*args): raise AssertionError("late slot must not read source")
        evening_text = title("evening")+"\n#Кипр"
        result = self.prepare(mode="evening", target_date=(DAY+timedelta(days=1)).isoformat(), text=evening_text, chunks=[evening_text], clock=lambda: now, source=forbidden)
        self.assertEqual(result.reason, "NIGHT_NOT_FULLY_FUTURE")
        self.assertIsNone(result.decision.forecast_sample_min_c)

    def test_midnight_and_manual_past_date_never_roll(self):
        result = self.prepare(clock=lambda: NOW+timedelta(days=1))
        self.assertIsNone(result.block)
        self.assertEqual(result.reason, "CYCLE_IDENTITY_UNVERIFIED")

    def test_dst_windows(self):
        for day, expected_hours in ((date(2027,3,27),14),(date(2027,10,30),16)):
            now = datetime.combine(day,time(14),CY).astimezone(UTC)
            body, cap, approval = synthetic(day=day, now=now)
            self.assertEqual(len(json.loads(body)["hourly"]["time"]), expected_hours)
            decision = qualify_night(day, body, cap, approval, as_of=now)
            self.assertTrue(decision.qualified_air)

    def test_expiry_between_capture_and_delivery_downgrades(self):
        clock = iter([NOW,NOW,NOW+timedelta(seconds=871)])
        result = self.prepare(clock=lambda: next(clock))
        self.assertEqual(result.reason, "QUALIFICATION_EXPIRED_BEFORE_DELIVERY")
        self.assertNotIn("Open-Meteo", result.block)

    def test_expiry_before_retry_or_chunk(self):
        result = self.prepare()
        self.assertTrue(result.fresh_at(NOW))
        self.assertTrue(result.fresh_at(NOW+timedelta(seconds=870)))
        self.assertFalse(result.fresh_at(NOW+timedelta(seconds=871)))
        self.assertFalse(result.fresh_at(NOW-timedelta(seconds=1)))

    def test_expired_cycle_before_delivery(self):
        clock = iter([NOW,NOW,NOW+timedelta(days=1)])
        self.assertIsNone(self.prepare(clock=lambda: next(clock)).block)

    def test_source_error_and_bad_clock(self):
        def broken(*args): raise ValueError("bad source")
        self.assertEqual(self.prepare(source=broken).reason, "SOURCE_UNAVAILABLE")
        clock = iter([NOW,NOW-timedelta(seconds=1),NOW])
        self.assertEqual(self.prepare(clock=lambda: next(clock)).reason, "CLOCK_INVALID")

    def test_base_storm_score_hashtags_and_emma_prefix_preserved(self):
        prefix = "⚠️ <b>По данным MeteoAlarm</b>: предупреждение\nИсточник: example\nДанные: MeteoAlarm, CC BY 4.0\n\n"
        text = prefix + BASE + "\n"
        result = self.prepare(text=text, chunks=[text])
        self.assertTrue(result.text.startswith(prefix))
        self.assertEqual(result.text.replace(result.block+"\n", ""), text)
        self.assertIn("⚠️ Штормовое предупреждение", result.text)
        self.assertEqual(result.text.strip().splitlines()[-1], "#Кипр")

    def test_split_integrity_and_duplicate_block_fail_closed(self):
        good = self.prepare()
        self.assertEqual(good.chunks[0].count(MARKER), 1)
        with self.assertRaisesRegex(ValueError, "SPLIT_INTEGRITY"):
            self.prepare(splitter=lambda x: [x.replace(MARKER,"removed")])
        with self.assertRaisesRegex(ValueError, "SPLIT_INTEGRITY"):
            self.prepare(splitter=lambda x: [x.split(MARKER)[0],MARKER+x.split(MARKER)[1]])
        with self.assertRaisesRegex(ValueError, "SPLIT_INTEGRITY"):
            self.prepare(splitter=lambda x: [x.replace("Штормовое предупреждение"," ")])
        with self.assertRaisesRegex(ValueError, "DUPLICATE"):
            self.prepare(text=good.text)

    def test_real_telegram_split_preserves_cold_block_and_storm(self):
        from post_safety import split_telegram_text
        text = BASE.replace("#Кипр", "\n" + ("дневной прогноз без изменений. " * 130) + "\n\n#Кипр")
        result = self.prepare(text=text, chunks=split_telegram_text(text), splitter=split_telegram_text)
        self.assertGreater(len(result.chunks), 1)
        self.assertIn(result.block, result.chunks[0])
        self.assertIn("⚠️ Штормовое предупреждение", result.chunks[0])
        self.assertIn("✨ VayboMeter: 5.4/10", result.chunks[0])
        self.assertEqual(result.chunks[-1].splitlines()[-1], "#Кипр")

    def test_warning_expiry_earlier_than_capture(self):
        body, cap, approval = synthetic()
        approval = replace(approval, warning_state="NO_CONTRADICTION", warning_checked_at=NOW-timedelta(seconds=1799), warning_review_id="SYNTHETIC_WARNING")
        result = self.prepare(source=lambda *_: (body,cap), approval=approval)
        self.assertTrue(result.fresh_at(NOW+timedelta(seconds=1)))
        self.assertFalse(result.fresh_at(NOW+timedelta(seconds=2)))

    def test_review_bound_to_retrieval_and_policy(self):
        body, cap, approval = synthetic()
        for bad in (replace(approval, retrieved_at=NOW), replace(approval,max_capture_age_seconds=901),replace(approval,max_model_age_seconds=True)):
            self.assertFalse(qualify_night(DAY,body,cap,bad,as_of=NOW).qualified_air)

    def test_r5_output_unchanged(self):
        from tools.night_minimum_probe.forecast_window import diagnose_capture
        body, cap, approval = synthetic()
        before = diagnose_capture(body, capture=cap, night_date=DAY, as_of=NOW, max_age_seconds=900)
        self.assertTrue(qualify_night(DAY, body, cap, approval, as_of=NOW).qualified_air)
        self.assertEqual(before, diagnose_capture(body, capture=cap, night_date=DAY, as_of=NOW, max_age_seconds=900))
        self.assertIs(before["publication_eligible"], False)
        self.assertIsNone(before["night_minimum_c"])


class PublisherBoundary(unittest.TestCase):
    """Execute the exact new main() AST statements without loading publisher I/O."""

    @classmethod
    def setUpClass(cls):
        path = ROOT / "safe_test_post.py"
        main = next(n for n in ast.parse(path.read_text()).body
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == "main")
        i = next(i for i, n in enumerate(main.body) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "night_delivery" for t in n.targets))
        cls.hook = compile(ast.Module(body=main.body[i:i+2], type_ignores=[]), str(path), "exec")
        callback = next(n for n in main.body if isinstance(n, ast.If)
                        and any(isinstance(b, ast.FunctionDef) and b.name == "_night_before_chunk" for b in n.body))
        cls.callback = compile(ast.Module(body=[callback], type_ignores=[]), str(path), "exec")

    def scope(self, gate, *, emma=False):
        class Clock(datetime):
            value = NOW
            @classmethod
            def now(cls, tz=None):
                return cls.value.astimezone(tz) if tz else cls.value.replace(tzinfo=None)
        checks = []
        prefix = "⚠️ <b>По данным MeteoAlarm</b>: предупреждение\n\n" if emma else ""
        text = prefix + BASE
        ns = dict(use_format_v2=True, os=SimpleNamespace(getenv=lambda _: gate),
                  args=SimpleNamespace(image_only_recovery=False), mode="morning",
                  base_date=SimpleNamespace(to_date_string=lambda: DAY.isoformat()),
                  text_target_date=DAY.isoformat(), evening_cycle=None, delivery_text=text,
                  chunks=[text], split_telegram_text=lambda s: [s],
                  dt=SimpleNamespace(date=date, datetime=Clock, timezone=timezone),
                  emma_delivery=SimpleNamespace(warning_attached=True) if emma else None,
                  emma_warning_send=emma, _emma_before_chunk=lambda: checks.append("EMMA_FRESH"),
                  warning_overlay_survives_telegram_split=lambda text, chunks: checks.append("EMMA_SPLIT") or True,
                  emma_send_kwargs={"legacy": "unchanged"})
        return ns, Clock, checks

    def test_publisher_hook_off_and_on(self):
        for gate in (None, "0", "true", "1"):
            with self.subTest(gate=gate):
                ns, clock, checks = self.scope(gate)
                original_chunks = ns["chunks"]
                exec(self.hook, ns); exec(self.callback, ns)
                if gate != "1":
                    self.assertIs(ns["chunks"], original_chunks)
                    self.assertEqual(ns["emma_send_kwargs"], {"legacy": "unchanged"})
                    self.assertIsNone(ns["night_delivery"])
                else:
                    self.assertIn("надёжной оценки", ns["delivery_text"])
                    self.assertNotIn("Open-Meteo", ns["night_delivery"].block)
                    self.assertEqual(ns["delivery_text"].replace(ns["night_delivery"].block+"\n", ""), BASE)
                    self.assertTrue(ns["emma_send_kwargs"]["require_confirmed_ids"])
                    ns["emma_send_kwargs"]["before_chunk"]()
                    clock.value = NOW + timedelta(days=1)
                    with self.assertRaisesRegex(RuntimeError, "EXPIRED_DURING_TEXT_SEND"):
                        ns["emma_send_kwargs"]["before_chunk"]()

    def test_publisher_hook_preserves_emma_guards(self):
        ns, _, checks = self.scope("1", emma=True)
        exec(self.hook, ns); exec(self.callback, ns)
        self.assertEqual(checks, ["EMMA_SPLIT"])
        self.assertTrue(ns["delivery_text"].startswith("⚠️ <b>По данным MeteoAlarm</b>:"))
        ns["emma_send_kwargs"]["before_chunk"]()
        self.assertEqual(checks, ["EMMA_SPLIT", "EMMA_FRESH"])
        bad, _, _ = self.scope("1", emma=True)
        bad["warning_overlay_survives_telegram_split"] = lambda *_: False
        with self.assertRaisesRegex(SystemExit, "TELEGRAM_SPLIT_INTEGRITY"):
            exec(self.hook, bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
