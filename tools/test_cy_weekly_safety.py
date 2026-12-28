#!/usr/bin/env python3
"""Offline Cyprus weekly evidence tests. No network, provider, or Telegram calls."""
from __future__ import annotations

import asyncio
import contextlib
import copy
import io
import json
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import send_weekly_forecast as weekly
import weekly_snapshot as snapshot

START = date(2026, 12, 14)
CITIES = [name for name, _ in weekly.ISLAND_POINTS]
PROB = "precipitation_probability_max"
GUST = "wind_gusts_10m_max"
WIND = "wind_speed_10m_max"
HIGH = "temperature_2m_max"
LOW = "temperature_2m_min"
CODE = "weather_code"
AMOUNT = "precipitation_sum"
UV = "uv_index_max"
UNITS = {HIGH: "°C", LOW: "°C", WIND: "m/s", GUST: "m/s", PROB: "%", AMOUNT: "mm", CODE: "wmo code", UV: ""}
NORMALIZED = {"temperature": "celsius", "wind_speed": "m/s", "precipitation": "mm", "precipitation_probability": "%"}
CONTRACT = "cy-weekly-weather-v1"


def city_payload(start=START, *, days=7, high=24, low=15, gust=8, wind=5, rain=10, uv=4, code=0, amount=0):
    dates = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    daily = {"time": dates, HIGH: [high]*days, LOW: [low]*days, GUST: [gust]*days, WIND: [wind]*days,
             PROB: [rain]*days, UV: [uv]*days, CODE: [code]*days, AMOUNT: [amount]*days}
    return {"daily": daily, "daily_units": dict(UNITS), "_weekly_meta": {
        "provider": "open-meteo", "requested_start": start.isoformat(),
        "requested_end": (start + timedelta(days=6)).isoformat(), "returned_dates": list(dates),
        "coverage_days": days, "coverage_complete": days == 7, "weather_code_system": "wmo",
        "source_daily_units": dict(UNITS), "normalized_units": dict(NORMALIZED)}}


def island(start=START, **kwargs):
    return {name: city_payload(start, **kwargs) for name in CITIES}


def sourced_fixture(payload, start):
    """Explicit provenance for existing SYNTHETIC unit-test rows only."""
    result = copy.deepcopy(payload)
    dates = result["daily"]["time"]
    result["daily"].setdefault(AMOUNT, [0.0]*len(dates))
    result["daily_units"] = {**UNITS, **result.get("daily_units", {})}
    result["_weekly_meta"] = {"provider": "open-meteo", "requested_start": start.isoformat(),
        "requested_end": (start+timedelta(days=6)).isoformat(), "returned_dates": list(dates),
        "coverage_days": len(dates), "coverage_complete": len(dates)==7, "weather_code_system": "wmo",
        "source_daily_units": dict(result["daily_units"]), "normalized_units": dict(NORMALIZED)}
    return result


def island_fixture(payload, start):
    return {name: sourced_fixture(payload, start) for name in CITIES}


def prior():
    old = weekly._build_snapshot_candidate(START-timedelta(days=7), island(START-timedelta(days=7), high=20, low=11), [19.0]*4)
    assert old is not None
    old["weather_evidence_contract"] = CONTRACT
    return snapshot.finalize_snapshot(old, 42)


def roundtrip(payload, previous=None, start=START):
    """Real weekly CLI preview + digest load + two mocked consumers; no refetch."""
    sent = []
    async def fake_send(text, chat, start, **kwargs):
        sent.append((text, chat, start, kwargs["trusted_weather"], kwargs["snapshot_candidate"]))
        return 42
    with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
        f = Path(td)/"prepared.json"
        for name, val in {"_fetch_weather": payload, "_fetch_air": {}, "_fetch_sea_temps": [20.0]*4,
                          "_fetch_kp": (None,), "_load_lunar_calendar": {}, "load_snapshot_file": previous,
                          "_load_astro_events": []}.items():
            stack.enter_context(patch.object(weekly, name, return_value=val))
        weather_mock = weekly._fetch_weather
        stack.enter_context(patch.object(weekly, "_send", fake_send))
        with patch.object(sys, "argv", ["send_weekly_forecast.py", "--date", start.isoformat(), "--prepared-out", str(f)]), contextlib.redirect_stdout(io.StringIO()) as out:
            asyncio.run(weekly.main())
        text, weather, candidate = weekly._load_prepared_weekly(f, start)
        assert out.getvalue().strip() == text
        original = f.read_bytes()
        for chat in ("test", "production"):
            with patch.object(sys, "argv", ["send_weekly_forecast.py", "--date", start.isoformat(), "--prepared-in", str(f), "--send", "--chat-id", chat]), contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(weekly.main())
        assert weather_mock.call_count == 1 and f.read_bytes() == original
        assert sent == [(text, chat, start, weather, candidate) for chat in ("test", "production")]
    return text, candidate


def section(text, heading):
    return text.partition(heading+"\n")[2].split("\n\n", 1)[0]


def test_complete_cold_island_no_reassurance():
    t, c = roundtrip(island(high=8, low=1))
    assert c and c["weekly_max_c"] == 8
    assert "тёплая неделя" not in t and "у моря легче" not in t and "резких погодных акцентов не видно" not in t
    assert "8–8°C" in section(t, "🌦 Погода")
    assert "не подтверждена" not in section(t, "🌦 Погода")


def test_independent_hazards_and_marine_veto():
    p = island()
    p["Nicosia"]["daily"][HIGH][0] = 38
    p["Larnaca"]["daily"][GUST][1] = 25
    p["Pafos"]["daily"][PROB][2] = 80
    p["Limassol"]["daily"][UV][3] = 9
    p["Troodos"]["daily"][CODE][4] = 95
    t, c = roundtrip(p)
    w = section(t, "🌦 Погода")
    assert all(x in w for x in ("гроза — Тродос", "25 м/с", "сигнал осадков", "38°C", "до 9")), w
    assert "гроза" in section(t, "✨ Главный фон недели")
    plan = section(t, "✅ Как прожить неделю")
    assert plan.startswith("• при опасных явлениях") and "проверять ветер" in plan and "высокий UV" in plan
    assert "выход на воду — только" not in plan
    sport = section(t, "🏄 Вода и спорт")
    assert "только опытным" not in sport and "виндсёрф" in sport and sport.count("не подтвержден") + sport.count("не подтверждена") >= 3
    assert c and c["max_gust_ms"] == 25


def test_partial_temperature_preserves_f1():
    p = island(gust=12, rain=60, uv=8)
    p["Troodos"]["daily"][HIGH][0] = None
    t, c = roundtrip(p, prior())
    w = section(t, "🌦 Погода")
    assert c and c["weekly_max_c"] is None and c["thermal_midpoint_c"] is None
    assert c["max_gust_ms"] == 12 and c["rainy_day_count"] == 7
    assert "Часть погодных данных не подтверждена" in w and "12 м/с" in w and "сигнал осадков" in w and "Высокий УФ" in w
    assert "Температура держится в диапазоне" not in w
    assert "полный недельный прогноз пока не собран" not in section(t, "✅ Как прожить неделю")
    assert "проверять ветер" in section(t, "✅ Как прожить неделю")


def test_missing_or_wrong_city_not_island_complete():
    p = island(); p["Ayia Napa"] = p.pop("Paralimni")
    p["Troodos"]["daily"][CODE][0] = 95
    t, c = roundtrip(p, prior())
    assert c is None and "Полный прогноз на все 7 дней пока не собран" in t
    assert "гроза — Тродос" in t and "↔️ К прошлому" not in t
    p = island(); p["Pafos"] = city_payload(days=6, gust=20)
    t, c = roundtrip(p, prior())
    assert c is None and "20 м/с" in t and "сильные порывы — Пафос" in t


def test_invalid_wind_keeps_other_metrics():
    for value in ("25", -1, True, float("nan"), float("inf")):
        p = island(rain=60, high=35, uv=8)
        p["Troodos"]["daily"][GUST] = [value]*7
        t, c = roundtrip(p, prior())
        assert c and c["max_gust_ms"] is None and c["windy_day_count"] is None
        assert c["thermal_midpoint_c"] is not None and c["rainy_day_count"] == 7
        assert "сильные порывы" not in t and "Ветер: новая неделя" not in t
        assert "35°C" in t and "Высокий УФ" in t and "сигнал осадков" in t
    p = island(gust=25); p["Troodos"]["_weekly_meta"]["normalized_units"]["wind_speed"] = "km/h"
    for name in CITIES:
        if name != "Troodos": p[name]["daily"][GUST] = [8]*7
    t, c = roundtrip(p, prior()); assert c and c["max_gust_ms"] is None and "25 м/с" not in t


def test_rain_conflicts_and_aliases():
    for value in ("60", True, -1, 101):
        p = island(); p["Pafos"]["daily"][PROB] = [value]*7
        t, c = roundtrip(p); assert c and c["rainy_day_count"] is None and "сигнал осадков" not in t
    p = island(); p["Pafos"]["daily"][PROB] = [60]*7; p["Pafos"]["daily_units"][PROB] = "fraction"
    t, c = roundtrip(p); assert c and c["rainy_day_count"] is None and "сигнал осадков" not in t
    p["Pafos"]["daily"][CODE] = [61]*7
    t, c = roundtrip(p); assert c and c["rainy_day_count"] == 7 and "сигнал осадков" in t
    p = island(); p["Pafos"]["daily"]["weathercode"] = [95]*7
    t, c = roundtrip(p); assert c and "гроза" not in t and c["rainy_day_count"] is None
    p = island(); p["Pafos"]["daily"][PROB] = [90]*6
    t, c = roundtrip(p); assert c and c["rainy_day_count"] is None and "сигнал осадков" not in t


def test_calendar_and_temperature_unit_independence():
    p = island(gust=12, rain=60)
    p["Nicosia"]["daily_units"][HIGH] = "°F"
    t, c = roundtrip(p, prior()); assert c and c["weekly_max_c"] is None and "12 м/с" in t and "сигнал осадков" in t
    p = island(); p["Troodos"]["daily"]["time"][1] = p["Troodos"]["daily"]["time"][0]
    p["Troodos"]["_weekly_meta"]["returned_dates"] = p["Troodos"]["daily"]["time"][:]
    p["Troodos"]["daily"][CODE][0:2] = [95,95]
    t, c = roundtrip(p); assert c is None and "гроза" not in t
    p = island(); del p["Pafos"]["_weekly_meta"]["normalized_units"]
    t, c = roundtrip(p); assert c and c["weekly_max_c"] == 24  # explicit actual source units survive
    p = island(); p["Troodos"]["_weekly_meta"]["normalized_units"] = None
    p["Troodos"]["daily"][CODE][0] = 95
    t, c = roundtrip(p); assert c and "гроза — Тродос" in t


def test_legacy_delta_provenance():
    p = island(gust=12, rain=60)
    current = weekly._build_snapshot_candidate(START, p, [20.0]*4)
    old = prior(); assert current and current["weather_evidence_contract"] == CONTRACT
    delta = snapshot.derive_delta(current, old, region="cyprus")
    assert {"temperature", "wind", "rain", "sea"} <= set(delta)
    legacy = dict(old); legacy.pop("weather_evidence_contract")
    assert set(snapshot.derive_delta(current, legacy, region="cyprus")) == {"sea"}
    old["max_gust_ms"] = -1
    assert "wind" not in snapshot.derive_delta(current, old, region="cyprus")


def test_thresholds_and_mountain_snow():
    p = island(high=33, uv=6, gust=10, rain=40)
    p["Troodos"]["daily"][CODE][0] = 75
    t, c = roundtrip(p); assert c and "сильный снег — Тродос" in t and "33°C" in t and "10 м/с" in t and "Высокий УФ" in t and "сигнал осадков" in t
    p = island(high=32.9, uv=5.9, gust=9.9, rain=39.9)
    t, c = roundtrip(p); w=section(t,"🌦 Погода")
    assert c and not any(x in w for x in ("Жара по прогнозу", "Высокий УФ", "Порывы по доступным", "сигнал осадков"))
    p = island(gust=15); t, _ = roundtrip(p); assert "сильные порывы" in t
    p = island(gust=14,wind=13); t, _ = roundtrip(p); assert "сильный ветер" in t


def test_cyprus_matrix_54():
    """KLD accepted shape: two seasons, nine evidence variants, three hazard levels.

    Cyprus oracle checks six-point coverage, heat/UV, Troodos WMO and independent
    wind/rain. All cases go through the actual frozen producer and two consumers.
    """
    variants = ("complete", "subhazard", "wind_units", "precip_units", "no_units",
                "missing_gust", "temp_missing", "temp_missing_subhazard", "incomplete")
    checked = 0
    for start in (date(2026, 12, 14), date(2026, 7, 6)):
        for variant in variants:
            for level in (0, 2, 3):
                p = island(start)
                coast = p["Pafos"]
                wind_expected = variant in ("subhazard", "temp_missing_subhazard")
                rain_expected = wind_expected
                if wind_expected:
                    coast["daily"][GUST][0] = 12
                    coast["daily"][PROB][0] = 60
                if variant == "wind_units":
                    coast["daily"][GUST][0] = 25
                    coast["_weekly_meta"]["normalized_units"]["wind_speed"] = "km/h"
                if variant == "precip_units":
                    coast["daily"][AMOUNT][0] = 12
                    coast["_weekly_meta"]["normalized_units"]["precipitation"] = "inch"
                if variant == "no_units":
                    for key in ("daily_units",): coast.pop(key)
                    coast["_weekly_meta"].pop("normalized_units")
                    coast["_weekly_meta"].pop("source_daily_units")
                if variant == "missing_gust": coast["daily"][GUST][0] = None
                if variant in ("temp_missing", "temp_missing_subhazard"): coast["daily"][HIGH][0] = None
                if variant == "incomplete": p["Pafos"] = city_payload(start, days=6)
                if level:
                    p["Troodos"]["daily"][CODE][1] = 95
                    p["Larnaca"]["daily"][GUST][2] = 25
                    if level == 3:
                        p["Nicosia"]["daily"][HIGH][3] = 38
                        p["Limassol"]["daily"][UV][4] = 9
                t, c = roundtrip(p, start=start)
                main, weather, plan, meaning, sports = (section(t, h) for h in
                    ("✨ Главный фон недели", "🌦 Погода", "✅ Как прожить неделю", "🌿 Смысл недели", "🏄 Вода и спорт"))
                assert "только опытным" not in sports and "виндсёрф" in sports
                assert "тёплая неделя" not in main and "у моря легче" not in main
                if variant == "incomplete":
                    assert c is None and "Полный прогноз на все 7 дней пока не собран" in weather
                else:
                    assert c and c["weather_coverage_complete"] is True
                    if variant not in ("complete", "subhazard"):
                        assert "Часть погодных данных не подтверждена" in weather
                        assert "полный недельный прогноз пока не собран" not in (meaning+plan).lower()
                if level:
                    assert "гроза — Тродос" in weather and "25 м/с" in weather
                    assert "гроза" in main and plan.startswith("• при опасных явлениях")
                    assert "выход на воду — только" not in plan
                elif wind_expected:
                    assert "12 м/с" in weather and "проверять ветер" in plan
                elif variant == "wind_units":
                    assert "25 м/с" not in weather and "сильные порывы" not in weather
                if rain_expected or level:
                    assert "сигнал осадков" in weather
                elif variant == "precip_units":
                    assert "сигнал осадков" not in weather
                if level == 3:
                    assert "38°C" in weather and "Высокий УФ" in weather and "высокий UV" in plan
                checked += 1
    assert checked == 54


def test_photo_source_contract():
    from weekly_photo_cover_cy import _source_guard, _ROUTINE_SPORT
    assert tuple(weekly._water_sport_lines({})) == _ROUTINE_SPORT
    assert "виндсёрф" in _ROUTINE_SPORT[2]
    benign, _ = roundtrip(island())
    # The forecast-only prose must not manufacture a visual hazard or drop SST.
    weather, temperature, sea, main = _source_guard(benign)
    assert temperature == "24–24°C" and sea == "20°C"
    assert weather in benign and main in benign
    for p in (island(gust=25), island(high=36, uv=8), island(days=6), island(rain=60)):
        unsafe, _ = roundtrip(p)
        try:
            _source_guard(unsafe)
        except ValueError:
            pass
        else:
            raise AssertionError("unsafe/incomplete text admitted to strict photo")

    
def test_editorial_date_region_walk_contrast_and_cover_veto():
    from weekly_photo_cover_cy import _source_guard, _ROUTINE_SPORT

    data = island()
    data["Troodos"]["daily"][CODE][1] = 95
    text, _ = roundtrip(data)
    lead = section(text, "✨ Главный фон недели")
    assert "гроза" in lead and "15.12: Тродос" in lead and "Пафос" not in lead
    days = section(text, "🌿 Смысл недели").splitlines()
    assert "14.12" in days[0] and "15.12" not in days[0]
    assert "15.12" in days[1] and "14.12" not in days[1]
    assert tuple(section(text, "🏄 Вода и спорт").splitlines()) == _ROUTINE_SPORT
    try:
        _source_guard(text)
    except ValueError as exc:
        assert "omission" in str(exc) or "warning" in str(exc)
    else:
        raise AssertionError("The cover admitted a warning it cannot fully represent")

    incomplete = {"Troodos": data["Troodos"]}
    partial, _ = roundtrip(incomplete)
    assert "15.12: Тродос" in section(partial, "✨ Главный фон недели")
    assert "Полный прогноз на все 7 дней пока не собран" in partial
    assert "Для прогулок спокойнее" not in partial

    tied, _ = roundtrip(island())
    assert "Для прогулок спокойнее" not in tied
    assert "Лунный фон недели спокойный" not in tied
    assert _source_guard(tied)[1:3] == ("24–24°C", "20°C")


def test_editorial_retains_all_confirmed_hazard_date_city_pairs():
    data = island()
    data["Troodos"]["daily"][CODE][1] = 95
    data["Troodos"]["daily"][CODE][4] = 95
    data["Pafos"]["daily"][CODE][3] = 95
    text, _ = roundtrip(data)
    weather = section(text, "🌦 Погода")
    assert "гроза — Пафос (17.12); Тродос (15.12, 18.12)." in weather, weather
    assert "например" not in weather
    assert "15.12" in section(text, "✨ Главный фон недели")
    walk = section(text, "🌿 Смысл недели").splitlines()
    assert "14.12" in walk[0] and "17.12" not in walk[0]
    assert all(day in walk[1] for day in ("15.12", "17.12", "18.12"))
    # Missing region data cannot create reassuring walk-day recommendations.
    partial, _ = roundtrip({"Troodos": data["Troodos"]})
    assert "гроза — Тродос (15.12, 18.12)." in partial
    assert "Для прогулок спокойнее" not in partial

    # A varied, severe week should still fit the existing single-message path.
    stress = island(gust=25, wind=18, high=38, low=30, uv=10, rain=100, code=95, amount=30)
    hazards = list(weekly._WEEKLY_WMO_HAZARDS)
    for i, city in enumerate(CITIES):
        for j in range(7):
            stress[city]["daily"][CODE][j] = hazards[(i+j) % len(hazards)]
    stressed, _ = roundtrip(stress)
    assert len(stressed.encode("utf-16-le")) // 2 < 4096


TESTS = (test_complete_cold_island_no_reassurance, test_independent_hazards_and_marine_veto,
         test_partial_temperature_preserves_f1, test_missing_or_wrong_city_not_island_complete,
         test_invalid_wind_keeps_other_metrics, test_rain_conflicts_and_aliases,
         test_calendar_and_temperature_unit_independence, test_legacy_delta_provenance,
         test_thresholds_and_mountain_snow, test_cyprus_matrix_54, test_photo_source_contract,
         test_editorial_date_region_walk_contrast_and_cover_veto,
         test_editorial_retains_all_confirmed_hazard_date_city_pairs)

if __name__ == "__main__":
    for test in TESTS:
        test()
        print("PASS", test.__name__)
