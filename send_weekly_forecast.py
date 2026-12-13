#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Weekly Cyprus VayboMeter forecast post."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import html
import json
import math
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from settings_cy import INLAND_CITIES, MARINE_CITIES
from weekly_cover import render_weekly_cover
from weekly_snapshot import (
    WEATHER_EVIDENCE_CONTRACT_CY,
    build_snapshot_candidate as _make_weekly_snapshot,
    derive_delta_lines,
    finalize_snapshot,
    load_snapshot_file,
    write_snapshot_atomic,
)

REGION_NAME = "Кипр"
SNAPSHOT_REGION = "cyprus"
TZ_STR = os.getenv("TZ", "Asia/Nicosia")
ISLAND_POINTS = [*MARINE_CITIES.items(), *INLAND_CITIES.items()]
SEA_POINTS = list(MARINE_CITIES.items())

MONTHS_RU = {
    1: "января",
    2: "февраля",
    3: "марта",
    4: "апреля",
    5: "мая",
    6: "июня",
    7: "июля",
    8: "августа",
    9: "сентября",
    10: "октября",
    11: "ноября",
    12: "декабря",
}

RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
FORBIDDEN_PHRASES = (
    "аварии",
    "чрезвычайные ситуации",
    "операции лучше отложить",
    "воздушном пространстве",
    "неприятности в воздушном пространстве",
)


def _today() -> date:
    return datetime.now().date()


def _fmt_week_range(start: date) -> str:
    end = start + timedelta(days=6)
    if start.month == end.month:
        return f"{start.day:02d}–{end.day:02d} {MONTHS_RU[end.month]}"
    return f"{start.day:02d} {MONTHS_RU[start.month]}–{end.day:02d} {MONTHS_RU[end.month]}"


def _week_dates(start: date) -> list[date]:
    return [start + timedelta(days=i) for i in range(7)]


def _num(value: Any) -> float | None:
    try:
        if value in (None, "", "н/д"):
            return None
        number = float(str(value).replace(",", "."))
        return number if math.isfinite(number) else None
    except Exception:
        return None


def _fmt_num(value: float, digits: int = 0) -> str:
    return f"{value:.0f}" if digits == 0 else f"{value:.{digits}f}"


def _safe_text(value: Any) -> str:
    text = html.escape(str(value or "").strip(), quote=False)
    low = text.lower()
    if any(phrase in low for phrase in FORBIDDEN_PHRASES):
        return ""
    return text


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _fetch_weather(start: date | None = None) -> dict[str, Any]:
    try:
        from weather import get_weekly_weather  # type: ignore
    except Exception:
        return {}
    start = start or _today()
    end = start + timedelta(days=6)
    out: dict[str, Any] = {}
    for city, coords in ISLAND_POINTS:
        try:
            payload = get_weekly_weather(
                *coords,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                tz_name=TZ_STR,
            ) or {}
        except Exception:
            payload = {}
        if isinstance(payload, dict):
            out[city] = payload
    return out


def _fetch_air() -> dict[str, Any]:
    try:
        from air import get_air_for_cities  # type: ignore

        return get_air_for_cities(ISLAND_POINTS) or {}
    except Exception:
        return {}


def _fetch_sea_temps() -> list[float]:
    temps: list[float] = []
    try:
        from air import get_sst  # type: ignore
    except Exception:
        return temps
    for _name, coords in SEA_POINTS:
        try:
            value = get_sst(*coords)
        except Exception:
            value = None
        if _weekly_number(value) is not None:
            temps.append(float(value))
    return temps


def _fetch_kp() -> tuple[float | None, str, int | None, str]:
    try:
        from air import get_kp  # type: ignore

        return get_kp()
    except Exception:
        return None, "н/д", None, "n/d"


# Weekly thresholds already in this Cyprus publisher; the two severe wind
# thresholds are the established Cyprus Hazard-Score forecast signals (not
# new scoring rules, official warnings, or spot-level marine permissions).
_WEEKLY_HOT_C = 33
_WEEKLY_UV_HIGH = 6
_WEEKLY_WIND_CAUTION_MS = 10
_WEEKLY_SEVERE_WIND_MS = 13
_WEEKLY_SEVERE_GUST_MS = 15
_WEEKLY_RAIN_PROB = 40
_WEEKLY_WMO_HAZARDS = {
    56: "ледяная морось", 57: "сильная ледяная морось",
    65: "сильный дождь", 66: "ледяной дождь", 67: "сильный ледяной дождь",
    75: "сильный снег", 82: "сильный ливень", 86: "сильный снежный ливень",
    95: "гроза", 96: "гроза с градом", 99: "гроза с градом",
}
_WEEKLY_WMO_CODES = ({0, 1, 2, 3, 45, 48, 51, 53, 55, 61, 63, 71, 73, 77, 80, 81, 85}
                     | set(_WEEKLY_WMO_HAZARDS))
_WEEKLY_CITY_RU = {"Limassol": "Лимассол", "Pafos": "Пафос", "Paralimni": "Паралимни",
                   "Larnaca": "Ларнака", "Nicosia": "Никосия", "Troodos": "Тродос"}
_WEEKLY_FIELDS = {
    "tmax": (("temperature_2m_max",), "temperature", {"°C", "celsius"}),
    "tmin": (("temperature_2m_min",), "temperature", {"°C", "celsius"}),
    "wind": (("wind_speed_10m_max", "windspeed_10m_max"), "wind_speed", {"m/s"}),
    "gust": (("wind_gusts_10m_max", "windgusts_10m_max"), "wind_speed", {"m/s"}),
    "rain_prob": (("precipitation_probability_max",), "precipitation_probability", {"%"}),
    "precip_sum": (("precipitation_sum",), "precipitation", {"mm"}),
    "code": (("weathercode", "weather_code"), None, {"wmo code", "wmo"}),
    "uv": (("uv_index_max",), None, {"", "index", "1"}),
}


def _weekly_number(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except (OverflowError, ValueError):
        return None


def _weekly_dates_and_meta(payload: dict[str, Any], start: date) -> tuple[list[str], dict[str, Any]]:
    """Use the real Open-Meteo weekly range contract; no timestamp truncation."""
    if not isinstance(payload, dict):
        return [], {}
    daily, meta = payload.get("daily"), payload.get("_weekly_meta")
    if not isinstance(daily, dict) or not isinstance(meta, dict):
        return [], {}
    expected = [d.isoformat() for d in _week_dates(start)]
    dates = daily.get("time", daily.get("date"))
    if (meta.get("provider") != "open-meteo"
            or meta.get("requested_start") != expected[0]
            or meta.get("requested_end") != expected[-1]
            or not isinstance(dates, list)
            or any(not isinstance(d, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) for d in dates)
            or ("time" in daily and "date" in daily and daily["time"] != daily["date"])
            or meta.get("returned_dates") != dates):
        return [], {}
    return dates, meta


def _weekly_field(payload: dict[str, Any], meta: dict[str, Any], key: str, count: int) -> list[Any]:
    aliases, normalized_key, allowed = _WEEKLY_FIELDS[key]
    daily = payload["daily"]
    series = [daily[name] for name in aliases if name in daily]
    if (not series or any(not isinstance(v, list) or len(v) != count for v in series)
            or any(v != series[0] or any(type(a) is bool or type(b) is bool
                    for a, b in zip(v, series[0])) for v in series[1:])):
        return [None] * count
    # Source units and normalized declarations must agree; conflicting aliases
    # are not silently preferred. UV and WMO have fixed Open-Meteo semantics.
    raw_units = payload.get("daily_units", {})
    source_units = meta.get("source_daily_units", {})
    normalized = meta.get("normalized_units", {})
    # Missing/malformed unrelated normalized units must not erase a WMO hazard.
    if normalized_key is not None and not all(isinstance(u, dict) for u in (raw_units, source_units, normalized)):
        return [None] * count
    declarations = [u[name] for u in (raw_units, source_units) if isinstance(u, dict)
                    for name in aliases if name in u]
    if normalized_key is not None and normalized_key in normalized:
        declarations.append(normalized[normalized_key])
    if ((normalized_key is not None and not declarations)
            or any(not isinstance(u, str) or u not in allowed for u in declarations)
            or (key == "code" and meta.get("weather_code_system") != "wmo")):
        return [None] * count
    result = []
    for value in series[0]:
        number = _weekly_number(value)
        if key == "code":
            result.append(value if type(value) is int and value in _WEEKLY_WMO_CODES else None)
        elif (number is None or (key not in ("tmax", "tmin") and number < 0)
              or (key == "rain_prob" and number > 100)):
            result.append(None)
        else:
            result.append(number)
    return result


def _daily_rows(weather_payload: dict[str, Any], start: date) -> list[dict[str, Any]]:
    dates, meta = _weekly_dates_and_meta(weather_payload, start)
    if not dates:
        return []
    fields = {key: _weekly_field(weather_payload, meta, key, len(dates)) for key in _WEEKLY_FIELDS}
    rows = []
    for target in _week_dates(start):
        key = target.isoformat()
        if dates.count(key) != 1:
            continue
        index = dates.index(key)
        row = {"date": target, **{name: values[index] for name, values in fields.items()}}
        # Never turn an internally contradictory pair into an island extreme.
        if row["tmax"] is not None and row["tmin"] is not None and row["tmax"] < row["tmin"]:
            row["tmax"] = row["tmin"] = None
        if row["wind"] is not None and row["gust"] is not None and row["gust"] < row["wind"]:
            # Keep the independently reported high wind/gust as a caution, but
            # don't mark the wind pair as complete or use it for historical delta.
            row["wind_conflict"] = True
        rows.append(row)
    return rows


def _weekly_rain_flag(row: dict[str, Any]) -> bool | None:
    probability, code = row.get("rain_prob"), row.get("code")
    if (probability is not None and probability >= _WEEKLY_RAIN_PROB) or code in RAIN_CODES:
        return True
    if probability is not None and code is not None and row.get("precip_sum") == 0:
        return False
    return None


def _weather_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def values(key):
        return [r[key] for r in rows if r.get(key) is not None]
    highs, lows, winds, gusts, uv, amounts = (values(key) for key in
        ("tmax", "tmin", "wind", "gust", "uv", "precip_sum"))
    return {
        "tmax_min": min(highs, default=None), "tmax_max": max(highs, default=None),
        "tmin_min": min(lows, default=None), "wind_max": max(winds, default=None),
        "gust_max": max(gusts, default=None), "wave_max": None,
        "uv_max": max(uv, default=None),
        # Sum across cities has no island-wide rainfall interpretation.
        "precipitation_sum_total": None,
        "rain": any(_weekly_rain_flag(r) is True for r in rows) or any(x > 0 for x in amounts),
        "fog": any(r.get("code") in (45, 48) for r in rows),
        "snow": any(r.get("code") in (71, 73, 75, 77, 85, 86) for r in rows),
    }


def _payload_weekly_coverage(payload: dict[str, Any], start: date) -> tuple[int, bool]:
    dates, meta = _weekly_dates_and_meta(payload, start)
    expected = [d.isoformat() for d in _week_dates(start)]
    return len(set(dates).intersection(expected)), (dates == expected and meta.get("coverage_complete") is True
                             and meta.get("coverage_days") == 7)


def _weather_payloads(weather_payload: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(weather_payload, dict):
        return []
    # A single point can contribute a caution, not complete island coverage.
    if isinstance(weather_payload.get("daily"), dict):
        return [weather_payload]
    return [weather_payload[name] for name, _ in ISLAND_POINTS
            if isinstance(weather_payload.get(name), dict)]


def _weather_metrics_for_payload(weather_payload: dict[str, Any], start: date) -> dict[str, Any]:
    names = {name for name, _ in ISLAND_POINTS}
    if not isinstance(weather_payload, dict):
        weather_payload = {}
    single = isinstance(weather_payload.get("daily"), dict)
    sources = [("отдельная точка", weather_payload)] if single else [
        (name, weather_payload[name]) for name, _ in ISLAND_POINTS if isinstance(weather_payload.get(name), dict)]
    rows = [dict(row, city=_WEEKLY_CITY_RU.get(city, city)) for city, payload in sources
            for row in _daily_rows(payload, start)]
    coverages = [_payload_weekly_coverage(payload, start) for _, payload in sources]
    calendar_complete = (not single and set(weather_payload) == names and len(sources) == len(names)
                         and all(complete for _, complete in coverages))
    metrics = _weather_metrics(rows)
    field_complete = {key: calendar_complete and len(rows) == 7 * len(names)
                      and all(row.get(key) is not None for row in rows) for key in _WEEKLY_FIELDS}
    conflict = any(r.get("wind_conflict") for r in rows)
    if conflict:
        field_complete["wind"] = field_complete["gust"] = False
    hazards = {}
    dated_hazards: dict[str, set[tuple[date, str]]] = {}
    def add(reason, row):
        hazards.setdefault(reason, set()).add(row["city"])
        dated_hazards.setdefault(reason, set()).add((row["date"], row["city"]))
    for row in rows:
        if row.get("code") in _WEEKLY_WMO_HAZARDS:
            add(_WEEKLY_WMO_HAZARDS[row["code"]], row)
        if row.get("gust") is not None and row["gust"] >= _WEEKLY_SEVERE_GUST_MS:
            add("сильные порывы", row)
        if row.get("wind") is not None and row["wind"] >= _WEEKLY_SEVERE_WIND_MS:
            add("сильный ветер", row)
    metrics.update(coverage_days=min((days for days, _ in coverages), default=0) if calendar_complete or len(sources)==len(names) else 0,
                   coverage_complete=calendar_complete, field_complete=field_complete,
                   evidence_state=("incomplete" if not calendar_complete else
                                   "complete" if all(field_complete.values()) and all(_weekly_rain_flag(r) is not None for r in rows) else "partial"),
                   hazards={reason: sorted(hazards[reason]) for reason in dict.fromkeys(
                       ["гроза с градом", "гроза", "ледяной дождь", "сильный ледяной дождь",
                        "сильные порывы", "сильный ветер", *_WEEKLY_WMO_HAZARDS.values()])
                        if reason in hazards},
                   wind_conflict=conflict, dated_hazards=dated_hazards, editorial_rows=rows,
                   editorial_city_count=len(names))
    return metrics


def _snapshot_weather_days(weather_payload: dict[str, Any], start: date) -> list[dict[str, Any]]:
    if not _weather_metrics_for_payload(weather_payload, start)["coverage_complete"]:
        return []
    city_rows = [_daily_rows(payload, start) for payload in _weather_payloads(weather_payload)]
    result = []
    for target in _week_dates(start):
        rows = [next(row for row in series if row["date"] == target) for series in city_rows]
        def extreme(key, fn):
            values = [r.get(key) for r in rows]
            return fn(values) if all(v is not None for v in values) else None
        rain = [_weekly_rain_flag(r) for r in rows]
        wind_conflict = any(r.get("wind_conflict") for r in rows)
        result.append({"date": target.isoformat(), "tmax": extreme("tmax", max), "tmin": extreme("tmin", min),
                       "wind": None if wind_conflict else extreme("wind", max),
                       "gust": None if wind_conflict else extreme("gust", max),
                       "rainy": True if any(v is True for v in rain) else False if all(v is False for v in rain) else None,
                       "precip_sum": None})
    return result


def _build_snapshot_candidate(start: date, weather_payload: dict[str, Any], sea_temps: list[float]) -> dict[str, Any] | None:
    metrics = _weather_metrics_for_payload(weather_payload, start)
    candidate = _make_weekly_snapshot(region=SNAPSHOT_REGION, week_start=start,
        weather_days=_snapshot_weather_days(weather_payload, start),
        weather_coverage_days=metrics["coverage_days"], weather_coverage_complete=metrics["coverage_complete"],
        sea_temps=sea_temps, expected_sea_samples=len(SEA_POINTS))
    if candidate is not None:
        candidate["weather_evidence_contract"] = WEATHER_EVIDENCE_CONTRACT_CY
    return candidate


def _weekly_json_safe(value: Any) -> Any:
    # Preserve the frozen-payload digest/validation contract: invalid JSON
    # numbers are missing evidence, not a reason to lose a warning-bearing post.
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, list):
        return [_weekly_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: _weekly_json_safe(item) for key, item in value.items()}
    return value


def _aggregate_air_data(air_data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(air_data, dict):
        return {}
    if any(key in air_data for key in ("aqi", "pm25", "pm10")):
        return air_data
    aggregated: dict[str, Any] = {}
    for key in ("aqi", "pm25", "pm10"):
        values = [
            _num(city_data.get(key))
            for city_data in air_data.values()
            if isinstance(city_data, dict)
        ]
        available = [value for value in values if value is not None]
        if available:
            aggregated[key] = max(available)
    return aggregated


_WEEKLY_INCOMPLETE_NOTICE = "Полный прогноз на все 7 дней пока не собран."
_WEEKLY_PARTIAL_NOTICE = "Часть погодных данных не подтверждена."


def _weekly_state(metrics: dict[str, Any]) -> str:
    if not metrics or metrics.get("coverage_complete") is False:
        return "incomplete"
    return metrics.get("evidence_state", "complete")


def _weekly_limit(metrics: dict[str, Any]) -> str:
    state = _weekly_state(metrics)
    return _WEEKLY_INCOMPLETE_NOTICE if state == "incomplete" else _WEEKLY_PARTIAL_NOTICE if state == "partial" else ""


def _weekly_at_least(metrics, key, threshold):
    value = _weekly_number(metrics.get(key))
    return value is not None and value >= threshold


def _weekly_cautions(metrics):
    return {
        "wind": _weekly_at_least(metrics, "gust_max", _WEEKLY_WIND_CAUTION_MS)
                or _weekly_at_least(metrics, "wind_max", _WEEKLY_SEVERE_WIND_MS),
        "heat": _weekly_at_least(metrics, "tmax_max", _WEEKLY_HOT_C),
        "uv": _weekly_at_least(metrics, "uv_max", _WEEKLY_UV_HIGH),
    }


def _editorial_date(target: date) -> str:
    return f"{target.day:02d}.{target.month:02d}"


def _editorial_points(points: set[tuple[date, str]]) -> str:
    grouped: dict[date, list[str]] = {}
    for day, city in sorted(points):
        grouped.setdefault(day, []).append(city)
    return "; ".join(f"{_editorial_date(day)}: {', '.join(cities)}" for day, cities in grouped.items())


def _walk_days(metrics: dict[str, Any]) -> list[str]:
    """Compare only complete day-level land evidence. Never infer marine windows."""
    if not metrics.get("coverage_complete"):
        return []
    by_day: dict[date, list[dict[str, Any]]] = {}
    for row in metrics.get("editorial_rows", []):
        by_day.setdefault(row["date"], []).append(row)
    calm, difficult = [], []
    for day, rows in sorted(by_day.items()):
        if len(rows) != metrics["editorial_city_count"] or any(
            row.get("wind_conflict") or _weekly_rain_flag(row) is None
            or any(row.get(k) is None for k in ("gust", "wind", "tmax", "uv", "precip_sum", "code"))
            for row in rows
        ):
            continue
        wet = any(_weekly_rain_flag(row) or row["precip_sum"] > 0 for row in rows)
        gust, wind, hot, uv = (max(row[k] for row in rows) for k in ("gust", "wind", "tmax", "uv"))
        codes = {row["code"] for row in rows}
        if (
            codes <= {0, 1, 2, 3} and not wet and gust < _WEEKLY_WIND_CAUTION_MS
            and wind < _WEEKLY_SEVERE_WIND_MS and hot < _WEEKLY_HOT_C and uv < _WEEKLY_UV_HIGH
        ):
            calm.append(day)
        elif (
            wet or codes.intersection(_WEEKLY_WMO_HAZARDS)
            or codes.intersection({45, 48, 71, 73, 77, 85})
            or gust >= _WEEKLY_SEVERE_GUST_MS or wind >= _WEEKLY_SEVERE_WIND_MS
            or hot >= _WEEKLY_HOT_C or uv >= _WEEKLY_UV_HIGH
        ):
            difficult.append(day)
    if not calm or not difficult:
        return []
    return [
        "Для прогулок спокойнее по прогнозу: " + ", ".join(map(_editorial_date, calm)) + ".",
        "Условия для прогулок сложнее: " + ", ".join(map(_editorial_date, difficult)) + ". Проверь прогноз по маршруту перед выходом.",
    ]


def _main_background(metrics: dict[str, Any]) -> str:
    hazards = metrics.get("hazards", {})
    if hazards:
        first = next(iter(hazards))
        evidence = sorted(metrics.get("dated_hazards", {}).get(first, set()))
        # Keep the lead to one dated point; weather retains all affected locations.
        point = _editorial_points(set(evidence[:1]))
        return f"По прогнозу: {first}" + (f" ({point})." if point else ".")
    rows = metrics.get("editorial_rows", [])
    for label, key, predicate, unit in (
        ("жара", "tmax", lambda row: (row.get("tmax") or 0) >= _WEEKLY_HOT_C, "°C"),
        ("заметные порывы", "gust", lambda row: (row.get("gust") or 0) >= _WEEKLY_WIND_CAUTION_MS, " м/с"),
        ("осадки", "precip_sum", lambda row: _weekly_rain_flag(row) is True or (row.get("precip_sum") or 0) > 0, " мм"),
        ("высокий УФ", "uv", lambda row: (row.get("uv") or 0) >= _WEEKLY_UV_HIGH, ""),
        ("туман", None, lambda row: row.get("code") in (45, 48), ""),
        ("снег", None, lambda row: row.get("code") in (71, 73, 77, 85, 86), ""),
    ):
        matching = [row for row in rows if predicate(row)]
        if not matching:
            continue
        values = [row[key] for row in matching if key and row.get(key) is not None]
        if label == "осадки" and max(values, default=0) == 0:
            values = []
        peak = max(values) if values else None
        points = sorted({(row["date"], row["city"]) for row in matching if peak is None or row.get(key) == peak})
        value = f" до {peak:g}{unit}" if peak is not None else ""
        return f"По прогнозу: {label}{value} ({_editorial_points(set(points[:1]))})."
    if metrics.get("field_complete", {}).get("tmax"):
        return f"Днём по прогнозу: {metrics['tmax_min']:g}–{metrics['tmax_max']:g}°C."
    return _weekly_limit(metrics)


def _weather_line(metrics: dict[str, Any]) -> str:
    lines = [_weekly_limit(metrics)] if _weekly_limit(metrics) else []
    for reason, cities in metrics.get("hazards", {}).items():
        evidence = metrics.get("dated_hazards", {}).get(reason, set())
        detail = _editorial_points(set(sorted(evidence)[:1]))
        lines.append(f"По прогнозу: {reason} — {', '.join(cities)}" + (f" (например, {detail})." if detail and len(evidence) > 1 else f" ({detail})." if detail else "."))
    cautions = _weekly_cautions(metrics)
    if cautions["wind"]:
        if _weekly_at_least(metrics, "gust_max", _WEEKLY_WIND_CAUTION_MS):
            lines.append(f"Порывы по доступным данным до {metrics['gust_max']:g} м/с.")
        if _weekly_at_least(metrics, "wind_max", _WEEKLY_SEVERE_WIND_MS):
            lines.append(f"Ветер по доступным данным до {metrics['wind_max']:g} м/с.")
    if metrics.get("rain"):
        lines.append("В прогнозе есть сигнал осадков.")
    if cautions["heat"]:
        lines.append(f"Жара по прогнозу: местами до {metrics['tmax_max']:g}°C.")
    if cautions["uv"]:
        lines.append(f"Высокий УФ по прогнозу: до {metrics['uv_max']:g}.")
    if metrics.get("fog"):
        lines.append("По прогнозу местами туман.")
    if metrics.get("snow"):
        lines.append("По прогнозу местами снег.")
    if metrics.get("wind_conflict"):
        lines.append("Данные ветра и порывов противоречат друг другу; нужна локальная проверка.")
    if metrics.get("field_complete", {}).get("tmax"):
        # Keep the existing parseable range for the optional photo projection.
        lines.append(f"Температура держится в диапазоне {_fmt_num(metrics['tmax_min'])}–{_fmt_num(metrics['tmax_max'])}°C.")
    elif len(lines) > 1:
        lines.append("Дневная температура для всех городов и дат не подтверждена.")
    return "\n".join(lines) or _WEEKLY_PARTIAL_NOTICE


def _sea_line(sea_temps: list[float] | None) -> str:
    values = [float(x) for x in sea_temps or [] if _weekly_number(x) is not None]
    if values:
        low, high = min(values), max(values)
        # E1: a water-temperature snapshot is not a time-of-day recommendation.
        if round(low) == round(high):
            return f"Средняя вода около {_fmt_num(sum(values) / len(values))}°C — снимок на момент составления."
        return f"Средняя вода {_fmt_num(low)}–{_fmt_num(high)}°C — снимок на момент составления."
    return "Данные по воде обновятся ближе к неделе."


def _water_sport_lines(metrics: dict[str, Any]) -> list[str]:
    # Island-wide daily maxima do not establish local wave, direction or time
    # alignment. These exact routine lines are also the photo source contract.
    return [
        "SUP: безопасность по спотам и времени не подтверждена; выход без локальной проверки не планировать.",
        "Кайт/винг: подходящие окна по спотам не подтверждены; порывы и направление проверить до выхода.",
        "Серф: окна не подтверждены; то же для виндсёрфа — проверить ветер и волну на месте.",
    ]


def _air_line(air_data: dict[str, Any]) -> tuple[str, bool]:
    aqi = _num(air_data.get("aqi"))
    pm25 = _num(air_data.get("pm25"))
    pm10 = _num(air_data.get("pm10"))
    parts: list[str] = []
    if aqi is not None:
        label = "низкий" if aqi <= 50 else "умеренный" if aqi <= 100 else "высокий" if aqi <= 150 else "очень высокий"
        parts.append(f"AQI {_fmt_num(aqi)} ({label})")
    pm: list[str] = []
    if pm25 is not None:
        pm.append(f"PM₂.₅ {_fmt_num(pm25)}")
    if pm10 is not None:
        pm.append(f"PM₁₀ {_fmt_num(pm10)}")
    if pm:
        parts.append(" / ".join(pm))
    poor = (aqi is not None and aqi >= 100) or (pm25 is not None and pm25 >= 20) or (pm10 is not None and pm10 >= 50)
    if not parts:
        return "Текущий снимок воздуха: данных пока нет.", False
    line = "Текущий снимок воздуха: " + " • ".join(parts) + "."
    if poor:
        line += " Воздух неидеален: активность на улице короче, окна лучше закрывать в часы пыли/дымки."
    return line, poor


def _space_line(kp_tuple: tuple[Any, ...] | None) -> tuple[str, bool]:
    kp = _num(kp_tuple[0]) if kp_tuple else None
    if kp is None:
        return "Текущий снимок Kp: данных пока нет; это не прогноз на всю неделю.", False
    if kp >= 5:
        return f"Сейчас Kp {kp:.1f}: фон повышен; это текущий снимок, а не прогноз на всю неделю.", True
    if kp >= 4:
        return f"Сейчас Kp {kp:.1f}: фон умеренно повышен; это текущий снимок, а не прогноз на всю неделю.", True
    return f"Сейчас Kp {kp:.1f}: фон спокойный; это текущий снимок, а не прогноз на всю неделю.", False


def _parse_voc_part(value: Any) -> tuple[str | None, str | None]:
    text = _safe_text(value)
    iso = re.search(r"\b\d{4}-(\d{1,2})-(\d{1,2})[T\s]+(\d{1,2}:\d{2})", text)
    if iso:
        month, day, time = iso.groups()
        return f"{int(day):02d}.{int(month):02d}", time
    match = re.search(r"\b(?:(\d{1,2})[./](\d{1,2})\s+)?(\d{1,2}:\d{2})", text)
    if not match:
        return None, None
    day, month, time = match.groups()
    if day and month:
        return f"{int(day):02d}.{int(month):02d}", time
    return None, time


def _format_voc_interval(day: date, start_raw: Any, end_raw: Any) -> str:
    default_date = f"{day.day:02d}.{day.month:02d}"
    start_date, start_time = _parse_voc_part(start_raw)
    end_date, end_time = _parse_voc_part(end_raw)
    if not start_time or not end_time:
        return ""
    start_date = start_date or default_date
    end_date = end_date or start_date
    start_label = f"{start_date} {start_time}"
    end_label = end_time if end_date == start_date else f"{end_date} {end_time}"
    return f"{start_label}–{end_label}"


def _calendar_days(lunar_data: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(lunar_data, dict):
        return {}
    days = lunar_data.get("days")
    return days if isinstance(days, dict) else lunar_data


def _load_lunar_calendar(path: Path = Path("lunar_calendar.json")) -> dict[str, Any]:
    data = _load_json(path)
    return data if isinstance(data, dict) else {}


def _load_astro_events(start: date, paths: list[Path] | None = None) -> list[dict[str, Any]]:
    if paths is None:
        paths = [
            Path("data") / "astro_events_monthly.json",
            Path("data") / f"astro_events_{start.year}_{start.month:02d}.json",
        ]
    events: list[dict[str, Any]] = []
    week = {d.isoformat() for d in _week_dates(start)}
    for path in paths:
        data = _load_json(path)
        if not isinstance(data, list):
            continue
        for item in data:
            if isinstance(item, dict) and str(item.get("date", ""))[:10] in week:
                title = _safe_text(item.get("title"))
                tone = _safe_text(item.get("tone"))
                advice = _safe_text(item.get("advice"))
                if title:
                    events.append({"date": str(item.get("date"))[:10], "title": title, "tone": tone, "advice": advice})
    return events


def _lunar_lines(start: date, lunar_data: dict[str, Any] | None, astro_events: list[dict[str, Any]]) -> list[str]:
    days = _calendar_days(lunar_data)
    week = _week_dates(start)
    records = [(d, days.get(d.isoformat(), {})) for d in week if isinstance(days.get(d.isoformat(), {}), dict)]
    out: list[str] = []
    for d, rec in records:
        phase = str(rec.get("phase_name") or rec.get("phase") or "")
        low = phase.lower()
        if "полн" in low:
            out.append(f"🌕 {d.day:02d}.{d.month:02d}: Полнолуние.")
            break
        if "новол" in low:
            out.append(f"🌑 {d.day:02d}.{d.month:02d}: Новолуние.")
            break
    percents = [
        (day, _num(rec.get("percent", rec.get("illumination"))))
        for day, rec in records
    ]
    percents = [(day, p) for day, p in percents if p is not None and 0 <= p <= 100]
    if percents:
        first_day, first = percents[0]
        last_day, last = percents[-1]
        first_label = f"{_editorial_date(first_day)}: примерно {_fmt_num(first)}%"
        last_label = f"; {_editorial_date(last_day)}: примерно {_fmt_num(last)}%" if last_day != first_day else ""
        out.append(f"✨ Освещённость Луны: {first_label}{last_label}.")
    voc = []
    for d, rec in records:
        raw = rec.get("void_of_course") or rec.get("voc")
        if isinstance(raw, dict) and raw.get("start") and raw.get("end"):
            interval = _format_voc_interval(d, raw["start"], raw["end"])
            if interval:
                voc.append(interval)
    if voc:
        out.append("⚫️ VoC: " + "; ".join(voc[:2]) + ".")
    for event in astro_events[:2]:
        tail = "; ".join(x for x in (event.get("tone"), event.get("advice")) if x)
        out.append(f"🪐 {event['date'][8:10]}.{event['date'][5:7]}: {event['title']}" + (f" — {tail}." if tail else "."))
    return out[:4]


def _plan_lines(metrics: dict[str, Any], poor_air: bool, elevated_kp: bool, lunar_lines: list[str]) -> list[str]:
    # E1: no time-of-day water windows and no Kp/VoC scheduling advice.
    state = _weekly_state(metrics)
    hazards = bool(metrics.get("hazards"))
    cautions = _weekly_cautions(metrics)
    lines = []
    if hazards:
        lines.append("• при опасных явлениях отложить прогулки и выходы на воду; проверить актуальные предупреждения;")
    if state == "incomplete":
        lines.append("• ориентироваться на ежедневные прогнозы: полный недельный прогноз пока не собран;")
    if cautions["wind"]:
        lines.append("• оставлять буфер на дорогу и проверять ветер перед выходом;")
    if metrics.get("rain") or metrics.get("fog") or metrics.get("snow"):
        lines.append("• проверять дорожные условия и актуальные прогнозы по маршруту;")
    if cautions["heat"]:
        lines.append("• при жаре сокращать нагрузку, пить воду и делать паузы в тени;")
    if cautions["uv"]:
        lines.append("• в дневные часы учитывать высокий UV: вода, SPF и тень;")
    if poor_air:
        lines.append("• при пыли/дымке сокращать активность на улице;")
    if not hazards:
        lines.append("• выход на воду — только по фактическому ветру и волне на месте.")
    return lines


# _lunar_lines() falls back to this line when there is no lunar data; it is not evidence.
_LUNAR_NO_DATA_LINE = "Лунный фон недели спокойный: планируй важное без спешки и оставляй буфер."


def _weekly_hashtags(sea_temps: list[float] | None, poor_air: bool, kp_tuple: tuple[Any, ...] | None,
                     lunar_lines: list[str]) -> str:
    """E1 taxonomy: fixed region/rubric tags plus section tags backed by present data."""
    tags = ["#Кипр", "#Погода", "#ВайбНедели"]
    if any(isinstance(x, (int, float)) for x in sea_temps or []):
        tags.append("#Море")
    if poor_air:
        tags.append("#КачествоВоздуха")
    if kp_tuple and _num(kp_tuple[0]) is not None:  # same test as the Kp section
        tags.append("#Космопогода")
    if any(line != _LUNAR_NO_DATA_LINE for line in lunar_lines or []):
        tags.append("#АстроРитм")
    return " ".join(tags[:6])


def build_weekly_forecast(
    start: date | None = None,
    *,
    weather_payload: dict[str, Any] | None = None,
    air_data: dict[str, Any] | None = None,
    sea_temps: list[float] | None = None,
    kp_tuple: tuple[Any, ...] | None = None,
    lunar_data: dict[str, Any] | None = None,
    astro_events_paths: list[Path] | None = None,
    delta_lines: list[str] | None = None,
) -> str:
    start = start or _today()
    weather_payload = weather_payload if weather_payload is not None else _fetch_weather(start)
    air_data = air_data if air_data is not None else _fetch_air()
    sea_temps = sea_temps if sea_temps is not None else _fetch_sea_temps()
    kp_tuple = kp_tuple if kp_tuple is not None else _fetch_kp()
    lunar_data = lunar_data if lunar_data is not None else _load_lunar_calendar()
    astro_events = _load_astro_events(start, astro_events_paths)

    metrics = _weather_metrics_for_payload(weather_payload or {}, start)
    air, poor_air = _air_line(_aggregate_air_data(air_data or {}))
    space, elevated_kp = _space_line(kp_tuple)
    lunar = _lunar_lines(start, lunar_data, astro_events)
    plan = _plan_lines(metrics, poor_air, elevated_kp, lunar)
    water_sport = _water_sport_lines(metrics)
    walk = _walk_days(metrics)
    weekly_meaning = ["", "🌿 Смысл недели", *walk] if walk else []
    lunar_section = ["", "🌙 Луна и астроритм (интерпретация)", *lunar] if lunar else []
    plan_section = ["", "✅ Как прожить неделю", *plan] if plan else []
    delta_section = ["", "↔️ К прошлому недельному прогнозу", *delta_lines] if delta_lines and metrics["coverage_complete"] else []

    lines = [
        f"🗓 Вайб недели: {_fmt_week_range(start)}",
        "",
        "✨ Главный фон недели",
        _main_background(metrics),
        *weekly_meaning,
        "",
        "🌦 Погода",
        _weather_line(metrics),
        "",
        "🌊 Море",
        _sea_line(sea_temps),
        "",
        "🏄 Вода и спорт",
        *water_sport,
        "",
        "🏭 Воздух сейчас",
        air,
        "",
        "🧲 Космопогода сейчас",
        space,
        *lunar_section,
        *delta_section,
        *plan_section,
        "",
        _weekly_hashtags(sea_temps, poor_air, kp_tuple, lunar),
    ]
    text = "\n".join(lines).strip()
    for phrase in FORBIDDEN_PHRASES:
        text = re.sub(re.escape(phrase), "", text, flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", text)


async def _send(
    text: str, chat_id: str, start: date, *, snapshot_candidate: dict[str, Any] | None = None,
    production_snapshot_out: Path | None = None, production_chat_id: str = "",
    trusted_weather: dict[str, Any] | None = None,
) -> int | None:
    from telegram import Bot, constants  # type: ignore
    token=os.getenv("TELEGRAM_TOKEN","").strip()
    if not token: raise SystemExit("TELEGRAM_TOKEN is not set")
    destination=int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id
    bot=Bot(token=token)

    # Operational receipts only. No token, destination, forecast text or photo paths.
    # A Telegram message_id is API receipt evidence, NOT proof of public visibility.
    def observe_render(cover: dict[str, Any]) -> str:
        # Observability itself must never block a previously renderable cover.
        renderer, variant = "unknown", "none"
        try:
            from weekly_cover import RENDERER_VERSION as legacy_version
            from weekly_photo_cover_cy import RENDERER_VERSION as photo_version
            from weekly_architecture_cover_cy import RENDERER_VERSION as landmark_version
            version=cover.get("renderer_version") if isinstance(cover,dict) else None
            renderer=("photo" if version==photo_version else
                      "legacy" if version==legacy_version else
                      "landmark" if version==landmark_version else "unknown")
            if renderer=="photo" and cover.get("variant") in ("neutral", "sunny", "overcast"):
                variant=cover["variant"]
        except Exception:
            renderer, variant = "unknown", "none"
        print(f"WEEKLY_COVER_OBS event=render_ok renderer={renderer} variant={variant}")
        return renderer

    def observe_photo_payload(cover: dict[str, Any], photo: Any, renderer: str) -> None:
        # Best-effort inspection of the same local file via an independent handle.
        # Do not consume the upload stream, alter bytes, or veto an existing send.
        try:
            from PIL import Image
            from io import BytesIO

            size = os.fstat(photo.fileno()).st_size
            width = height = 0
            fmt = mode = "unknown"
            decode = "not_checked"
            geometry = "unknown"
            background = "unknown" if renderer == "legacy" else "not_applicable"
            size_status = "ok" if 0 < size <= 10_000_000 else "outside_limit"
            if size_status == "ok":
                with Path(cover["path"]).open("rb") as probe:
                    if not os.path.samestat(os.fstat(probe.fileno()), os.fstat(photo.fileno())):
                        raise ValueError("inspection file changed")
                    raw = probe.read(10_000_001)
                if len(raw) != size:
                    raise ValueError("inspection size changed")
                try:
                    with Image.open(BytesIO(raw)) as image:
                        width, height = image.size
                        fmt = image.format if image.format in ("PNG", "JPEG", "WEBP", "GIF") else "other"
                        mode = image.mode if image.mode in ("RGB", "RGBA", "L", "P", "CMYK") else "other"
                        geometry = ("ok" if min(width, height) > 0 and width + height <= 10_000
                                    and max(width, height) <= 20 * min(width, height) else "outside_limit")
                        image.verify()
                    if geometry == "ok":
                        with Image.open(BytesIO(raw)) as image:
                            image.load()
                            decode = "ok"
                            if renderer == "legacy" and fmt == "PNG":
                                role = image.info.get("background_role")
                                digest = image.info.get("background_asset_sha256")
                                if role == "editorial_architecture_not_weather" and isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
                                    background = "architecture"
                                elif role is None and digest is None:
                                    background = "gradient"
                except Exception:
                    decode = "failed"
            print(f"WEEKLY_COVER_OBS event=photo_payload renderer={renderer} bytes={size} "
                  f"format={fmt} mode={mode} width={width} height={height} "
                  f"decode={decode} size_status={size_status} geometry={geometry} background={background}")
        except Exception:
            print("WEEKLY_COVER_OBS event=photo_payload status=unavailable")

    def observe_bad_request(exc: Exception, phase: str) -> None:
        if phase != "send":
            return
        try:
            from telegram.error import BadRequest
            if not isinstance(exc, BadRequest):
                return
            # Exact allowlist only: never emit Telegram-provided text or fields.
            categories = {
                "photo_invalid_dimensions": "dimensions",
                "image_process_failed": "image_processing",
                "file is too big": "file_size",
                "request entity too large": "file_size",
                "file must be non-empty": "empty_file",
                "photo must be non-empty": "empty_file",
                "media_empty": "empty_file",
                "there is no photo in the request": "missing_photo",
                "wrong file identifier/http url specified": "file_reference",
                "caption is too long": "caption_length",
                "chat not found": "destination",
                "not enough rights to send photos": "permissions",
            }
            reason = categories.get(str(exc).strip().casefold(), "unknown")
            print(f"WEEKLY_COVER_OBS event=photo_bad_request reason={reason}", file=sys.stderr)
        except Exception:
            # Diagnostics must never disrupt authoritative text/snapshot handling.
            return

    def observe_photo_receipt(response: Any, renderer: str) -> None:
        try:
            photo_message_id=getattr(response,"message_id",None)
        except Exception:
            photo_message_id=None
        if type(photo_message_id) is int and photo_message_id>0:
            print(f"WEEKLY_COVER_OBS event=photo_receipt renderer={renderer} status=valid message_id={photo_message_id}")
        else:
            print(f"WEEKLY_COVER_OBS event=photo_receipt renderer={renderer} status=missing")

    if os.getenv("WEEKLY_PHOTO_COVER_ENABLED", "0").strip() == "1":
        # ON path: fully deliver authoritative warning-bearing text BEFORE photo.
        # A failing/ambiguous send_message must not trigger any image send/retry.
        try:
            message=await bot.send_message(chat_id=destination,text=text,parse_mode=constants.ParseMode.HTML,disable_web_page_preview=True)
        except Exception as exc:
            print(f"WEEKLY_COVER_OBS event=photo_skipped reason=text_send_exception error_type={type(exc).__name__}",file=sys.stderr)
            raise
        message_id=getattr(message,"message_id",None)
        if not (isinstance(message_id,int) and not isinstance(message_id,bool) and message_id>0):
            # Unknown text delivery receipt: do not send a comforting image.
            print("WEEKLY_COVER_OBS event=photo_skipped reason=text_receipt_missing")
            return None
        print(f"WEEKLY_COVER_OBS event=text_receipt status=valid message_id={message_id}")
        if (snapshot_candidate is not None and production_snapshot_out is not None and str(production_chat_id).strip()
            and str(chat_id)==str(production_chat_id)):
            write_snapshot_atomic(production_snapshot_out,finalize_snapshot(snapshot_candidate,message_id))
            print(f"WEEKLY_SNAPSHOT: {production_snapshot_out}")
        phase="render"
        try:
            cover=render_weekly_cover(text,start=start,output_path=Path("weekly_cover.png"),trusted_weather=trusted_weather)
            renderer=observe_render(cover)
            phase="open"
            with Path(cover["path"]).open("rb") as photo:
                observe_photo_payload(cover, photo, renderer)
                phase="send"
                print(f"WEEKLY_COVER_OBS event=photo_attempt renderer={renderer}")
                result=await bot.send_photo(chat_id=destination,photo=photo,caption=f"Вайб недели: {_fmt_week_range(start)}")
                observe_photo_receipt(result,renderer)
        except Exception as exc:
            # Avoid leaking Telegram exception text; text/snapshot remain authoritative.
            print(f"WEEKLY_COVER_OBS event=photo_error phase={phase} error_type={type(exc).__name__}",file=sys.stderr)
            observe_bad_request(exc, phase)
        return message_id
    phase="render"
    try:
        cover=render_weekly_cover(text,start=start,output_path=Path("weekly_cover.png"))
        renderer=observe_render(cover)
        phase="open"
        with Path(cover["path"]).open("rb") as photo:
            observe_photo_payload(cover, photo, renderer)
            phase="send"
            print(f"WEEKLY_COVER_OBS event=photo_attempt renderer={renderer}")
            result=await bot.send_photo(chat_id=destination,photo=photo,caption=f"Вайб недели: {_fmt_week_range(start)}")
            observe_photo_receipt(result,renderer)
    except Exception as exc:
        print(f"WEEKLY_COVER_OBS event=photo_error phase={phase} error_type={type(exc).__name__}",file=sys.stderr)
        observe_bad_request(exc, phase)
    message=await bot.send_message(chat_id=destination,text=text,parse_mode=constants.ParseMode.HTML,disable_web_page_preview=True)
    message_id=getattr(message,"message_id",None)
    if (snapshot_candidate is not None and production_snapshot_out is not None and str(production_chat_id).strip()
        and str(chat_id)==str(production_chat_id) and isinstance(message_id,int) and not isinstance(message_id,bool) and message_id>0):
        write_snapshot_atomic(production_snapshot_out,finalize_snapshot(snapshot_candidate,message_id))
        print(f"WEEKLY_SNAPSHOT: {production_snapshot_out}")
    return message_id if isinstance(message_id,int) and not isinstance(message_id,bool) else None

def _prepared_digest(payload: dict[str, Any]) -> str:
    raw=json.dumps(payload,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _save_prepared_weekly(path: Path, start: date, text: str,
                          weather: dict[str, Any], candidate: dict[str, Any] | None) -> None:
    """One-run preview/send handoff; SHA detects accidental corruption, not authorship."""
    payload={"version":1,"week_start":start.isoformat(),
             "built_utc":datetime.now(timezone.utc).isoformat(),
             "text":text,"weather":weather,"candidate":candidate}
    record={"payload":payload,"sha256":_prepared_digest(payload)}
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(path.suffix+".tmp")
    tmp.write_text(json.dumps(record,ensure_ascii=False,allow_nan=False),encoding="utf-8")
    os.replace(tmp,path)


def _load_prepared_weekly(path: Path, start: date) -> tuple[str,dict[str, Any],dict[str, Any]|None]:
    if not path.is_file() or path.stat().st_size > 4_000_000:
        raise ValueError("weekly prepared payload missing/oversized")
    obj=json.loads(path.read_text(encoding="utf-8"))
    payload=obj.get("payload") if isinstance(obj,dict) else None
    if not isinstance(payload,dict) or obj.get("sha256")!=_prepared_digest(payload):
        raise ValueError("weekly prepared payload changed")
    if payload.get("version")!=1 or payload.get("week_start")!=start.isoformat():
        raise ValueError("weekly prepared date/version mismatch")
    built=datetime.fromisoformat(payload["built_utc"])
    age=(datetime.now(timezone.utc)-built.astimezone(timezone.utc)).total_seconds()
    if built.utcoffset() is None or not (0<=age<=1200):
        raise ValueError("weekly prepared payload expired")
    text,weather,candidate=payload.get("text"),payload.get("weather"),payload.get("candidate")
    if not isinstance(text,str) or not text.startswith("🗓 Вайб недели:") or not isinstance(weather,dict):
        raise ValueError("weekly prepared payload invalid")
    if candidate is not None and not isinstance(candidate,dict):
        raise ValueError("weekly prepared snapshot invalid")
    return text,weather,candidate


async def main() -> None:
    parser=argparse.ArgumentParser(description="Build/send weekly Cyprus VayboMeter forecast")
    parser.add_argument("--date",default="",help="Week start date, YYYY-MM-DD. Defaults to today.")
    parser.add_argument("--send",action="store_true")
    parser.add_argument("--chat-id",default=os.getenv("CHANNEL_ID",""))
    parser.add_argument("--cover-out",default="",help="Optional path for a deterministic weekly cover preview.")
    parser.add_argument("--production-snapshot-out",default="",help="Write authoritative WeeklySnapshot only after successful production text send.")
    parser.add_argument("--prepared-out", default="", help="Save this week's reviewed payload for the same job only.")
    parser.add_argument("--prepared-in", default="", help="Send exactly the previewed forecast without refetching.")
    args=parser.parse_args()
    if args.prepared_in and args.prepared_out:
        raise SystemExit("Prepared input and output cannot be used together")
    start=datetime.strptime(args.date,"%Y-%m-%d").date() if args.date else _today()
    if args.prepared_in:
        text, weather_payload, candidate = _load_prepared_weekly(Path(args.prepared_in), start)
    else:
        weather_payload=_weekly_json_safe(_fetch_weather(start)); air_data=_fetch_air(); sea_temps=_fetch_sea_temps(); kp_tuple=_fetch_kp(); lunar_data=_load_lunar_calendar()
        candidate=_build_snapshot_candidate(start,weather_payload,sea_temps)
        previous=load_snapshot_file(Path(os.getenv("WEEKLY_PREVIOUS_SNAPSHOT","weekly_snapshot_state/previous.json")),
            region=SNAPSHOT_REGION,expected_week_start=(start-timedelta(days=7)).isoformat())
        delta_lines=derive_delta_lines(candidate,previous,region=SNAPSHOT_REGION) if candidate else []
        text=build_weekly_forecast(start,weather_payload=weather_payload,air_data=air_data,sea_temps=sea_temps,kp_tuple=kp_tuple,
            lunar_data=lunar_data,delta_lines=delta_lines)
        if args.prepared_out:
            _save_prepared_weekly(Path(args.prepared_out), start, text, weather_payload, candidate)
    print(text)
    if args.cover_out:
        metadata=(render_weekly_cover(text,start=start,output_path=args.cover_out,trusted_weather=weather_payload)
                  if os.getenv("WEEKLY_PHOTO_COVER_ENABLED", "0").strip() == "1"
                  else render_weekly_cover(text,start=start,output_path=args.cover_out))
        print("WEEKLY_COVER: "+json.dumps(metadata,ensure_ascii=False,sort_keys=True))
    if args.send:
        if not args.chat_id: raise SystemExit("--chat-id or CHANNEL_ID is required for sending")
        await _send(text,args.chat_id,start,snapshot_candidate=candidate,
            production_snapshot_out=Path(args.production_snapshot_out) if args.production_snapshot_out else None,
            production_chat_id=os.getenv("CHANNEL_ID",""),trusted_weather=weather_payload)

if __name__=="__main__":
    asyncio.run(main())
