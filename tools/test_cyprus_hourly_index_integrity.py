#!/usr/bin/env python3
"""Hourly index integrity for post_common: a malformed hourly timestamp must
never move a weather value onto another hour (storm flags, UV peak).

Offline and deterministic: real pendulum parsing and timezones; only
pendulum.today is pinned. No network, no provider calls.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "tools"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import pendulum  # noqa: E402
import post_common  # noqa: E402

TZ = pendulum.timezone("Asia/Nicosia")
TODAY = pendulum.date(2026, 8, 9)
TOMORROW = pendulum.date(2026, 8, 10)
HOURLY_KEYS = ("windspeed_10m", "windgusts_10m", "rain", "thunderstorm_probability")


def _pinned_today(tz=None):
    return pendulum.datetime(TODAY.year, TODAY.month, TODAY.day, tz=tz or TZ)


def _flags(payload, which):
    fn = post_common.storm_flags_for_today if which == "today" else post_common.storm_flags_for_tomorrow
    with mock.patch.object(post_common.pendulum, "today", _pinned_today):
        return fn(payload, TZ)


def _oracle(times, values, day):
    """Values whose OWN timestamp parses and falls on the local day (no compression)."""
    out = []
    for i, raw in enumerate(times):
        try:
            local = pendulum.parse(str(raw)).in_tz(TZ)
        except Exception:
            continue
        if local.date() == day and i < len(values) and values[i] is not None:
            out.append(float(values[i]))
    return out


def _payload(times, **arrays):
    return {"hourly": {"time": list(times), **{k: list(v) for k, v in arrays.items()}}}


class OriginalFixture(unittest.TestCase):
    """The unchanged regression fixture that exposed the shift."""

    def setUp(self):
        import test_format_v2_morning_cy as fx  # existing test module, unchanged
        self.fx = fx
        self.payload = fx._forecast_payload(today_high=29.0, today_low=22.0, tomorrow_high=42.0, tomorrow_low=31.0)

    def _expected(self, day):
        h = self.payload["hourly"]
        return (post_common.kmh_to_ms(max(_oracle(h["time"], h["windspeed_10m"], day))),
                post_common.kmh_to_ms(max(_oracle(h["time"], h["windgusts_10m"], day))))

    def test_today_has_no_phantom_100_ms_wind(self):
        flags = _flags(self.payload, "today")
        self.assertEqual(self._expected(TODAY), (flags["max_speed_ms"], flags["max_gust_ms"]))
        self.assertLess(flags["max_speed_ms"], 13)
        self.assertFalse(flags["warning"], flags.get("warning_text"))

    def test_tomorrow_gust_warning_is_not_lost(self):
        flags = _flags(self.payload, "tomorrow")
        self.assertEqual(self._expected(TOMORROW), (flags["max_speed_ms"], flags["max_gust_ms"]))
        self.assertTrue(flags["warning"])
        self.assertIn(f"порывы до {flags['max_gust_ms']:.0f} м/с", flags["warning_text"])

    def test_existing_fixture_clock_path_agrees(self):
        def run():
            return (post_common.storm_flags_for_today(self.payload, TZ),
                    post_common.storm_flags_for_tomorrow(self.payload, TZ))
        today, tomorrow = self.fx._with_forecast_clock(run)
        self.assertFalse(today["warning"], today.get("warning_text"))
        self.assertTrue(tomorrow["warning"])


class IndexAlignment(unittest.TestCase):
    VALID = ["2026-08-09T06:00:00+03:00", "2026-08-09T09:00:00+03:00", "2026-08-09T12:00:00+03:00",
             "2026-08-09T15:00:00+03:00", "2026-08-09T18:00:00+03:00", "2026-08-10T09:00:00+03:00"]
    BAD = ("not-an-hour", "", None, "2026-13-40T99:00", 12345)

    def test_hourly_times_keeps_positions(self):
        times = list(self.VALID)
        times.insert(2, "not-an-hour")
        parsed = post_common._hourly_times(_payload(times))
        self.assertEqual(len(times), len(parsed))
        self.assertIsNone(parsed[2])
        for raw, got in zip(times, parsed):
            if got is not None:
                self.assertEqual(pendulum.parse(raw), got)

    def test_every_malformed_position_and_kind(self):
        # each hour carries a distinct value; a shift would surface another hour's value
        base_vals = [10.8, 14.4, 18.0, 21.6, 25.2, 28.8]
        for bad in self.BAD:
            for pos in range(len(self.VALID) + 1):
                times = list(self.VALID); times.insert(pos, bad)
                vals = list(base_vals); vals.insert(pos, 360.0)  # value of the malformed hour
                p = _payload(times, windspeed_10m=vals, windgusts_10m=vals)
                for which, day in (("today", TODAY), ("tomorrow", TOMORROW)):
                    with self.subTest(bad=bad, pos=pos, which=which):
                        flags = _flags(p, which)
                        exp = _oracle(times, vals, day)
                        self.assertNotIn(360.0, exp)
                        self.assertEqual(post_common.kmh_to_ms(max(exp)), flags["max_speed_ms"])
                        self.assertFalse(flags["warning"], flags.get("warning_text"))

    def test_indices_are_source_indices(self):
        times = ["bad", self.VALID[0], "bad", self.VALID[1], self.VALID[5]]
        with mock.patch.object(post_common.pendulum, "today", _pinned_today):
            self.assertEqual([1, 3], post_common._today_hourly_indices(_payload(times), TZ))
            self.assertEqual([4], post_common._tomorrow_hourly_indices(_payload(times), TZ))

    def test_all_timestamps_malformed(self):
        p = _payload(["x", "y"], windspeed_10m=[360.0, 360.0])
        self.assertEqual({"warning": False}, _flags(p, "today"))
        self.assertEqual([None, None], post_common._hourly_times(p))

    def test_nearest_index_skips_unparsed_and_keeps_source_index(self):
        times = post_common._hourly_times(_payload(["bad", self.VALID[1], "bad", self.VALID[2]]))
        self.assertEqual(3, post_common._nearest_index_for_day(times, TODAY, 12, TZ))
        self.assertEqual(1, post_common._nearest_index_for_day(times, TODAY, 8, TZ))


class HazardsAndBenign(unittest.TestCase):
    T = ["2026-08-09T10:00:00+03:00", "garbage", "2026-08-09T11:00:00+03:00", "2026-08-09T12:00:00+03:00"]

    def test_hazard_on_malformed_hour_is_not_transferred(self):
        p = _payload(self.T, windspeed_10m=[10, 90, 10, 10], windgusts_10m=[20, 120, 20, 20],
                     rain=[0, 30, 0, 0], thunderstorm_probability=[0, 95, 0, 0])
        flags = _flags(p, "today")
        self.assertFalse(flags["warning"], flags.get("warning_text"))
        self.assertFalse(flags["heavy_rain"]); self.assertFalse(flags["thunder"])

    def test_real_hazard_next_to_malformed_hour_is_kept(self):
        p = _payload(self.T, windspeed_10m=[10, 0, 10, 50], windgusts_10m=[20, 0, 20, 70],
                     rain=[0, 0, 0, 9], thunderstorm_probability=[0, 0, 0, 70])
        flags = _flags(p, "today")
        self.assertTrue(flags["warning"])
        self.assertTrue(flags["heavy_rain"]); self.assertTrue(flags["thunder"])
        self.assertEqual(post_common.kmh_to_ms(70), flags["max_gust_ms"])

    def test_thresholds_unchanged_at_boundaries(self):
        # each threshold in isolation, both editions: 13 m/s wind, 17 m/s gust, 8 mm/h rain, 60 % thunder
        cases = (("windspeed_10m", 46.8, 46.0, "ветер до 13 м/с"), ("windgusts_10m", 61.2, 60.0, "порывы до 17 м/с"),
                 ("rain", 8.0, 7.9, "сильный дождь"), ("thunderstorm_probability", 60, 59, "гроза"))
        for which, stamp in (("today", "2026-08-09T12:00:00+03:00"), ("tomorrow", "2026-08-10T12:00:00+03:00")):
            for key, at_value, below_value, reason in cases:
                with self.subTest(which=which, key=key):
                    t = ["bad", stamp]
                    at = _flags(_payload(t, **{key: [999.0, at_value]}), which)
                    below = _flags(_payload(t, **{key: [999.0, below_value]}), which)
                    self.assertEqual("⚠️ <b>По прогнозу</b>: " + reason, at["warning_text"])
                    self.assertFalse(below["warning"], below.get("warning_text"))


class EdgeCases(unittest.TestCase):
    def test_duplicate_timestamps_use_their_own_values(self):
        t = ["2026-08-09T12:00:00+03:00", "bad", "2026-08-09T12:00:00+03:00"]
        flags = _flags(_payload(t, windspeed_10m=[10.8, 90.0, 18.0]), "today")
        self.assertEqual(post_common.kmh_to_ms(18.0), flags["max_speed_ms"])

    def test_shorter_value_array_never_borrows_neighbour(self):
        t = ["bad", "2026-08-09T10:00:00+03:00", "2026-08-09T11:00:00+03:00"]
        flags = _flags(_payload(t, windspeed_10m=[90.0, 10.8]), "today")  # hour 11 has no value
        self.assertEqual(post_common.kmh_to_ms(10.8), flags["max_speed_ms"])

    def test_longer_value_array_tail_ignored(self):
        t = ["bad", "2026-08-09T10:00:00+03:00"]
        flags = _flags(_payload(t, windspeed_10m=[90.0, 10.8, 90.0]), "today")
        self.assertEqual(post_common.kmh_to_ms(10.8), flags["max_speed_ms"])

    def test_local_day_boundary_with_malformed_neighbour(self):
        t = ["2026-08-09T23:30:00+03:00", "bad", "2026-08-09T21:30:00Z", "2026-08-09T20:59:00Z"]
        vals = [11.0, 200.0, 50.0, 12.0]
        p = _payload(t, windspeed_10m=vals)
        today, tomorrow = _flags(p, "today"), _flags(p, "tomorrow")
        self.assertEqual(post_common.kmh_to_ms(12.0), today["max_speed_ms"])     # 23:30 and 23:59 local
        self.assertEqual(post_common.kmh_to_ms(50.0), tomorrow["max_speed_ms"])  # 00:30 local next day

    def test_naive_timestamp_semantics_unchanged(self):
        # existing semantics: naive strings parse as UTC, then convert to Asia/Nicosia
        times = post_common._hourly_times(_payload(["2026-08-09T22:00", "bad"]))
        self.assertEqual(pendulum.date(2026, 8, 10), times[0].in_tz(TZ).date())
        self.assertIsNone(times[1])


class UVHourlyFallback(unittest.TestCase):
    def test_uv_peak_value_and_time_stay_with_their_hour(self):
        t = ["2026-08-09T10:00:00+03:00", "bad", "2026-08-09T13:00:00+03:00", "2026-08-09T16:00:00+03:00"]
        p = _payload(t, uv_index=[5.0, 11.0, 9.0, 3.0])
        self.assertEqual((9.0, "13:00"), post_common._uv_max_for_date(p, TZ, TODAY))

    def test_uv_on_malformed_hour_is_not_reported(self):
        t = ["bad", "2026-08-09T10:00:00+03:00"]
        p = _payload(t, uv_index=[11.0, 4.0])
        self.assertEqual((4.0, "10:00"), post_common._uv_max_for_date(p, TZ, TODAY))


if __name__ == "__main__":
    unittest.main(verbosity=2)
