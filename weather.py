#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
weather.py — Open‑Meteo wrapper with caching + fallbacks (VayboMeter).

Goals:
- Single stable entrypoint: get_weather(lat, lon, tz_name=None, cache_ttl_sec=None)
- Resilient HTTP: retries + timeouts, graceful fallback to cached payload
- Normalized schema: {current, hourly, daily} and backward‑compatible aliases:
    * hourly: wind_speed_10m + windspeed_10m, wind_direction_10m + winddirection_10m,
              wind_gusts_10m + windgusts_10m, weather_code + weathercode
    * daily:  weather_code + weathercode
- Time strings are returned in ISO 8601 with timezone offset (safer parsing with pendulum).
  Original Open‑Meteo "local" times are preserved in *_local fields.

Env (optional):
  OPEN_METEO_URL            default: https://api.open-meteo.com/v1/forecast
  WEATHER_TIMEOUT_SEC       default: 12
  WEATHER_RETRIES           default: 2   (additional attempts after the first)
  WEATHER_RETRY_BACKOFF     default: 1.6
  WEATHER_CACHE_TTL_SEC     default: 1800
  WEATHER_TZ_DEFAULT        default: "auto"
  WEATHER_DEBUG             default: 0/1

This module is intentionally dependency-light:
- uses requests if installed, otherwise urllib
- uses pendulum if installed, otherwise keeps times as returned by Open‑Meteo
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from visibility_context import (
    CyprusVisibilityContext,
    build_cyprus_visibility_line,
    get_cyprus_visibility_context,
    visibility_air_penalty,
    visibility_diagnostics,
)

try:
    import requests  # type: ignore
except Exception:
    requests = None  # type: ignore

try:
    import pendulum  # type: ignore
except Exception:
    pendulum = None  # type: ignore


LOG = logging.getLogger(__name__)
if not LOG.handlers:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


OPEN_METEO_URL = (os.getenv("OPEN_METEO_URL") or "https://api.open-meteo.com/v1/forecast").strip()

TIMEOUT_SEC = float(os.getenv("WEATHER_TIMEOUT_SEC", "12") or "12")
RETRIES = int(os.getenv("WEATHER_RETRIES", "2") or "2")
BACKOFF = float(os.getenv("WEATHER_RETRY_BACKOFF", "1.6") or "1.6")
CACHE_TTL_SEC = int(os.getenv("WEATHER_CACHE_TTL_SEC", "1800") or "1800")

TZ_DEFAULT = (os.getenv("WEATHER_TZ_DEFAULT") or "auto").strip()
DEBUG = str(os.getenv("WEATHER_DEBUG", "")).strip().lower() in ("1", "true", "yes", "on")


CACHE_DIR = Path(".cache")
CACHE_DIR.mkdir(parents=True, exist_ok=True)


# ---------- Variables (attempted in order: most rich -> safer) ----------
HOURLY_FULL = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "visibility",
    "apparent_temperature",
    "precipitation_probability",
    "rain",
    "showers",
    "snowfall",
    "weather_code",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "pressure_msl",
    "uv_index",
    "uv_index_clear_sky",
    "thunderstorm_probability",
]

DAILY_FULL = [
    "temperature_2m_max",
    "temperature_2m_min",
    "weather_code",
    "sunrise",
    "sunset",
    "precipitation_sum",
    "rain_sum",
    "snowfall_sum",
    "precipitation_probability_max",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "wind_direction_10m_dominant",
    "uv_index_max",
    "uv_index_clear_sky_max",
    "relative_humidity_2m_min",
    "relative_humidity_2m_max",
]

# First fallback: drop "thunderstorm_probability" (can be unsupported in some configs).
HOURLY_NO_TSTORM = [v for v in HOURLY_FULL if v != "thunderstorm_probability"]

# Minimal safe set.
HOURLY_MIN = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "visibility",
    "weather_code",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "pressure_msl",
    "rain",
    "uv_index",
]

DAILY_MIN = [
    "temperature_2m_max",
    "temperature_2m_min",
    "weather_code",
    "sunrise",
    "sunset",
    "uv_index_max",
    "relative_humidity_2m_min",
    "relative_humidity_2m_max",
]


@dataclass(frozen=True)
class _AttemptSpec:
    hourly: List[str]
    daily: List[str]
    current_mode: str  # "current" or "current_weather"
    current_fields: Optional[List[str]] = None


CURRENT_FULL = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "visibility",
    "apparent_temperature",
    "weather_code",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "pressure_msl",
]

CURRENT_MIN = [
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "visibility",
    "apparent_temperature",
    "weather_code",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "pressure_msl",
]


ATTEMPTS: List[_AttemptSpec] = [
    _AttemptSpec(hourly=HOURLY_FULL, daily=DAILY_FULL, current_mode="current", current_fields=CURRENT_FULL),
    _AttemptSpec(hourly=HOURLY_NO_TSTORM, daily=DAILY_FULL, current_mode="current", current_fields=CURRENT_FULL),
    _AttemptSpec(hourly=HOURLY_MIN, daily=DAILY_MIN, current_mode="current", current_fields=CURRENT_MIN),
    # Compatibility: older "current_weather=true"
    _AttemptSpec(hourly=HOURLY_NO_TSTORM, daily=DAILY_FULL, current_mode="current_weather"),
    _AttemptSpec(hourly=HOURLY_MIN, daily=DAILY_MIN, current_mode="current_weather"),
]


# ---------- Cache helpers ----------
def _norm_coord(x: float) -> str:
    # stable key with 3 decimals (~100m)
    return f"{float(x):.3f}"


def _cache_path(lat: float, lon: float, tz_name: str) -> Path:
    key = f"weather_{_norm_coord(lat)}_{_norm_coord(lon)}_{tz_name.replace('/', '-')}.json"
    return CACHE_DIR / key


def _now_ts() -> int:
    return int(time.time())


def _read_cache(path: Path) -> Optional[Dict[str, Any]]:
    try:
        if not path.exists():
            return None
        obj = json.loads(path.read_text("utf-8"))
        if not isinstance(obj, dict):
            return None
        return obj
    except Exception:
        return None


def _write_cache(path: Path, payload: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _unwrap_cached(obj: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    """
    Cache schema:
      { "fetched_at": 1700000000, "data": {...} }
    """
    if not isinstance(obj, dict):
        return None, None
    fetched_at = obj.get("fetched_at")
    data = obj.get("data")
    if isinstance(fetched_at, (int, float)) and isinstance(data, dict):
        return data, int(fetched_at)
    # allow raw payload in cache (older)
    if isinstance(obj, dict) and ("hourly" in obj or "daily" in obj):
        return obj, None
    return None, None


# ---------- HTTP layer ----------
def _http_get_json(url: str, timeout_sec: float) -> Dict[str, Any]:
    if requests is not None:
        r = requests.get(url, timeout=timeout_sec, headers={"User-Agent": "VayboMeter/1.0"})
        r.raise_for_status()
        return r.json()
    with urllib.request.urlopen(url, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


def _build_url(
    lat: float,
    lon: float,
    tz_name: str,
    spec: _AttemptSpec,
    forecast_days: int = 8,
) -> str:
    params: Dict[str, Any] = {
        "latitude": float(lat),
        "longitude": float(lon),
        "timezone": tz_name or TZ_DEFAULT,
        "forecast_days": int(forecast_days),
        "hourly": ",".join(spec.hourly),
        "daily": ",".join(spec.daily),
    }

    if spec.current_mode == "current":
        params["current"] = ",".join(spec.current_fields or CURRENT_MIN)
    else:
        params["current_weather"] = "true"

    qs = urllib.parse.urlencode(params, safe=",:")
    return f"{OPEN_METEO_URL}?{qs}"


# ---------- Normalization ----------
def _localize_time_list(times: List[Any], tz_name: str) -> Tuple[List[str], List[str]]:
    """
    Returns (time_with_offset, time_local_original_str).
    If pendulum is unavailable, returns input strings for both.
    """
    local_strs = [str(t) for t in (times or []) if t is not None]
    if not local_strs:
        return [], []
    if pendulum is None:
        return local_strs, local_strs
    if not tz_name or tz_name == "auto":
        return local_strs, local_strs

    out: List[str] = []
    tz = pendulum.timezone(tz_name)
    for s in local_strs:
        try:
            dt = pendulum.parse(s, tz=tz)
            out.append(dt.to_iso8601_string())
        except Exception:
            out.append(s)
    return out, local_strs


def _ensure_aliases(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Add backward‑compatible key aliases without breaking original payload.
    """
    if not isinstance(payload, dict):
        return payload

    hourly = payload.get("hourly")
    if isinstance(hourly, dict):
        if "weather_code" in hourly and "weathercode" not in hourly:
            hourly["weathercode"] = hourly.get("weather_code")
        if "wind_speed_10m" in hourly and "windspeed_10m" not in hourly:
            hourly["windspeed_10m"] = hourly.get("wind_speed_10m")
        if "wind_direction_10m" in hourly and "winddirection_10m" not in hourly:
            hourly["winddirection_10m"] = hourly.get("wind_direction_10m")
        if "wind_gusts_10m" in hourly and "windgusts_10m" not in hourly:
            hourly["windgusts_10m"] = hourly.get("wind_gusts_10m")
        if "dewpoint_2m" in hourly and "dew_point_2m" not in hourly:
            hourly["dew_point_2m"] = hourly.get("dewpoint_2m")

    daily = payload.get("daily")
    if isinstance(daily, dict):
        if "weather_code" in daily and "weathercode" not in daily:
            daily["weathercode"] = daily.get("weather_code")

    cur = payload.get("current")
    curw = payload.get("current_weather")
    if cur is None and isinstance(curw, dict):
        payload["current"] = dict(curw)
    elif isinstance(cur, dict) and curw is None:
        payload["current_weather"] = dict(cur)

    if isinstance(cur, dict) and "dewpoint_2m" in cur and "dew_point_2m" not in cur:
        cur["dew_point_2m"] = cur.get("dewpoint_2m")

    return payload


def _resolve_tz_name(requested_tz: Optional[str], payload: Dict[str, Any]) -> str:
    """Resolve timezone name for normalization.

    If caller passes a concrete IANA tz name, use it.
    If caller passes None/""/"auto", attempt to use payload["timezone"].
    Otherwise return requested_tz (possibly "auto").
    """
    tz = (requested_tz or "").strip()
    if tz and tz.lower() != "auto":
        return tz
    p_tz = payload.get("timezone") if isinstance(payload, dict) else None
    if isinstance(p_tz, str) and p_tz.strip():
        return p_tz.strip()
    return tz or "auto"


def _normalize_times(payload: Dict[str, Any], tz_name: str) -> Dict[str, Any]:
    """
    Convert time-like fields to ISO strings with timezone offset (if possible),
    preserving original local time lists in *_local fields.
    """
    if not isinstance(payload, dict):
        return payload

    tz_eff = _resolve_tz_name(tz_name, payload)

    hourly = payload.get("hourly")
    if isinstance(hourly, dict):
        t = hourly.get("time") or []
        if isinstance(t, list) and t:
            t_off, t_local = _localize_time_list(t, tz_eff)
            if t_off:
                hourly["time_local"] = t_local
                hourly["time"] = t_off

    daily = payload.get("daily")
    if isinstance(daily, dict):
        for k in ("sunrise", "sunset"):
            v = daily.get(k)
            if isinstance(v, list) and v:
                v_off, v_local = _localize_time_list(v, tz_eff)
                if v_off:
                    daily[f"{k}_local"] = v_local
                    daily[k] = v_off

    cur = payload.get("current")
    if isinstance(cur, dict) and isinstance(cur.get("time"), str):
        # Some Open‑Meteo responses provide current.time.
        t_off, t_local = _localize_time_list([cur.get("time")], tz_eff)
        if t_off:
            cur["time_local"] = t_local[0]
            cur["time"] = t_off[0]
    return payload


def diagnose_cyprus_night_forecast(raw_body, *, capture, night_date, as_of, max_age_seconds):
    """Diagnostic-only entry point for original UTC Unix-time response bytes.

    Call before _normalize_times, never on a normalized forecast or daily
    aggregate. No fetch, cache read, fallback, or publication is performed.
    Legacy get_weather() and its time normalization are unchanged.
    """
    from tools.night_minimum_probe.forecast_window import diagnose_capture

    return diagnose_capture(raw_body, capture=capture, night_date=night_date,
                            as_of=as_of, max_age_seconds=max_age_seconds)


def _is_error_payload(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return True
    if obj.get("error") is True:
        return True
    if isinstance(obj.get("reason"), str) and obj.get("reason"):
        return True
    if "hourly" not in obj and "daily" not in obj and "current_weather" not in obj and "current" not in obj:
        return True
    return False


WEEKLY_DAILY_FIELDS = [
    "temperature_2m_max",
    "temperature_2m_min",
    "weather_code",
    "precipitation_probability_max",
    "precipitation_sum",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "uv_index_max",
]


def _weekly_expected_dates(start_date: str, end_date: str) -> list[str]:
    try:
        start = date.fromisoformat(str(start_date)[:10])
        end = date.fromisoformat(str(end_date)[:10])
    except (TypeError, ValueError):
        return []
    if (end - start).days != 6:
        return []
    return [(start + timedelta(days=offset)).isoformat() for offset in range(7)]


def _annotate_weekly_payload(
    payload: Dict[str, Any],
    *,
    start_date: str,
    end_date: str,
    provider: str = "open-meteo",
) -> Dict[str, Any]:
    out = dict(payload) if isinstance(payload, dict) else {}
    expected = _weekly_expected_dates(start_date, end_date)
    daily = out.get("daily") if isinstance(out.get("daily"), dict) else {}
    raw_dates = daily.get("time") or daily.get("date") or []
    returned_dates = [str(item)[:10] for item in raw_dates if item is not None] if isinstance(raw_dates, list) else []
    expected_set = set(expected)
    coverage_days = len(expected_set.intersection(returned_dates))
    coverage_complete = (
        len(expected) == 7
        and len(returned_dates) == 7
        and len(set(returned_dates)) == 7
        and returned_dates == expected
    )
    out["_weekly_meta"] = {
        "provider": provider,
        "requested_start": str(start_date)[:10],
        "requested_end": str(end_date)[:10],
        "returned_dates": returned_dates,
        "coverage_days": coverage_days,
        "coverage_complete": coverage_complete,
        "weather_code_system": "wmo",
        "source_daily_units": dict(out.get("daily_units") or {}),
        "normalized_units": {
            "temperature": "celsius",
            "wind_speed": "m/s",
            "precipitation": "mm",
            "precipitation_probability": "%",
        },
    }
    return out


def get_weekly_weather(
    lat: float,
    lon: float,
    *,
    start_date: str,
    end_date: str,
    tz_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch an exact weekly Open-Meteo range with explicit normalized units.

    This helper is intentionally separate from get_weather() so daily-post
    provider/cache semantics remain unchanged.
    """
    expected = _weekly_expected_dates(start_date, end_date)
    if len(expected) != 7:
        return _annotate_weekly_payload(
            {},
            start_date=start_date,
            end_date=end_date,
            provider="open-meteo",
        )

    tz_name_eff = (tz_name or TZ_DEFAULT or "auto").strip() or "auto"
    params: Dict[str, Any] = {
        "latitude": float(lat),
        "longitude": float(lon),
        "timezone": tz_name_eff,
        "start_date": expected[0],
        "end_date": expected[-1],
        "temperature_unit": "celsius",
        "wind_speed_unit": "ms",
        "precipitation_unit": "mm",
        "daily": ",".join(WEEKLY_DAILY_FIELDS),
    }
    url = f"{OPEN_METEO_URL}?{urllib.parse.urlencode(params, safe=',:')}"
    tries = 1 + max(0, RETRIES)
    for attempt in range(tries):
        try:
            obj = _http_get_json(url, timeout_sec=TIMEOUT_SEC)
            if _is_error_payload(obj):
                break
            normalized = _ensure_aliases(_normalize_times(obj, tz_name_eff))
            return _annotate_weekly_payload(
                normalized,
                start_date=expected[0],
                end_date=expected[-1],
                provider="open-meteo",
            )
        except Exception:
            if attempt < tries - 1:
                time.sleep(BACKOFF ** attempt)
    return _annotate_weekly_payload(
        {},
        start_date=expected[0],
        end_date=expected[-1],
        provider="open-meteo",
    )


# ---------- Public API ----------
def get_weather(
    lat: float,
    lon: float,
    tz_name: Optional[str] = None,
    cache_ttl_sec: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Fetch Open‑Meteo forecast payload for (lat, lon).

    Returns a dict that always tries to contain:
      - "hourly": {"time": [...], ...}
      - "daily":  {"time": [...], ...}
    plus "current"/"current_weather" when available.

    On network errors, returns cached payload if not too stale; otherwise {}.
    """
    tz_name_eff = (tz_name or TZ_DEFAULT or "auto").strip() or "auto"
    ttl = int(cache_ttl_sec) if isinstance(cache_ttl_sec, int) and cache_ttl_sec > 0 else CACHE_TTL_SEC

    cache_path = _cache_path(lat, lon, tz_name_eff)
    cached_obj = _read_cache(cache_path)
    cached_payload, cached_ts = _unwrap_cached(cached_obj) if cached_obj else (None, None)

    # Fast path: fresh cache
    if cached_payload is not None and isinstance(cached_ts, int):
        age = _now_ts() - cached_ts
        if 0 <= age <= ttl:
            if DEBUG:
                LOG.info("weather: cache hit %s (age=%ss)", cache_path.name, age)
            out = dict(cached_payload)
            out = _ensure_aliases(_normalize_times(out, tz_name_eff))
            out["_vaybometer_weather_meta"] = {"source": "cache_fresh", "age_sec": age}
            return out

    last_err: Optional[str] = None

    for attempt_idx, spec in enumerate(ATTEMPTS):
        url = _build_url(lat, lon, tz_name_eff, spec)
        tries = 1 + max(0, RETRIES)
        for t in range(tries):
            try:
                if DEBUG:
                    LOG.info("weather: fetch attempt=%s.%s", attempt_idx + 1, t + 1)
                obj = _http_get_json(url, timeout_sec=TIMEOUT_SEC)
                if _is_error_payload(obj):
                    last_err = f"api_error:{obj.get('reason') or 'unknown'}"
                    if DEBUG:
                        LOG.warning("weather: api error payload (%s)", last_err)
                    break  # move to next spec
                obj2 = _ensure_aliases(_normalize_times(obj, tz_name_eff))
                _write_cache(cache_path, {"fetched_at": _now_ts(), "data": obj2})
                return {**obj2, "_vaybometer_weather_meta": {"source": "live", "age_sec": 0}}
            except Exception as e:
                last_err = str(e)
                if t < tries - 1:
                    time.sleep(BACKOFF ** t)
                else:
                    if DEBUG:
                        LOG.warning("weather: fetch failed (spec=%s, err=%s)", attempt_idx + 1, e)

    # Emergency: only bounded timestamped cache is acceptable.
    if cached_payload is not None and isinstance(cached_ts, int):
        age = _now_ts() - cached_ts
        if 0 <= age <= 24 * 3600:
            if DEBUG:
                LOG.warning("weather: using stale cache (%s), age=%ss, last_err=%s", cache_path.name, age, last_err)
            out = dict(cached_payload)
            out = _ensure_aliases(_normalize_times(out, tz_name_eff))
            out["_vaybometer_weather_meta"] = {"source": "cache_stale", "age_sec": age}
            return out

    if DEBUG:
        LOG.error("weather: no data (last_err=%s)", last_err)
    return {}

def _daily_index_for_date(daily_times: Any, target_date: Any, tz_name: str) -> Optional[int]:
    """
    Возвращает индекс в daily['time'] для target_date (pendulum.Date или YYYY-MM-DD).
    Работает и без pendulum.
    """
    if not isinstance(daily_times, list) or not daily_times:
        return None

    # target_date as 'YYYY-MM-DD'
    if isinstance(target_date, str):
        target_key = target_date[:10]
    else:
        # pendulum.Date or date-like
        try:
            target_key = target_date.to_date_string()  # pendulum.Date
        except Exception:
            try:
                target_key = str(target_date)[:10]
            except Exception:
                return None

    # daily times can be 'YYYY-MM-DD' or ISO
    for i, t in enumerate(daily_times):
        if t is None:
            continue
        s = str(t)
        if not s:
            continue
        if s[:10] == target_key:
            return i

    # fallback: if no match, use 1 for tomorrow-ish, else 0
    return None


def save_cyprus_visibility_diagnostics(
    context: CyprusVisibilityContext,
    *,
    post_type: str,
    fog_text_added: bool,
) -> None:
    try:
        root = Path(os.getenv("CY_VISIBILITY_DIAGNOSTICS_DIR", ".cache/cy_visibility_diagnostics"))
        root.mkdir(parents=True, exist_ok=True)
        target = root / f"{context.target_date or 'unknown'}-{post_type}.json"
        aqi_penalty = 0.8 if context.aqi is not None and context.aqi > 80 else 0.0
        data = visibility_diagnostics(
            context,
            aqi_penalty=aqi_penalty,
            fog_text_added=fog_text_added,
            fog_visual_rule=context.condition in {"dense_fog", "fog", "mist"},
        )
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        LOG.warning("Cyprus visibility diagnostics were not saved: %s", exc)


def load_cyprus_visibility_diagnostics(target_date: str, post_type: str) -> Optional[Dict[str, Any]]:
    try:
        root = Path(os.getenv("CY_VISIBILITY_DIAGNOSTICS_DIR", ".cache/cy_visibility_diagnostics"))
        path = root / f"{target_date}-{post_type}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def day_night_stats(lat: float, lon: float, tz: str = "auto", day_offset: int = 0) -> Dict[str, Any]:
    """
    Универсальная статистика по ДНЮ (max) и НОЧИ (min) для указанной даты.
    Возвращает минимум ключей, которые ожидает post_common.py:
      - t_day_max
      - t_night_min
    Дополнительно (если есть): sunrise, sunset, weathercode, uv_max.
    """
    tz_eff = (tz or "auto").strip() or "auto"

    payload = get_weather(lat, lon, tz_name=tz_eff) or {}
    daily = payload.get("daily") or {}
    if not isinstance(daily, dict):
        return {}

    times = daily.get("time") or daily.get("date") or []
    tmaxs = daily.get("temperature_2m_max") or []
    tmins = daily.get("temperature_2m_min") or []
    wc = daily.get("weathercode") or daily.get("weather_code") or []
    sunrise = daily.get("sunrise") or []
    sunset = daily.get("sunset") or []
    uvmax = daily.get("uv_index_max") or []

    # target date
    if pendulum is not None and tz_eff and tz_eff.lower() != "auto":
        try:
            tz_obj = pendulum.timezone(tz_eff)
            target = pendulum.today(tz_obj).add(days=int(day_offset)).date()
        except Exception:
            target = None
    else:
        target = None

    idx = None
    if target is not None:
        idx = _daily_index_for_date(times, target, tz_eff)

    # если pendulum нет/idx не нашли — используем day_offset как индекс (0=сегодня, 1=завтра)
    if idx is None:
        try:
            idx = int(day_offset)
        except Exception:
            idx = 0

    def _safe_f(arr, i) -> Optional[float]:
        try:
            if isinstance(arr, list) and 0 <= i < len(arr) and arr[i] is not None:
                return float(arr[i])
        except Exception:
            return None
        return None

    out: Dict[str, Any] = {}
    out["t_day_max"] = _safe_f(tmaxs, idx)
    out["t_night_min"] = _safe_f(tmins, idx)

    # дополнительные поля (не обязательны)
    try:
        if isinstance(sunrise, list) and 0 <= idx < len(sunrise):
            out["sunrise"] = sunrise[idx]
        if isinstance(sunset, list) and 0 <= idx < len(sunset):
            out["sunset"] = sunset[idx]
        if isinstance(wc, list) and 0 <= idx < len(wc):
            out["weathercode"] = wc[idx]
        if isinstance(uvmax, list) and 0 <= idx < len(uvmax):
            out["uv_max"] = uvmax[idx]
    except Exception:
        pass

    # если данных нет — вернём {}
    if out.get("t_day_max") is None and out.get("t_night_min") is None:
        return {}

    return out


def fetch_tomorrow_temps(lat: float, lon: float, tz: str = "auto") -> Tuple[Optional[float], Optional[float]]:
    """
    Совместимость со старым кодом: возвращает (t_day_max, t_night_min) на ЗАВТРА.
    """
    st = day_night_stats(lat, lon, tz=tz, day_offset=1) or {}
    return st.get("t_day_max"), st.get("t_night_min")


__all__ = [
    "CyprusVisibilityContext",
    "build_cyprus_visibility_line",
    "day_night_stats",
    "fetch_tomorrow_temps",
    "get_cyprus_visibility_context",
    "get_weather",
    "get_weekly_weather",
    "load_cyprus_visibility_diagnostics",
    "save_cyprus_visibility_diagnostics",
    "visibility_air_penalty",
]
