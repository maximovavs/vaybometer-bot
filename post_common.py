#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
post_common.py — VayboMeter (Кипр/универсальный).

Утро: человечный обзор «на СЕГОДНЯ» + 🌇 закат сегодня.
Вечер: два списка «на ЗАВТРА» (морские/континентальные) + 🌅 рассвет завтра.
Астроблок — короткий, «по-человечески». Космопогода/воздух — только утром.

Важно:
- Kp как в мировом чате (NOAA) — USE_WORLD_KP=1.
- Защита от перепутанных аргументов tz/mode.
- Терпимый парсер входных списков городов.
- ASTRO_OFFSET — сдвиг даты для астроблока (в днях, по умолчанию 0).
"""

from __future__ import annotations
import os, re, json, html, asyncio, logging, math, datetime as dt, random, imghdr, hashlib
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple, Optional, Sequence, Union

import pendulum
from telegram import Bot, constants

from utils        import compass, get_fact, kmh_to_ms
from weather      import (
    build_cyprus_visibility_line,
    day_night_stats,
    fetch_tomorrow_temps,
    get_cyprus_visibility_context,
    get_weather,
    save_cyprus_visibility_diagnostics,
)
from air          import get_air, get_air_for_cities, get_sst, get_solar_wind
from air          import (
    KP_OBSERVED_3H_URL,
    KP_SRC_OBSERVED_3H,
    get_kp_observed_3h,
    kp_g_scale,
    parse_noaa_kp_observed_3h,
    remember_kp_observed_3h,
)
from pollen       import get_pollen
from radiation    import get_radiation
from earthquakes  import build_cyprus_quake_line, get_recent_earthquakes_cyprus
from gpt          import gpt_blurb, gpt_complete
from world_en.imagegen import generate_astro_image
from image_prompt_cy   import build_cyprus_evening_prompt

try:
    import requests  # type: ignore
except Exception:
    requests = None  # type: ignore

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

# ────────────────────────── базовые константы ──────────────────────────
CY_LAT, CY_LON = 34.707, 33.022
PRIMARY_CITY_NAME = os.getenv("PRIMARY_CITY", "Limassol")

CACHE_DIR = Path(".cache")
CACHE_DIR.mkdir(exist_ok=True, parents=True)
USE_DAILY_LLM = os.getenv("DISABLE_LLM_DAILY", "").strip().lower() not in ("1", "true", "yes", "on")

# Kp-источник «как в мировом чате»
USE_WORLD_KP = os.getenv("USE_WORLD_KP", "1").strip().lower() in ("1", "true", "yes", "on")

# ───────────── UV (утро) ─────────────
# Показываем предупреждение только при UV >= 6 (по твоему правилу).
UV_WARN_MIN = float(os.getenv("UV_WARN_MIN", "6") or "6")

# ────────────────────────── HTML/utils ──────────────────────────
def _escape_html(s: str) -> str:
    return html.escape(str(s), quote=False)


def _sanitize_line(s: str, max_len: int = 140) -> str:
    s = " ".join(str(s).split())
    s = re.sub(r"(.)\1{3,}", r"\1\1\1", s)
    return (_escape_html(s[: max_len - 1]) + "…") if len(s) > max_len else _escape_html(s)


def _looks_gibberish(s: str) -> bool:
    if re.search(r"(.)\1{5,}", s):
        return True
    letters = re.findall(r"[A-Za-zА-Яа-яЁё]", s)
    return len(set(letters)) <= 2 and len("".join(letters)) >= 10


# ────────────────────────── русские названия городов ──────────────────────────
_RU_CITIES_MAP = {
    "limassol": "Лимассол",
    "lemessos": "Лимассол",
    "larnaca": "Ларнака",
    "larnaka": "Ларнака",
    "nicosia": "Никосия",
    "lefkosia": "Никосия",
    "paphos": "Пафос",
    "pafos": "Пафос",
    "paralimni": "Паралимни",
    "ayia napa": "Айя-Напа",
    "agia napa": "Айя-Напа",
    "aya napa": "Айя-Напа",
    "protaras": "Протарас",
    "troodos": "Тродос",
    "coral bay": "Корал-Бэй",
    "cape greco": "Кейп-Греко",
    "latchi": "Лачи",
    "governor's beach": "Пляж Говернора",
    "lady's mile": "Ледис-Майл",
    "curium": "Куриум",
    "kourion": "Куриум",
    "paramali": "Парамали",
    "pissouri": "Писсури",
    "avdimou": "Авдиму",
    "mazotos": "Мазотос",
    "kiti": "Кити",
    "mackenzie": "Маккензи",
    "ayia napa (nissi)": "Айя-Напа (Нисси)",
    "paphos (alykes)": "Пафос (Аликис)",
    "cape greco (konnos)": "Кейп-Греко (Коннос)",
}


def _ru_city(name: str) -> str:
    if not name:
        return name
    key = re.sub(r"\s+", " ", name).strip().lower()
    return _RU_CITIES_MAP.get(key, name if re.search(r"[А-Яа-яЁё]", name) else name.capitalize())


# ────────────────────────── водные активности/берег ──────────────────────────
KITE_WIND_GOOD_MIN = float(os.getenv("KITE_WIND_GOOD_MIN", "7"))
KITE_WIND_GOOD_MAX = float(os.getenv("KITE_WIND_GOOD_MAX", "12"))
KITE_GUST_RATIO_BAD = float(os.getenv("KITE_GUST_RATIO_BAD", "1.5"))
KITE_WAVE_WARN = float(os.getenv("KITE_WAVE_WARN", "2.5"))

SUP_WIND_GOOD_MAX = float(os.getenv("SUP_WIND_GOOD_MAX", "4"))
OFFSHORE_SUP_WIND_MIN = float(os.getenv("OFFSHORE_SUP_WIND_MIN", "5"))
SUP_WAVE_GOOD_MAX = float(os.getenv("SUP_WAVE_GOOD_MAX", "0.6"))
SUP_GUST_CAUTION_MIN = 12.0
SUP_GUST_STOP_MIN = 15.0
SUP_TARGET_HOUR = 12
SUP_SAMPLE_MAX_OFFSET_MINUTES = 90
SURF_WAVE_GOOD_MIN = float(os.getenv("SURF_WAVE_GOOD_MIN", "0.9"))
SURF_WAVE_GOOD_MAX = float(os.getenv("SURF_WAVE_GOOD_MAX", "2.5"))
SURF_WIND_MAX = float(os.getenv("SURF_WIND_MAX", "10"))

WSUIT_NONE = float(os.getenv("WSUIT_NONE", "22"))
WSUIT_SHORTY = float(os.getenv("WSUIT_SHORTY", "20"))
WSUIT_32 = float(os.getenv("WSUIT_32", "17"))
WSUIT_43 = float(os.getenv("WSUIT_43", "14"))
WSUIT_54 = float(os.getenv("WSUIT_54", "12"))
WSUIT_65 = float(os.getenv("WSUIT_65", "10"))

SST_CACHE_TTL_MIN = int(os.getenv("SST_CACHE_TTL_MIN", "0"))
_SST_CACHE: Dict[Tuple[float, float], Tuple[float, int]] = {}


def _sst_key(la: float, lo: float) -> Tuple[float, float]:
    return (round(float(la), 3), round(float(lo), 3))


def get_sst_cached(la: float, lo: float) -> Optional[float]:
    key = _sst_key(la, lo)
    now = pendulum.now("UTC").int_timestamp
    if key in _SST_CACHE:
        val, ts = _SST_CACHE[key]
        if SST_CACHE_TTL_MIN <= 0 or (now - ts) <= SST_CACHE_TTL_MIN * 60:
            return val
    val = get_sst(la, lo)
    if isinstance(val, (int, float)):
        _SST_CACHE[key] = (float(val), now)
        return float(val)
    return _SST_CACHE.get(key, (None, 0))[0]


SHORE_PROFILE: Dict[str, float] = {
    "Limassol": 180.0,
    "Larnaca": 180.0,
    "Ayia Napa": 140.0,
    "Pafos": 210.0,
}
SPOT_SHORE_PROFILE: Dict[str, float] = {
    "Lady's Mile": 170.0,
    "Paramali": 210.0,
    "Kourion (Curium)": 210.0,
    "Governor's Beach": 180.0,
    "Pissouri": 220.0,
    "Avdimou": 210.0,
    "Larnaca Kite Beach (Kiti)": 180.0,
    "Mazotos": 180.0,
    "Mackenzie": 150.0,
    "Ayia Napa (Nissi)": 140.0,
    "Protaras": 135.0,
    "Cape Greco": 120.0,
    "Paphos (Alykes)": 230.0,
    "Coral Bay": 260.0,
    "Latchi": 320.0,
}


def _norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


_SPOT_INDEX = {_norm_key(k): k for k in SPOT_SHORE_PROFILE.keys()}


def _parse_deg(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    try:
        return float(str(val).strip())
    except Exception:
        return None


def _env_city_key(city: str) -> str:
    return city.upper().replace(" ", "_")


def _spot_from_env(name: Optional[str]) -> Optional[Tuple[str, float]]:
    if not name:
        return None
    key = _norm_key(name)
    real = _SPOT_INDEX.get(key)
    return (real, SPOT_SHORE_PROFILE[real]) if real else None


def _shore_face_for_city(city: str) -> Tuple[Optional[float], Optional[str]]:
    face_env = _parse_deg(os.getenv(f"SHORE_FACE_{_env_city_key(city)}"))
    if face_env is not None:
        return face_env, f"ENV:SHORE_FACE_{_env_city_key(city)}"
    sp = _spot_from_env(os.getenv(f"SPOT_{_env_city_key(city)}") or os.getenv("ACTIVE_SPOT"))
    if sp:
        label, deg = sp
        return deg, label
    if city in SHORE_PROFILE:
        return SHORE_PROFILE[city], city
    return None, None


def _sup_shore_override_invalid(city: str) -> bool:
    """True when SHORE_FACE_<CITY> is set but is not a finite angle in [0, 360).

    SUP-only: an explicit override that cannot be trusted must not silently fall
    back to another orientation (malformed) or classify as "cross" (NaN/inf).
    An absent or blank override is not an explicit override.
    """
    raw = os.getenv(f"SHORE_FACE_{_env_city_key(city)}")
    if raw is None or not str(raw).strip():
        return False
    try:
        angle = float(str(raw).strip())
    except ValueError:
        return True
    return not (math.isfinite(angle) and 0.0 <= angle < 360.0)


def _sup_orientation_provenance(city: str) -> str:
    """How far SUP may trust the shoreline orientation selected for ``city``.

    "invalid"         explicit SHORE_FACE_<CITY> that is not a finite [0, 360) angle (D4-a);
    "unverified_spot" a SPOT_<CITY>/ACTIVE_SPOT profile: no verified spot-to-city binding exists;
    "approximate"     the generic city SHORE_PROFILE or a valid SHORE_FACE_<CITY> override;
    "none"            no orientation at all.

    None of these is verified geometry for a specific beach: city forecast
    coordinates never measure conditions on one beach.
    """
    if _sup_shore_override_invalid(city):
        return "invalid"
    face, src = _shore_face_for_city(city)
    if face is None:
        return "none"
    if src == city or str(src or "").startswith("ENV:SHORE_FACE_"):
        return "approximate"
    return "unverified_spot"


# ───────────── утилиты ─────────────
def _as_tz(tz: Union[pendulum.Timezone, str]) -> pendulum.Timezone:
    return pendulum.timezone(tz) if isinstance(tz, str) else tz


WMO_DESC = {
    0: "☀️ ясно",
    1: "🌤 преимущественно ясно",
    2: "⛅ переменная облачность",
    3: "☁️ пасмурно",
    45: "🌫 туман",
    48: "🌫 изморозь",
    51: "🌦 морось",
    61: "🌧 дождь",
    71: "❄️ снег",
    95: "⛈ гроза",
}


def code_desc(c: Any) -> Optional[str]:
    try:
        return WMO_DESC.get(int(c))
    except Exception:
        return None
 # ───────────── UV helpers (утро) ─────────────
def _daily_idx_for_date(
    wm: Dict[str, Any],
    tz: pendulum.tz.timezone.Timezone,
    date_obj: pendulum.Date,
) -> Optional[int]:
    """Ищет индекс нужной даты в wm['daily']['time'] / ['date']."""
    try:
        daily = wm.get("daily") or {}
        times = daily.get("time") or daily.get("date") or []
        try:
            target_key = date_obj.to_date_string()
        except Exception:
            target_key = str(date_obj)[:10]
        for i, t in enumerate(times):
            raw = str(t or "").strip()
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                if raw == target_key:
                    return i
                continue
            dt_i = _parse_iso_to_tz(t, tz)
            if dt_i and dt_i.date() == date_obj:
                return i
    except Exception:
        pass
    return None
 
 
def _uv_max_for_date(
    wm: Dict[str, Any],
    tz_obj: pendulum.Timezone,
    date_obj: pendulum.Date,
) -> Tuple[Optional[float], Optional[str]]:
    """
    Возвращает (uv_max, peak_time_HH:mm?) для указанной даты.
    Пытается взять из daily uv_index_max; если нет — из hourly uv_index.
    """
    # 1) daily
    try:
        daily = wm.get("daily") or {}
        idx = _daily_idx_for_date(wm, tz_obj, date_obj)
        if idx is not None:
            # наиболее вероятные ключи в Open-Meteo
            cand_keys = [
                "uv_index_max",
                "uv_index_max_clear_sky",
                "uv_index_clear_sky_max",
                "uv_index",  # иногда отдают дневной uv как массив
            ]
            for k in cand_keys:
                arr = daily.get(k)
                if isinstance(arr, list) and idx < len(arr) and arr[idx] is not None:
                    try:
                        return float(arr[idx]), None
                    except Exception:
                        continue
    except Exception:
        pass

    # 2) hourly fallback
    try:
        hourly = wm.get("hourly") or {}
        arr = _pick(hourly, "uv_index", "uv_index_clear_sky", "uvindex", default=[])
        times = _hourly_times(wm)
        idxs = [
            i for i, t in enumerate(times)
            if t and (t.in_tz(tz_obj).date() == date_obj)
        ]
        best_v: Optional[float] = None
        best_i: Optional[int] = None
        for i in idxs:
            if i < len(arr) and arr[i] is not None:
                try:
                    v = float(arr[i])
                except Exception:
                    continue
                if best_v is None or v > best_v:
                    best_v, best_i = v, i
        peak = None
        if best_i is not None and best_i < len(times):
            try:
                peak = times[best_i].in_tz(tz_obj).format("HH:mm")
            except Exception:
                peak = None
        return best_v, peak
    except Exception:
        return None, None
 
 
def _uv_warning_line_for_morning(
    wm_region: Dict[str, Any],
    tz_obj: pendulum.Timezone,
) -> Optional[str]:
    """
    Формирует строку предупреждения по UV на СЕГОДНЯ.
    Пороги:
      6–7  High      → SPF 30–50, очки/головной убор, тень в полдень
      8–10 Very High → SPF 50, тень 11–16, закрыть плечи, очки/головной убор
      11 +  Extreme   → минимум солнца 11–16, тень/закрытая одежда, SPF 50 +
    """
    today = pendulum.today(tz_obj).date()
    uv_max, peak = _uv_max_for_date(wm_region, tz_obj, today)
    if not isinstance(uv_max, (int, float)):
        return None
    if float(uv_max) < float(UV_WARN_MIN):
        return None

    uv_i = int(round(float(uv_max)))
    if 6 <= uv_i <= 7:
        lvl = "High"
        tip = "SPF 30–50, очки/головной убор, по возможности тень в полдень"
    elif 8 <= uv_i <= 10:
        lvl = "Very High"
        tip = "SPF 50, тень 11–16, закрыть плечи, очки/головной убор"
    else:
        lvl = "Extreme"
        tip = "минимум солнца 11–16, тень/закрытая одежда, SPF 50+"

    peak_txt = f" (пик около {peak})" if peak else ""
    return f"☀️ <b>УФ-индекс {uv_i} ({lvl})</b>{peak_txt}: {tip}"

def _iter_city_pairs(cities) -> list[tuple[str, tuple[float, float]]]:
    """
    Нормализует вход в безопасный список [(name,(lat,lon))].
    Поддерживает:
      - {"City": (lat, lon)}
      - [("City", (lat, lon))] / [("City", lat, lon)]
    Игнорирует строки и битые записи.
    """
    out: list[tuple[str, tuple[float, float]]] = []
    if not cities:
        return out
    if isinstance(cities, dict):
        for k, v in list(cities.items()):
            try:
                if isinstance(v, (list, tuple)) and len(v) == 2:
                    la, lo = float(v[0]), float(v[1])
                    out.append((str(k), (la, lo)))
            except Exception:
                continue
        return out
    if isinstance(cities, str):
        return out
    try:
        iterable = list(cities)
    except Exception:
        return out
    for item in iterable:
        try:
            if (
                isinstance(item, (list, tuple))
                and len(item) == 2
                and isinstance(item[1], (list, tuple))
                and len(item[1]) == 2
            ):
                name = str(item[0])
                la, lo = float(item[1][0]), float(item[1][1])
                out.append((name, (la, lo)))
                continue
            if isinstance(item, (list, tuple)) and len(item) == 3:
                name = str(item[0])
                la, lo = float(item[1]), float(item[2])
                out.append((name, (la, lo)))
                continue
        except Exception:
            continue
    return out


# ───────────── рассвет/закат ─────────────
def _parse_iso_to_tz(s: str, tz: pendulum.tz.timezone.Timezone) -> Optional[pendulum.DateTime]:
    try:
        return pendulum.parse(str(s)).in_tz(tz)
    except Exception:
        return None


def _noaa_dt_from_utc_fraction(
    date_obj: pendulum.Date, ut_hours: float, tz: pendulum.tz.timezone.Timezone
):
    h = int(ut_hours)
    m = int(round((ut_hours - h) * 60))
    base = pendulum.datetime(date_obj.year, date_obj.month, date_obj.day, tz="UTC")
    return base.add(hours=h, minutes=m).in_tz(tz)


def _noaa_sun_times(
    date_obj: pendulum.Date, lat: float, lon: float, tz: pendulum.tz.timezone.Timezone
) -> tuple[Optional[pendulum.DateTime], Optional[pendulum.DateTime]]:
    """Мини-реализация алгоритма NOAA (зенит 90.833°)."""

    def _sun_utc(is_sunrise: bool) -> Optional[float]:
        N = date_obj.day_of_year
        lngHour = lon / 15.0
        t = N + ((6 - lngHour) / 24.0 if is_sunrise else (18 - lngHour) / 24.0)
        M = (0.9856 * t) - 3.289
        L = M + (1.916 * math.sin(math.radians(M))) + (0.020 * math.sin(math.radians(2 * M))) + 282.634
        L = (L + 360.0) % 360.0
        RA = math.degrees(math.atan(0.91764 * math.tan(math.radians(L))))
        RA = (RA + 360.0) % 360.0
        Lq = math.floor(L / 90.0) * 90.0
        RAq = math.floor(RA / 90.0) * 90.0
        RA += Lq - RAq
        RA /= 15.0
        sinDec = 0.39782 * math.sin(math.radians(L))
        cosDec = math.cos(math.asin(sinDec))
        zenith = math.radians(90.833)
        cosH = (math.cos(zenith) - (sinDec * math.sin(math.radians(lat)))) / (cosDec * math.cos(math.radians(lat)))
        if cosH > 1 or cosH < -1:
            return None
        H = (360 - math.degrees(math.acos(cosH))) if is_sunrise else math.degrees(math.acos(cosH))
        H /= 15.0
        T = H + RA - (0.06571 * t) - 6.622
        UT = (T - lngHour) % 24.0
        return UT

    try:
        ut_sr = _sun_utc(True)
        ut_ss = _sun_utc(False)
        sr = _noaa_dt_from_utc_fraction(date_obj, ut_sr, tz) if ut_sr is not None else None
        ss = _noaa_dt_from_utc_fraction(date_obj, ut_ss, tz) if ut_ss is not None else None
        return sr, ss
    except Exception:
        return None, None


def _sun_times_for_date(
    lat: float, lon: float, date_obj: pendulum.Date, tz: pendulum.tz.timezone.Timezone
) -> tuple[Optional[pendulum.DateTime], Optional[pendulum.DateTime]]:
    try:
        wm = get_weather(lat, lon) or {}
        daily = wm.get("daily") or {}
        times = daily.get("time") or daily.get("date") or []
        sunr = daily.get("sunrise") or daily.get("sunrise_time") or []
        suns = daily.get("sunset") or daily.get("sunset_time") or []
        idx = None
        for i, t in enumerate(times):
            dt_i = _parse_iso_to_tz(t, tz)
            if dt_i and dt_i.date() == date_obj:
                idx = i
                break
        if idx is not None:
            sr = _parse_iso_to_tz(sunr[idx], tz) if idx < len(sunr) else None
            ss = _parse_iso_to_tz(suns[idx], tz) if idx < len(suns) else None
            if sr or ss:
                return sr, ss
    except Exception:
        pass
    # фолбэки
    try:
        from astral.sun import sun
        from astral import LocationInfo

        loc = LocationInfo("", "", tz.name, float(lat), float(lon))
        s = sun(loc.observer, date=date_obj.to_date_string(), tzinfo=tz)
        return (
            pendulum.instance(s["sunrise"]).in_tz(tz),
            pendulum.instance(s["sunset"]).in_tz(tz),
        )
    except Exception:
        pass
    return _noaa_sun_times(date_obj, lat, lon, tz)


def _choose_sun_coords(sea_pairs, other_pairs) -> Tuple[float, float]:
    prim = (PRIMARY_CITY_NAME or "").strip().lower()

    def _find(pairs):
        for name, (la, lo) in pairs:
            if name.strip().lower() == prim:
                return (la, lo)
        return None

    sea_pairs = list(sea_pairs)
    other_pairs = list(other_pairs)
    cand = _find(sea_pairs) or _find(other_pairs)
    if not cand and sea_pairs:
        cand = sea_pairs[0][1]
    if not cand and other_pairs:
        cand = other_pairs[0][1]
    return cand if cand else (CY_LAT, CY_LON)


def sun_line_for_mode(mode: str, tz: pendulum.tz.timezone.Timezone, lat: float, lon: float) -> Optional[str]:
    m = (mode or "evening").lower()
    if m.startswith("morn"):
        date_use = pendulum.today(tz)
        _, ss = _sun_times_for_date(lat, lon, date_use, tz)
        if ss:
            return f"🌇 Закат сегодня: {ss.format('HH:mm')}"
    else:
        date_use = pendulum.today(tz).add(days=1)
        sr, _ = _sun_times_for_date(lat, lon, date_use, tz)
        if sr:
            return f"🌅 Рассвет завтра: {sr.format('HH:mm')}"
    return None


# ───────────── NOAA Kp (для утра) ─────────────
def _fetch_world_kp_observation() -> Tuple[Optional[float], Optional[int], str]:
    """
    Confirmed NOAA observed 3-hour Kp for the morning: (kp, age_min, src).

    The live request comes first, and a valid observation is persisted to the
    provenance-aware air cache. On any failure only a cached *observed* value
    within its freshness bound is used (src "air.cache:swpc_observed_3h"); the
    1-minute estimate never is. Without one: (None, None, "kp:nodata(<reason>)").
    """
    reason = "swpc/requests-unavailable"
    if requests:
        try:
            r = requests.get(
                KP_OBSERVED_3H_URL,
                timeout=15,
                headers={
                    "User-Agent": "VayboMeter/1.0",
                    "Accept": "application/json",
                    "Cache-Control": "no-cache",
                },
            )
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if isinstance(status, int):
                reason = f"swpc/http-{status}"
            elif isinstance(e, requests.Timeout):
                reason = "swpc/timeout"
            elif isinstance(e, ValueError):
                reason = "swpc/malformed-json"
            else:
                reason = "swpc/http-fail"
            logging.warning("SWPC observed-3h Kp request failed (%s): %s", reason, e)
        else:
            obs = parse_noaa_kp_observed_3h(data)
            if obs is not None:
                # Keep the confirmed observation for a later NOAA outage.
                try:
                    remember_kp_observed_3h(obs)
                except Exception as e:
                    logging.warning("Kp observed-3h cache write skipped: %s", e)
                logging.info(
                    "Kp SWPC used: %.2f (%s), age=%s min, src=%s",
                    obs["kp"], kp_g_scale(obs["kp"]) or "below G1", obs["age_min"], KP_SRC_OBSERVED_3H,
                )
                return obs["kp"], obs["age_min"], KP_SRC_OBSERVED_3H
            reason = "swpc/invalid-or-stale"
            logging.warning("SWPC observed-3h Kp: no valid fresh observation in response")

    try:
        cached = get_kp_observed_3h(live=False)
    except Exception as e:
        logging.warning("Kp cached observed-3h lookup failed: %s", e)
        cached = None
    if cached is not None:
        src = f"air.{cached['src']}"
        logging.info(
            "Kp fallback used: %.2f (%s), age=%s min, src=%s (primary=%s)",
            cached["kp"], kp_g_scale(cached["kp"]) or "below G1", cached["age_min"], src, reason,
        )
        return float(cached["kp"]), int(cached["age_min"]), src

    logging.warning("Kp: no confirmed NOAA observed 3-hour value (primary=%s); shown as н/д, not calm", reason)
    return None, None, f"kp:nodata({reason})"


def _fetch_world_kp() -> Tuple[Optional[float], Optional[int]]:
    kp, age_min, _src = _fetch_world_kp_observation()
    return kp, age_min


def _kp_status_label(kp: Optional[float]) -> str:
    if kp is None:
        return "н/д"
    if kp < 3.0:
        return "спокойно"
    if kp < 5.0:
        return "умеренно"
    if kp < 6.0:
        return "активно"
    return "буря"


# ───────────── Астроблок ─────────────
ZODIAC = {
    "Овен": "♈",
    "Телец": "♉",
    "Близнецы": "♊",
    "Рак": "♋",
    "Лев": "♌",
    "Дева": "♍",
    "Весы": "♎",
    "Скорпион": "♏",
    "Стрелец": "♐",
    "Козерог": "♑",
    "Водолей": "♒",
    "Рыбы": "♓",
}


def zsym(s: str) -> str:
    for name, sym in ZODIAC.items():
        s = s.replace(name, sym)
    return s


def load_calendar(path: str = "lunar_calendar.json") -> dict:
    try:
        data = json.loads(Path(path).read_text("utf-8"))
    except Exception:
        return {}
    if isinstance(data, dict) and isinstance(data.get("days"), dict):
        return data["days"]
    return data if isinstance(data, dict) else {}


# ───────────── Лунные спец-события (для картинок) ─────────────
def _norm_phase_name(x: Any) -> str:
    return re.sub(r"[^a-zа-яё]+", "", str(x or "").strip().lower())


def _is_new_moon(phase_name: str) -> bool:
    p = _norm_phase_name(phase_name)
    return p in ("новолуние", "newmoon", "new")


def _is_full_moon(phase_name: str) -> bool:
    p = _norm_phase_name(phase_name)
    return p in ("полнолуние", "fullmoon", "full")


def lunar_special_event_for_date(date_local: pendulum.Date, tz_local: str = "Asia/Nicosia") -> Optional[Dict[str, Any]]:
    """
    Возвращает метку спец-события для даты (новолуние/полнолуние), если доступно из lunar_calendar.json.
    Формат: {"type": "new_moon"|"full_moon", "title": "...", "percent": int, "sign_from": "...", "sign_to": "...", "phase_name": "..."}
    """
    try:
        cal = load_calendar("lunar_calendar.json")
        if not isinstance(cal, dict):
            return None
        rec = cal.get(date_local.format("YYYY-MM-DD"), {}) or {}
        if not isinstance(rec, dict):
            return None

        phase_raw = (rec.get("phase_name") or rec.get("phase") or "").strip()
        phase_name = re.sub(r"^[^\wА-Яа-яЁё]+", "", phase_raw).split(",")[0].strip()

        percent = rec.get("percent") or rec.get("illumination") or rec.get("illum") or 0
        try:
            percent_i = int(round(float(percent)))
        except Exception:
            percent_i = 0

        # Знаки: встречаются разные ключи в разных календарях
        sign_from = (rec.get("sign") or rec.get("zodiac") or rec.get("sign_from") or rec.get("moon_sign") or "") or ""
        sign_to = (rec.get("sign_to") or rec.get("zodiac_to") or rec.get("signNext") or "") or ""
        if not sign_to:
            sign_to = sign_from

        if _is_new_moon(phase_name):
            return {
                "type": "new_moon",
                "title": "Новолуние",
                "percent": percent_i,
                "sign_from": sign_from,
                "sign_to": sign_to,
                "phase_name": phase_name,
            }
        if _is_full_moon(phase_name):
            return {
                "type": "full_moon",
                "title": "Полнолуние",
                "percent": percent_i,
                "sign_from": sign_from,
                "sign_to": sign_to,
                "phase_name": phase_name,
            }
    except Exception:
        return None
    return None



def _parse_voc_dt(s: str, tz: pendulum.tz.timezone.Timezone):
    if not s:
        return None
    try:
        return pendulum.parse(s).in_tz(tz)
    except Exception:
        pass
    try:
        dmy, hm = s.split()
        d, m = map(int, dmy.split("."))
        hh, mm = map(int, hm.split(":"))
        year = pendulum.today(tz).year
        return pendulum.datetime(year, m, d, hh, mm, tz=tz)
    except Exception:
        return None


def voc_interval_for_date(rec: dict, tz_local: str = "Asia/Nicosia"):
    if not isinstance(rec, dict):
        return None
    voc = rec.get("void_of_course") or rec.get("voc") or rec.get("void") or {}
    if not isinstance(voc, dict):
        return None
    s = voc.get("start") or voc.get("from") or voc.get("start_time")
    e = voc.get("end") or voc.get("to") or voc.get("end_time")
    if not s or not e:
        return None
    tz = pendulum.timezone(tz_local)
    t1 = _parse_voc_dt(s, tz)
    t2 = _parse_voc_dt(e, tz)
    if not t1 or not t2:
        return None
    return (t1, t2)


_ASTRO_PHASE_TOKENS = {
    "новолун": "new",
    "полнолун": "full",
    "перв": "first_quarter",
    "последн": "last_quarter",
    "убыва": "waning",
    "растущ": "waxing",
}

_ASTRO_SIGN_SYMBOLS = "♈♉♊♋♌♍♎♏♐♑♒♓"


def _astro_phase_token(text: str) -> str:
    low = str(text or "").lower()
    for needle, token in _ASTRO_PHASE_TOKENS.items():
        if needle in low:
            return token
    return ""


def astro_llm_line_contradicts_canonical(
    line: str,
    *,
    phase_name: str,
    percent: int,
    sign_raw: str,
    sign_sym: str,
    voc_text: str = "",
) -> bool:
    """True when an LLM line states a lunar fact that differs from canonical data.

    Only clearly contradictory factual claims are rejected; interpretation that adds
    no lunar facts of its own is always kept.
    """
    text = str(line or "")
    if not text.strip():
        return False
    low = text.lower()

    canonical_phase = _astro_phase_token(phase_name)
    line_phase = _astro_phase_token(low)
    if canonical_phase and line_phase and line_phase != canonical_phase:
        return True

    canonical_percent = int(percent or 0)
    for raw_value in re.findall(r"(\d{1,3})\s*%", low):
        try:
            claimed = int(raw_value)
        except Exception:
            continue
        if claimed != canonical_percent:
            return True

    canonical_sign_sym = str(sign_sym or "").strip()
    line_symbols = {ch for ch in text if ch in _ASTRO_SIGN_SYMBOLS}
    if canonical_sign_sym and line_symbols and line_symbols != {canonical_sign_sym}:
        return True

    canonical_sign_name = str(sign_raw or "").strip().lower()
    if canonical_sign_name:
        for name in _sign_names_lower():
            if name == canonical_sign_name:
                continue
            if re.search(rf"(?<![а-яё]){re.escape(name[:4])}[а-яё]*", low) and name[:4] != canonical_sign_name[:4]:
                return True

    # A stated VoC fact must agree with canonical presence and the exact interval.
    voc_claim = bool(re.search(r"\bvoc\b|без\s+курса|void", low))
    if voc_claim:
        canonical_times = re.findall(r"\d{1,2}:\d{2}", str(voc_text or ""))
        line_times = re.findall(r"\d{1,2}:\d{2}", low)
        if not canonical_times:
            return True
        if line_times and line_times != canonical_times:
            return True
    return False


def _sign_names_lower() -> tuple[str, ...]:
    return tuple(name.lower() for name in ZODIAC)


def astro_canonical_fingerprint(
    date_str: str,
    phase: str,
    percent: int,
    sign: str,
    voc_text: str,
) -> str:
    """Short deterministic digest of the canonical lunar facts for a date.

    The LLM only ever interprets these facts, so its cached prose is keyed by them.
    If the canonical facts for the same date change, the fingerprint changes and the
    stale interpretation is no longer served.
    """
    payload = "|".join(
        (
            str(date_str or ""),
            str(phase or ""),
            str(int(percent or 0)),
            str(sign or ""),
            str(voc_text or ""),
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _astro_cache_file(date_str: str, fingerprint: str) -> Path:
    return CACHE_DIR / f"astro_{date_str}_{fingerprint}.txt"


def _astro_llm_bullets(date_str: str, phase: str, percent: int, sign: str, voc_text: str) -> List[str]:
    fingerprint = astro_canonical_fingerprint(date_str, phase, percent, sign, voc_text)
    cache_file = _astro_cache_file(date_str, fingerprint)
    if cache_file.exists():
        lines = [l.strip() for l in cache_file.read_text("utf-8").splitlines() if l.strip()]
        if lines:
            return lines[:4]

    if not USE_DAILY_LLM:
        return []

    system = (
        "Действуй как АстроЭксперт, ты лучше всех знаешь как энергии луны и звезд влияют на жизнь человека."
        "Ты делаешь очень короткую сводку астрособытий на указанную дату (2–3 строки). "
        "Пиши грамотно по-русски, без клише. Используй ТОЛЬКО данную информацию: "
        "фаза Луны, освещённость, знак Луны и интервал Void-of-Course. "
        "Не придумывай других планет и аспектов. Каждая строка начинается с эмодзи и содержит одну мысль."
     )

    prompt = (
        f"Дата: {date_str}. Фаза Луны: {phase or 'н/д'} ({percent}% освещённости). "
        f"Знак: {sign or 'н/д'}. VoC: {voc_text or 'нет'}."
    )

    try:
        txt = gpt_complete(prompt=prompt, system=system, temperature=0.2, max_tokens=220)
        raw_lines = [l.strip() for l in (txt or "").splitlines() if l.strip()]

        safe: List[str] = []
        emoji_cycle = ["🌙", "✨", "✅", "⚫️"]

        for l in raw_lines:
            l = re.sub(r"^[•\-\u2022]+\s*", "", l).strip()
            l = re.sub(r"\*", "", l).strip()  # убираем markdown-звёздочки
            l = _sanitize_line(l, 140)

            if l and not _looks_gibberish(l):
                if not re.match(r"^\W", l):
                    pref = emoji_cycle[min(len(safe), len(emoji_cycle) - 1)]
                    l = f"{pref} {l}"
                safe.append(l)

        if safe:
            cache_file.write_text("\n".join(safe[:4]), "utf-8")
            return safe[:4]

    except Exception as e:
        logging.warning("Astro LLM failed: %s", e)

    return []


# ───────────── благоприятные / неблагоприятные дни ─────────────
_FAVDAY_LABELS = {
    "general": ("✨", "общие дела"),
    "shopping": ("💰", "покупки"),
    "travel": ("✈️", "поездки"),
    "haircut": ("💇‍♀️", "стрижки"),
    "health": ("🩺", "здоровье"),
}


def _favday_status_for(day: int, bucket: dict | None) -> str | None:
    """
    Возвращает статус дня для одной категории:
      - "good"   — день есть только в favorable
      - "bad"    — день есть только в unfavorable
      - "mixed"  — день в обоих списках
      - None     — информации нет
    """
    if not isinstance(bucket, dict):
        return None
    fav = bucket.get("favorable") or []
    unf = bucket.get("unfavorable") or []

    in_f = day in fav
    in_u = day in unf

    if in_f and in_u:
        return "mixed"
    if in_f:
        return "good"
    if in_u:
        return "bad"
    return None


def _favdays_lines_for_date(rec: dict, date_local: pendulum.Date) -> list[str]:
    """
    Короткие строки про благоприятность ТЕКУЩЕГО дня месяца.

    Логика:
    - 'general' даёт общий фон: благоприятный / неблагоприятный / смешанный.
    - По остальным категориям показываем только те, где день явно благоприятный.
    """
    day = date_local.day

    root = rec.get("favorable_days") or rec.get("unfavorable_days") or {}
    if not isinstance(root, dict):
        return []

    lines: list[str] = []

    # Общий фон дня
    general_bucket = root.get("general") or {}
    st_general = _favday_status_for(day, general_bucket)

    if st_general == "good":
        lines.append("✅ Общий фон: благоприятный день.")
    elif st_general == "bad":
        lines.append("⚠️ Общий фон: неблагоприятный день.")
    elif st_general == "mixed":
        lines.append("➿ Общий фон: день с разным фоном — прислушивайся к себе.")

    # Остальные категории: показываем только благоприятные
    good_cats: list[str] = []

    for key, (icon, label) in _FAVDAY_LABELS.items():
        if key == "general":
            continue
        bucket = root.get(key) or {}
        st = _favday_status_for(day, bucket)
        if st == "good":
            good_cats.append(f"{icon} {label}")

    if good_cats:
        lines.append("💚 В плюсе: " + ", ".join(good_cats) + ".")

    return lines


def _advice_lines_from_rec(rec: dict) -> list[str]:
    """
    Берёт готовый текст совета из rec['advice'] (или похожих полей)
    и преобразует в 1–4 аккуратные строки.

    Важно:
    - убираем плейсхолдеры и markdown-символы '*'
    - строки сразу санитизируются (HTML-escape) внутри этой функции
    """
    if not isinstance(rec, dict):
        return []

    raw = (
        rec.get("advice")
        or rec.get("advice_ru")
        or rec.get("text")
        or rec.get("summary")
    )

    # advice может быть list[str] — превращаем в текст
    if isinstance(raw, list):
        raw = "\n".join([str(x).strip() for x in raw if str(x).strip()])

    if not isinstance(raw, str):
        return []

    raw = raw.strip()
    if not raw:
        return []

    low = raw.lower()

    # 1) Отбрасываем совсем короткие плейсхолдеры "… Луна" без фактики
    if len(raw) < 45 and ("луна" in low) and not any(
        x in low for x in (
            "%", "voc", "vоc", "void", "без курса", "знак",
            "♈", "♉", "♊", "♋", "♌", "♍", "♎", "♏", "♐", "♑", "♒", "♓"
        )
    ):
        return []

    # 1a) Плейсхолдер вида "✨ 17 января луна" (без сути)
    if re.fullmatch(
        r"(?iu)[✨⭐🌙🌌\s]*\d{1,2}\s*(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)?\s*луна\s*",
        raw,
    ):
        return []

    # 1b) Плейсхолдер вида "✨ 17 января наступает" (обрезанный заголовок без сути)
    if len(raw) < 45 and ("наступает" in low) and not any(
        x in low for x in (
            "новолуние", "полнолуние", "четверт", "%", "voc", "vоc", "void", "без курса", "знак",
            "♈", "♉", "♊", "♋", "♌", "♍", "♎", "♏", "♐", "♑", "♒", "♓"
        )
    ):
        return []

    # 2) Нормализация строк: без "•", без "*", с эмодзи-префиксом при необходимости
    lines: list[str] = []
    emoji_cycle = ["🌙", "✨", "✅", "⚫️"]

    for src in raw.splitlines():
        line = (src or "").strip()
        if not line:
            continue

        line = re.sub(r"^[•\-\u2022]+\s*", "", line).strip()
        line = re.sub(r"\*", "", line).strip()  # убираем markdown-звёздочки

        line = _sanitize_line(line, 140)
        if not line or _looks_gibberish(line):
            continue

        # если строка не начинается с эмодзи/пунктуации — добавим
        if not re.match(r"^\W", line):
            pref = emoji_cycle[min(len(lines), len(emoji_cycle) - 1)]
            line = f"{pref} {line}"

        lines.append(line)
        if len(lines) >= 4:
            break

    return lines[:4]


def build_astro_section(
    date_local: Optional[pendulum.Date] = None,
    tz_local: str = "Asia/Nicosia",
) -> str:
    tz = pendulum.timezone(tz_local)
    base_date = date_local or pendulum.today(tz)

    # ASTRO_OFFSET (в днях)
    try:
        offset_days = int(os.getenv("ASTRO_OFFSET", "0") or "0")
    except Exception:
        offset_days = 0

    work_date = base_date.add(days=offset_days) if offset_days else base_date
    date_key = work_date.format("YYYY-MM-DD")

    cal = load_calendar("lunar_calendar.json")
    rec = cal.get(date_key, {}) if isinstance(cal, dict) else {}
    if not isinstance(rec, dict):
        rec = {}

    phase_raw = (rec.get("phase_name") or rec.get("phase") or "").strip()
    phase_name = re.sub(r"^[^\wА-Яа-яЁё]+", "", phase_raw).split(",")[0].strip()

    percent = rec.get("percent") or rec.get("illumination") or rec.get("illum") or 0
    try:
        percent_i = int(round(float(percent)))
    except Exception:
        percent_i = 0

    sign_raw = (rec.get("sign") or rec.get("zodiac") or "").strip()

    # VoC
    voc_text = ""
    voc = voc_interval_for_date(rec, tz_local=tz_local)
    if voc:
        t1, t2 = voc
        voc_text = f"{t1.format('HH:mm')}–{t2.format('HH:mm')}"

    # ── знак: символ + локатив (в Тельце / в Козероге …)
    _sign2sym = {
        "Овен": "♈", "Телец": "♉", "Близнецы": "♊", "Рак": "♋",
        "Лев": "♌", "Дева": "♍", "Весы": "♎", "Скорпион": "♏",
        "Стрелец": "♐", "Козерог": "♑", "Водолей": "♒", "Рыбы": "♓",
        "♈": "♈", "♉": "♉", "♊": "♊", "♋": "♋", "♌": "♌", "♍": "♍",
        "♎": "♎", "♏": "♏", "♐": "♐", "♑": "♑", "♒": "♒", "♓": "♓",
    }
    _sign_loc = {
        "Овен": "Овне",
        "Телец": "Тельце",
        "Близнецы": "Близнецах",
        "Рак": "Раке",
        "Лев": "Льве",
        "Дева": "Деве",
        "Весы": "Весах",
        "Скорпион": "Скорпионе",
        "Стрелец": "Стрельце",
        "Козерог": "Козероге",
        "Водолей": "Водолее",
        "Рыбы": "Рыбах",
    }

    sign_sym = _sign2sym.get(sign_raw, "")
    if not sign_sym:
        ph = str(rec.get("phase") or "")
        m = re.search(r"[♈♉♊♋♌♍♎♏♐♑♒♓]", ph)
        if m:
            sign_sym = m.group(0)

    sign_loc = _sign_loc.get(sign_raw, "")
    if not sign_loc and sign_sym:
        sign_loc = sign_sym  # если нет падежа — хотя бы символ

    # ── Шаблон «как раньше»
    phase_l = (phase_name or "").lower()

    if "новол" in phase_l:
        moon_emoji = "🌑"
        phase_hint = "время намерений и мягкого планирования"
    elif "полн" in phase_l:
        moon_emoji = "🌕"
        phase_hint = "пик эмоций и результатов — лучше завершать, чем начинать"
    elif "убыв" in phase_l:
        moon_emoji = "🌘"
        phase_hint = "подходит для завершения дел и разгрузки"
    elif "раст" in phase_l:
        moon_emoji = "🌙"
        phase_hint = "подходит для укрепления планов и постепенного роста"
    else:
        moon_emoji = "🌙"
        phase_hint = "держи курс на простые и понятные шаги"

    if percent_i:
        if percent_i <= 20:
            illum_hint = "не спеши — сначала настрой и наблюдение"
        elif percent_i <= 60:
            illum_hint = "можно набирать темп, но без перегруза"
        elif percent_i <= 85:
            illum_hint = "хорошо для практических решений и закрепления"
        else:
            illum_hint = "эмоции ярче обычного — выбирай спокойный темп"
    else:
        illum_hint = "ориентируйся на самочувствие и простые планы"

    # Общий фон дня (по календарю) — безопасно по типам
    day_n = int(getattr(work_date, "day", 0) or 0)
    fav_root = rec.get("favorable_days") if isinstance(rec.get("favorable_days"), dict) else {}
    fav_general = fav_root.get("general") if isinstance(fav_root.get("general"), dict) else {}
    fav_list = fav_general.get("favorable") or []
    unf_list = fav_general.get("unfavorable") or []

    is_fav = bool(day_n and day_n in fav_list)
    is_unf = bool(day_n and day_n in unf_list)

    if is_fav and not is_unf:
        bg_line = "✅ Общий фон: благоприятный день."
    elif is_unf and not is_fav:
        bg_line = "⚠️ Общий фон: неблагоприятный день."
    elif is_fav and is_unf:
        bg_line = "➿ Общий фон: день с разным фоном — прислушивайся к себе."
    else:
        bg_line = "➿ Общий фон: нейтрально — ориентируйся на самочувствие."

    # В плюсе: сначала категории из favorable_days, иначе — по знаку
    cat_map = {
        "shopping": "💰 покупки",
        "haircut": "💇‍♀️ стрижки",
        "travel": "✈️ поездки",
        "health": "💪 здоровье",
    }
    plus_bits: list[str] = []
    if isinstance(fav_root, dict):
        for k, label in cat_map.items():
            k_rec = fav_root.get(k)
            if isinstance(k_rec, dict):
                k_fav = k_rec.get("favorable") or []
                if day_n and day_n in k_fav:
                    plus_bits.append(label)

    plus_map = {
        "♑": "💼 планы, 🧾 финансы, 🧱 структура",
        "♉": "💰 покупки, 🍲 тело, 🌿 стабильность",
        "♈": "🔥 старт, 🏃 энергия, 🎯 решительность",
        "♋": "🏠 дом, 💞 близкие, 🫖 забота",
        "♍": "🧹 порядок, 📋 рутина, 🧠 фокус",
        "♎": "🤝 договорённости, ⚖️ баланс, 🎨 эстетика",
        "♏": "🧿 глубина, 🧠 трансформация, 🔥 мотивация",
        "♐": "🧭 планы, ✈️ дороги, 📚 обучение",
        "♒": "💡 идеи, 🧑‍🤝‍🧑 сообщество, 🛠️ обновления",
        "♓": "🎵 интуиция, 🫧 восстановление, 🎨 творчество",
        "♌": "🌟 уверенность, 🎭 самовыражение, 💛 сердце",
        "♊": "🗣️ общение, 📩 связи, 🧩 гибкость",
    }

    if plus_bits:
        plus_line = f"💚 В плюсе: {', '.join(plus_bits)}."
    else:
        plus_hint = plus_map.get(sign_sym, "маленькие практические шаги, порядок, забота о себе")
        plus_line = f"💚 В плюсе: {plus_hint}."

    phase_disp = phase_name or "Луна"
    if sign_loc:
        tmpl1 = f"{moon_emoji} {phase_disp} в {sign_loc} — {phase_hint}."
    else:
        tmpl1 = f"{moon_emoji} {phase_disp} — {phase_hint}."

    tmpl2 = f"✨ {percent_i}% освещённости — {illum_hint}." if percent_i else f"✨ Освещённость: н/д — {illum_hint}."
    tmpl3 = bg_line
    tmpl4 = plus_line

    # template bullets — санитизируем ОДИН раз
    template_bullets = [
        _sanitize_line(tmpl1, 160),
        _sanitize_line(tmpl2, 160),
        _sanitize_line(tmpl3, 160),
        _sanitize_line(tmpl4, 160),
    ]

    # advice bullets уже санитизируются внутри _advice_lines_from_rec
    advice_bullets = _advice_lines_from_rec(rec) or []

    # long_desc (1-я фраза) — санитизируем один раз и добавляем, если полезно
    extra_texts: list[str] = []
    long_desc = (rec.get("long_desc") or "").strip()
    if long_desc:
        long_piece = re.split(r"[.!?]\s+", long_desc, maxsplit=1)[0].strip()
        if long_piece:
            lp = _sanitize_line(long_piece, 160)
            # добавим эмодзи, если строка “голая”
            if lp and not re.match(r"^\W", lp):
                lp = "🌙 " + lp
            extra_texts.append(lp)

    # ── LLM в приоритете
    llm_bullets: list[str] = []
    try:
        llm_bullets = _astro_llm_bullets(
            work_date.format("DD.MM.YYYY"),
            phase_name,
            int(percent_i or 0),
            sign_raw,
            voc_text,
        ) or []
    except Exception:
        llm_bullets = []

    # ВАЖНО: _astro_llm_bullets уже возвращает санитизированные строки → НЕ санитизируем повторно
    llm_bullets = [x.strip() for x in llm_bullets if (x or "").strip()]
    # The LLM is an interpretation layer only: any line that contradicts the canonical
    # phase, illumination, sign or VoC is dropped before merging.
    llm_bullets = [
        line
        for line in llm_bullets
        if not astro_llm_line_contradicts_canonical(
            line,
            phase_name=phase_name,
            percent=percent_i,
            sign_raw=sign_raw,
            sign_sym=sign_sym,
            voc_text=voc_text,
        )
    ]
    ok_llm = len(llm_bullets) >= 3  # “считаем успехом” только полноценный блок

    # ── сборка: canonical facts first, LLM interpretation after
    merged: list[str] = []

    def _add_unique(items: list[str]) -> None:
        for x in items or []:
            x = (x or "").strip()
            if not x:
                continue
            if x not in merged:
                merged.append(x)

    # Canonical deterministic facts are added first so the final trim below can never
    # drop them in favour of LLM prose.
    _add_unique(template_bullets)
    if ok_llm:
        _add_unique(llm_bullets)
    _add_unique(extra_texts)
    _add_unique(advice_bullets)

    final_bullets = merged[:5] if merged else template_bullets[:4]

    # Заголовок по флагу (по умолчанию — без него)
    lines: list[str] = []
    show_header = os.getenv("ASTRO_SHOW_HEADER", "0").strip().lower() in ("1", "true", "yes", "on")
    if show_header:
        lines.append("🌌 <b>Астрособытия</b>")

    # bullets уже санитизированы → только zsym
    for b in final_bullets:
        lines.append(zsym(b))

    # VoC отдельной строкой, если есть и не продублирован
    if voc_text:
        low = " ".join(final_bullets).lower()
        if ("voc" not in low) and ("без курса" not in low):
            lines.append(f"⚫️ VoC {voc_text} — без новых стартов.")

    # favdays в конце, но без дублей
    for fl in (_favdays_lines_for_date(rec, work_date) or []):
        fl = (fl or "").strip()
        if fl and fl not in lines:
            lines.append(fl)

    return "\n".join([x for x in lines if (x or "").strip()])


# ───────────── hourly/ветер/давление ─────────────
def _pick(d: Dict[str, Any], *keys, default=None):
    for k in keys:
        if k in d:
            return d[k]
    return default


def _hourly_times(wm: Dict[str, Any]) -> List[Optional[pendulum.DateTime]]:
    """Parsed hourly timestamps, index-aligned with the parallel hourly arrays.

    An unparseable timestamp stays in place as None: callers read
    ``hourly[key][i]`` with these indices, so dropping an entry would shift
    every later value onto another hour.
    """
    hourly = wm.get("hourly") or {}
    times = hourly.get("time") or hourly.get("time_local") or hourly.get("timestamp") or []
    out: List[Optional[pendulum.DateTime]] = []
    for t in times:
        try:
            out.append(pendulum.parse(str(t)))
        except Exception:
            out.append(None)
    return out


def _nearest_index_for_day(
    times: List[Optional[pendulum.DateTime]], date_obj: pendulum.Date, prefer_hour: int, tz: pendulum.Timezone
) -> Optional[int]:
    if not times:
        return None
    target = pendulum.datetime(date_obj.year, date_obj.month, date_obj.day, prefer_hour, 0, tz=tz)
    best_i, best_diff = None, None
    for i, dt_i in enumerate(times):
        if dt_i is None:
            continue
        try:
            dt_local = dt_i.in_tz(tz)
        except Exception:
            dt_local = dt_i
        if dt_local.date() != date_obj:
            continue
        diff = abs((dt_local - target).total_seconds())
        if best_diff is None or diff < best_diff:
            best_i, best_diff = i, diff
    return best_i


def _circular_mean_deg(deg_list: List[float]) -> Optional[float]:
    if not deg_list:
        return None
    x = sum(math.cos(math.radians(d)) for d in deg_list)
    y = sum(math.sin(math.radians(d)) for d in deg_list)
    if x == 0 and y == 0:
        return None
    ang = math.degrees(math.atan2(y, x))
    return (ang + 360.0) % 360.0


def pick_tomorrow_header_metrics(
    wm: Dict[str, Any], tz: pendulum.Timezone
) -> Tuple[Optional[float], Optional[int], Optional[int], str]:
    tomorrow = pendulum.today(tz).add(days=1).date()
    wind_ms, wind_dir, press_val, trend, _gust_ms = _city_header_metrics_for_date(
        wm,
        tz,
        tomorrow,
    )
    return wind_ms, wind_dir, press_val, trend


# === индексы на завтра/шторм-флаги ============================
def _tomorrow_hourly_indices(wm: Dict[str, Any], tz: pendulum.Timezone) -> List[int]:
    times = _hourly_times(wm)

    # FIX: today() вместо now() для консистентности с WORK_DATE
    tom = pendulum.today(tz).add(days=1).date()

    idxs: List[int] = []
    for i, dt_i in enumerate(times):
        if dt_i is None:
            continue
        try:
            if dt_i.in_tz(tz).date() == tom:
                idxs.append(i)
        except Exception:
            pass
    return idxs


def _today_hourly_indices(wm: Dict[str, Any], tz: pendulum.Timezone) -> List[int]:
    times = _hourly_times(wm)

    # today() вместо now() для консистентности с WORK_DATE
    day = pendulum.today(tz).date()

    idxs: List[int] = []
    for i, dt_i in enumerate(times):
        if dt_i is None:
            continue
        try:
            if dt_i.in_tz(tz).date() == day:
                idxs.append(i)
        except Exception:
            pass
    return idxs

def storm_flags_for_tomorrow(wm: Dict[str, Any], tz: pendulum.Timezone) -> Dict[str, Any]:
    hourly = wm.get("hourly") or {}
    idxs = _tomorrow_hourly_indices(wm, tz)
    if not idxs:
        return {"warning": False}

    def _arr(*names, default=None):
        v = _pick(hourly, *names, default=default)
        return v if isinstance(v, list) else []


    def _vals(arr):
        out = []
        for i in idxs:
            if i < len(arr):
                try:
                    out.append(float(arr[i]))
                except Exception:
                    pass
        return out

    speeds_kmh = _vals(_arr("windspeed_10m", "windspeed", "wind_speed_10m", "wind_speed", default=[]))
    gusts_kmh = _vals(_arr("windgusts_10m", "wind_gusts_10m", "wind_gusts", default=[]))
    rain_mm_h = _vals(_arr("rain", default=[]))
    tprob = _vals(_arr("thunderstorm_probability", default=[]))

    max_speed_ms = kmh_to_ms(max(speeds_kmh)) if speeds_kmh else None
    max_gust_ms = kmh_to_ms(max(gusts_kmh)) if gusts_kmh else None
    heavy_rain = (max(rain_mm_h) >= 8.0) if rain_mm_h else False
    thunder = (max(tprob) >= 60) if tprob else False

    reasons = []
    if isinstance(max_speed_ms, (int, float)) and max_speed_ms >= 13:
        reasons.append(f"ветер до {max_speed_ms:.0f} м/с")
    if isinstance(max_gust_ms, (int, float)) and max_gust_ms >= 17:
        reasons.append(f"порывы до {max_gust_ms:.0f} м/с")
    if heavy_rain:
        reasons.append("сильный дождь")
    if thunder:
        reasons.append("гроза")

    return {
        "max_speed_ms": max_speed_ms,
        "max_gust_ms": max_gust_ms,
        "heavy_rain": heavy_rain,
        "thunder": thunder,
        "warning": bool(reasons),
        "warning_text": "⚠️ <b>По прогнозу</b>: " + ", ".join(reasons) if reasons else "",
    }


def storm_flags_for_today(wm: Dict[str, Any], tz: pendulum.Timezone) -> Dict[str, Any]:
    hourly = wm.get("hourly") or {}
    idxs = _today_hourly_indices(wm, tz)
    if not idxs:
        return {"warning": False}

    def _arr(*names, default=None):
        v = _pick(hourly, *names, default=default)
        return v if isinstance(v, list) else []

    def _vals(arr):
        out = []
        for i in idxs:
            if i < len(arr):
                try:
                    out.append(float(arr[i]))
                except Exception:
                    pass
        return out

    speeds_kmh = _vals(_arr("windspeed_10m", "windspeed", "wind_speed_10m", "wind_speed", default=[]))
    gusts_kmh = _vals(_arr("windgusts_10m", "wind_gusts_10m", "wind_gusts", default=[]))
    rain_mm_h = _vals(_arr("rain", default=[]))
    tprob = _vals(_arr("thunderstorm_probability", default=[]))

    max_speed_ms = kmh_to_ms(max(speeds_kmh)) if speeds_kmh else None
    max_gust_ms = kmh_to_ms(max(gusts_kmh)) if gusts_kmh else None
    heavy_rain = (max(rain_mm_h) >= 8.0) if rain_mm_h else False
    thunder = (max(tprob) >= 60) if tprob else False

    reasons = []
    if isinstance(max_speed_ms, (int, float)) and max_speed_ms >= 13:
        reasons.append(f"ветер до {max_speed_ms:.0f} м/с")
    if isinstance(max_gust_ms, (int, float)) and max_gust_ms >= 17:
        reasons.append(f"порывы до {max_gust_ms:.0f} м/с")
    if heavy_rain:
        reasons.append("сильный дождь")
    if thunder:
        reasons.append("гроза")

    return {
        "max_speed_ms": max_speed_ms,
        "max_gust_ms": max_gust_ms,
        "heavy_rain": heavy_rain,
        "thunder": thunder,
        "warning": bool(reasons),
        "warning_text": "⚠️ <b>По прогнозу</b>: " + ", ".join(reasons) if reasons else "",
    }



# ───────────── Air combo (только утро) ─────────────
def _aqi_bucket_label(aqi: Optional[float]) -> Optional[str]:
    if not isinstance(aqi, (int, float)):
        return None
    x = float(aqi)
    if x <= 50:
        return "низкий"
    if x <= 100:
        return "умеренный"
    if x <= 150:
        return "высокий"
    return "очень высокий"


def _air_metric_values(air_now: Dict[str, Any]) -> tuple[Optional[float], Optional[float], Optional[float]]:
    aqi = air_now.get("aqi")
    try:
        aqi_f = float(aqi) if aqi is not None else None
    except Exception:
        aqi_f = None
    try:
        pm25_f = float(air_now.get("pm25")) if air_now.get("pm25") is not None else None
    except Exception:
        pm25_f = None
    try:
        pm10_f = float(air_now.get("pm10")) if air_now.get("pm10") is not None else None
    except Exception:
        pm10_f = None
    return aqi_f, pm25_f, pm10_f


def _air_observation_city(air_now: Dict[str, Any]) -> str:
    station = str(air_now.get("station") or "").strip().lower()
    for needle, city in (
        ("limassol", "Лимассоле"),
        ("nicosia", "Никосии"),
        ("larnaca", "Ларнаке"),
        ("paphos", "Пафосе"),
        ("paralimni", "Паралимни"),
        ("ayia marina", "Айя-Марине"),
        ("zygi", "Зиги"),
    ):
        if needle in station:
            return city
    return ""


def _air_observation_time(air_now: Dict[str, Any]) -> str:
    observed_at = str(air_now.get("observed_at") or "").strip()
    if not observed_at:
        return ""
    try:
        return pendulum.parse(observed_at).in_timezone("Asia/Nicosia").format("HH:mm")
    except Exception:
        match = re.search(r"\b(\d{1,2}:\d{2})\b", observed_at)
        return match.group(1) if match else ""


def _is_air_bad(air_now: Dict[str, Any]) -> tuple[bool, str]:
    if air_now.get("observation_status") not in (None, "fresh"):
        return False, ""
    aqi_f, pm25_f, pm10_f = _air_metric_values(air_now)
    bad = (
        (isinstance(aqi_f, (int, float)) and aqi_f >= 100)
        or (isinstance(pm25_f, (int, float)) and pm25_f >= 20)
        or (isinstance(pm10_f, (int, float)) and pm10_f >= 50)
    )
    if not bad:
        return False, "🟢 воздух в норме"
    city = _air_observation_city(air_now)
    scope = f"В {city} воздух" if city else "По текущему наблюдению воздух"
    return True, f"😷 {scope} неидеален: чувствительным людям лучше сократить интенсивную активность на улице."


def _air_quality_line_from_data(air: Dict[str, Any], *, include_pollen: bool = False) -> Optional[str]:
    status = str(air.get("observation_status") or "").strip().lower()
    if status == "stale":
        return "🏭 Воздух: свежих наблюдений нет; предыдущий официальный замер устарел."
    if status == "time_missing":
        return "🏭 Воздух: текущая оценка недоступна — источник не указал время наблюдения."
    if status == "missing" or not air:
        return "🏭 Воздух: свежих наблюдений нет."

    aqi_f, pm25_f, pm10_f = _air_metric_values(air)
    lbl = _aqi_bucket_label(aqi_f)

    parts: list[str] = []

    official_level = air.get("pollution_level") if air.get("src") == "cy_official" else None
    if isinstance(official_level, (int, float)) and 1 <= int(official_level) <= 4:
        category = str(air.get("pollution_category") or "н/д")
        parts.append(f"официальный уровень {int(official_level)}/4 ({category})")

    if isinstance(aqi_f, (int, float)):
        aqi_part = f"AQI {int(round(aqi_f))}"
        aqi_src = str(air.get("aqi_src_icon") or "").strip()
        details = [value for value in (lbl, aqi_src if air.get("aqi_src") != air.get("src") else "") if value]
        if details:
            aqi_part += " (" + "; ".join(details) + ")"
        parts.append(aqi_part)

    pm_part: list[str] = []
    if isinstance(pm25_f, (int, float)):
        pm_part.append(f"PM₂.₅ {int(round(pm25_f))}")
    if isinstance(pm10_f, (int, float)):
        pm_part.append(f"PM₁₀ {int(round(pm10_f))}")
    if pm_part:
        parts.append(" / ".join(pm_part))

    if include_pollen:
        p = get_pollen() or {}
        risk = p.get("risk")
        if isinstance(risk, str) and risk:
            parts.append(f"🌿 пыльца: {risk}")

    if not parts:
        return None

    city = _air_observation_city(air)
    if city:
        parts.append(f"наблюдение в {city}")
    source = str(air.get("src_icon") or "").strip()
    if source and source != "⚪ н/д":
        parts.append(source)
    observed_time = _air_observation_time(air)
    if observed_time:
        parts.append(f"данные на {observed_time}")

    return "🏭 Воздух: " + " • ".join(parts)


def _morning_combo_air_radiation_pollen(lat: float, lon: float) -> Optional[str]:
    return _air_quality_line_from_data(get_air(lat, lon) or {}, include_pollen=True)


def _daily_air_quality_line(lat: float, lon: float) -> Optional[str]:
    return _air_quality_line_from_data(get_air(lat, lon) or {}, include_pollen=False)


def _compact_city_air_label(label: str) -> str:
    s = " ".join(str(label or "").split())
    if not s:
        return ""
    s = s.replace("чисто", "").replace("нормально", "").strip()
    return s or str(label).split()[0]


def _fmt_city_air_value(value: Any) -> Optional[str]:
    try:
        num = float(str(value).replace(",", "."))
    except Exception:
        return None
    if not math.isfinite(num):
        return None
    return f"{int(round(num))}" if abs(num - round(num)) < 0.05 else f"{num:.1f}"


def _city_air_metric_hint(data: Dict[str, Any], compact_label: str) -> str:
    marker = str(compact_label or "").strip()[:1]
    if marker not in {"🟡", "🟠", "🔴"}:
        return ""

    pollutant = str(data.get("dominant_pollutant") or "").strip().lower()
    pollutant_map = {
        "pm10": ("PM₁₀", "pm10"),
        "no2": ("NO₂", "no2"),
        "o3": ("O₃", "o3"),
        "so2": ("SO₂", "so2"),
        "co": ("CO", "co"),
    }
    pollutant = pollutant.replace(".", "")
    for src, dst in {"₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4", "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9"}.items():
        pollutant = pollutant.replace(src, dst)
    parts: list[str] = []
    level = data.get("pollution_level") if data.get("src") == "cy_official" else None
    if isinstance(level, (int, float)) and 1 <= int(level) <= 4:
        parts.append(f"ур. {int(level)}/4")
    if pollutant in pollutant_map:
        label, key = pollutant_map[pollutant]
        value = _fmt_city_air_value(data.get(key))
        if value:
            parts.append(f"{label} {value}")
    elif _fmt_city_air_value(data.get("pm25")):
        parts.append(f"PM₂.₅ {_fmt_city_air_value(data.get('pm25'))}")
    return "; ".join(parts)


def _air_by_city_line(city_pairs: list[tuple[str, tuple[float, float]]]) -> Optional[str]:
    if os.getenv("CY_AIR_BY_CITY", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    preferred = ("Nicosia", "Limassol", "Larnaca", "Pafos", "Paphos", "Paralimni", "Ayia Napa", "Protaras", "Troodos")
    indexed: Dict[str, tuple[str, tuple[float, float]]] = {
        name.lower(): (name, coords) for name, coords in city_pairs or []
    }
    selected: list[tuple[str, tuple[float, float]]] = []
    seen: set[str] = set()
    for name in preferred:
        item = indexed.get(name.lower())
        if not item:
            continue
        key = "Paphos" if name in ("Pafos", "Paphos") else name
        if key in seen:
            continue
        selected.append(item)
        seen.add(key)
    if not selected:
        return None

    try:
        city_air = get_air_for_cities(selected) or {}
    except Exception:
        return None

    chunks: list[str] = []
    for city, _coords in selected:
        data = city_air.get(city)
        if not data:
            continue
        if data.get("observation_status") not in (None, "fresh"):
            continue
        label = data.get("clean_label")
        if not isinstance(label, str) or not label.strip():
            continue
        compact = _compact_city_air_label(label)
        if not compact:
            continue
        hint = _city_air_metric_hint(data, compact)
        if hint:
            chunks.append(f"{_ru_city(city)} {compact[:1]} ({hint})")
        else:
            chunks.append(f"{_ru_city(city)} {compact}")
    if not chunks:
        return None
    return "🏭 Воздух по городам: " + " · ".join(chunks[:5])


def _cyprus_quake_line_for_morning() -> Optional[str]:
    if os.getenv("CY_QUAKES_24H", "").strip().lower() not in ("1", "true", "yes", "on"):
        return None
    try:
        hours = int(float(os.getenv("CY_QUAKE_HOURS", "24")))
    except Exception:
        hours = 24
    try:
        radius_km = float(os.getenv("CY_QUAKE_RADIUS_KM", "350"))
    except Exception:
        radius_km = 350.0
    try:
        min_mag = float(os.getenv("CY_QUAKE_MIN_MAG", "0.9"))
    except Exception:
        min_mag = 0.9
    try:
        events = get_recent_earthquakes_cyprus(hours=hours, radius_km=radius_km, min_mag=min_mag)
        return build_cyprus_quake_line(events, tz=os.getenv("TZ", "Asia/Nicosia"))
    except Exception:
        logging.warning("CY quakes: all source handling failed", exc_info=True)
        return build_cyprus_quake_line(None, tz=os.getenv("TZ", "Asia/Nicosia"))


# ───────────── городская строка ─────────────
def _deg_diff(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def _cardinal(deg: Optional[float]) -> Optional[str]:
    if deg is None:
        return None
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    idx = int((deg + 22.5) // 45) % 8
    return dirs[idx]


def _shore_class(city: str, wind_from_deg: Optional[float]) -> Tuple[Optional[str], Optional[str]]:
    if wind_from_deg is None:
        return None, None
    face_deg, src_label = _shore_face_for_city(city)
    if face_deg is None:
        return None, src_label
    diff = _deg_diff(wind_from_deg, face_deg)
    if diff <= 45:
        return "onshore", src_label
    if diff >= 135:
        return "offshore", src_label
    return "cross", src_label


def _target_source_index(
    raw_times: Sequence[Any],
    target_date: Any,
    prefer_hour: int,
    tz_obj: pendulum.Timezone,
    max_offset_minutes: int = SUP_SAMPLE_MAX_OFFSET_MINUTES,
) -> Tuple[Optional[int], Optional[pendulum.DateTime]]:
    """Pick one original hourly index without compressing malformed timestamps."""

    target = pendulum.datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        prefer_hour,
        0,
        tz=tz_obj,
    )
    best_idx: Optional[int] = None
    best_time: Optional[pendulum.DateTime] = None
    best_diff: Optional[float] = None
    for idx, raw_time in enumerate(raw_times or []):
        try:
            parsed = pendulum.parse(str(raw_time), tz=tz_obj).in_tz(tz_obj)
        except Exception:
            continue
        if parsed.date() != target_date:
            continue
        diff = abs((parsed - target).total_seconds())
        if best_diff is None or diff < best_diff:
            best_idx, best_time, best_diff = idx, parsed, diff

    if best_diff is None or best_diff > max_offset_minutes * 60:
        return None, None
    return best_idx, best_time


def _number_at(values: Any, idx: Optional[int]) -> Optional[float]:
    if idx is None or not isinstance(values, list) or idx >= len(values):
        return None
    try:
        value = float(values[idx])
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _value_at(values: Any, idx: Optional[int]) -> Any:
    if idx is None or not isinstance(values, list) or idx >= len(values):
        return None
    return values[idx]


def _source_indices_for_date(
    raw_times: Sequence[Any],
    target_date: Any,
    tz_obj: pendulum.Timezone,
) -> List[int]:
    """Return original source indices for one local date without compressing bad timestamps."""

    indices: List[int] = []
    for idx, raw_time in enumerate(raw_times or []):
        try:
            parsed = pendulum.parse(str(raw_time), tz=tz_obj).in_tz(tz_obj)
        except Exception:
            continue
        if parsed.date() == target_date:
            indices.append(idx)
    return indices


def _city_daily_metrics_for_date(
    wm: Dict[str, Any],
    tz_obj: pendulum.Timezone,
    target_date: Any,
) -> Tuple[Optional[float], Optional[float], Any]:
    daily = wm.get("daily") or {}
    idx = _daily_idx_for_date(wm, tz_obj, target_date)
    if idx is None:
        return None, None, None
    tmax = _number_at(
        _pick(daily, "temperature_2m_max", "temperature_max", "temp_max", default=[]),
        idx,
    )
    tmin = _number_at(
        _pick(daily, "temperature_2m_min", "temperature_min", "temp_min", default=[]),
        idx,
    )
    weather_code = _value_at(_pick(daily, "weathercode", "weather_code", default=[]), idx)
    return tmax, tmin, weather_code


_CY_PRECIP_PROBABILITY_SIGNAL_MIN = 40.0
_CY_PRECIP_WMO_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
_CY_THUNDER_WMO_CODES = {95, 96, 99}


def _weather_code_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _city_precipitation_summary_for_date(
    wm: Dict[str, Any],
    tz_obj: pendulum.Timezone,
    target_date: Any,
    daily_weather_code: Any = None,
) -> Optional[str]:
    """Summarize target-date city precipitation without using current or adjacent-day rows."""

    daily = wm.get("daily") or {}
    daily_idx = _daily_idx_for_date(wm, tz_obj, target_date)
    hourly = wm.get("hourly") or {}
    raw_times = _pick(hourly, "time", "time_local", "timestamp", default=[])
    hourly_indices = _source_indices_for_date(raw_times, target_date, tz_obj)

    codes: List[int] = []
    daily_code = _weather_code_int(daily_weather_code)
    if daily_code is not None:
        codes.append(daily_code)
    hourly_codes = _pick(hourly, "weathercode", "weather_code", default=[])
    for idx in hourly_indices:
        code = _weather_code_int(_value_at(hourly_codes, idx))
        if code is not None:
            codes.append(code)

    probability_values: List[float] = []
    daily_probability = _number_at(
        _pick(daily, "precipitation_probability_max", default=[]),
        daily_idx,
    )
    if daily_probability is not None and 0 <= daily_probability <= 100:
        probability_values.append(daily_probability)
    hourly_probability = _pick(hourly, "precipitation_probability", default=[])
    for idx in hourly_indices:
        value = _number_at(hourly_probability, idx)
        if value is not None and 0 <= value <= 100:
            probability_values.append(value)
    max_probability = max(probability_values) if probability_values else None

    liquid_amount_values: List[float] = []
    daily_rain = _number_at(_pick(daily, "rain_sum", default=[]), daily_idx)
    if daily_rain is not None:
        liquid_amount_values.append(daily_rain)
    for key in ("rain", "showers"):
        values = _pick(hourly, key, default=[])
        for idx in hourly_indices:
            value = _number_at(values, idx)
            if value is not None:
                liquid_amount_values.append(value)

    has_storm = any(code in _CY_THUNDER_WMO_CODES for code in codes)
    has_precipitation_code = any(code in _CY_PRECIP_WMO_CODES for code in codes)
    has_liquid_precipitation_amount = any(value > 0 for value in liquid_amount_values)
    has_probability_signal = bool(
        max_probability is not None
        and max_probability >= _CY_PRECIP_PROBABILITY_SIGNAL_MIN
    )

    if not (has_storm or has_precipitation_code or has_liquid_precipitation_amount or has_probability_signal):
        return None

    if has_storm:
        label = "⛈ гроза"
    elif has_precipitation_code or has_liquid_precipitation_amount:
        label = "🌧 дождь"
    else:
        label = "🌦 осадки"

    if has_probability_signal and max_probability is not None:
        label += f" • риск осадков до {int(round(max_probability))}%"
    return label


def _city_header_metrics_for_date(
    wm: Dict[str, Any],
    tz_obj: pendulum.Timezone,
    target_date: Any,
) -> Tuple[Optional[float], Optional[int], Optional[int], str, Optional[float]]:
    """Read city wind, pressure and gusts only from the requested local forecast date."""

    hourly = wm.get("hourly") or {}
    raw_times = _pick(hourly, "time", "time_local", "timestamp", default=[])
    indices = _source_indices_for_date(raw_times, target_date, tz_obj)
    if not indices:
        return None, None, None, "→", None

    idx_noon, _ = _target_source_index(
        raw_times,
        target_date,
        12,
        tz_obj,
        max_offset_minutes=24 * 60,
    )
    idx_morn, _ = _target_source_index(
        raw_times,
        target_date,
        6,
        tz_obj,
        max_offset_minutes=24 * 60,
    )
    speed_values = _pick(
        hourly,
        "windspeed_10m",
        "windspeed",
        "wind_speed_10m",
        "wind_speed",
        default=[],
    )
    direction_values = _pick(
        hourly,
        "winddirection_10m",
        "winddirection",
        "wind_dir_10m",
        "wind_dir",
        default=[],
    )
    pressure_values = _pick(hourly, "pressure_msl", "surface_pressure", "pressure", default=[])
    gust_values = _pick(
        hourly,
        "windgusts_10m",
        "wind_gusts_10m",
        "wind_gusts",
        default=[],
    )

    speed_kmh = _number_at(speed_values, idx_noon)
    direction = _number_at(direction_values, idx_noon)
    pressure_noon = _number_at(pressure_values, idx_noon)
    pressure_morn = _number_at(pressure_values, idx_morn)

    if speed_kmh is None:
        same_day_speeds = [value for i in indices if (value := _number_at(speed_values, i)) is not None]
        if same_day_speeds:
            speed_kmh = sum(same_day_speeds) / len(same_day_speeds)
    if direction is None:
        same_day_dirs = [value for i in indices if (value := _number_at(direction_values, i)) is not None]
        direction = _circular_mean_deg(same_day_dirs)
    if pressure_noon is None:
        same_day_pressures = [value for i in indices if (value := _number_at(pressure_values, i)) is not None]
        if same_day_pressures:
            pressure_noon = sum(same_day_pressures) / len(same_day_pressures)

    gusts_kmh = [value for i in indices if (value := _number_at(gust_values, i)) is not None]
    max_gust_kmh = max(gusts_kmh) if gusts_kmh else None
    trend = "→"
    if pressure_noon is not None and pressure_morn is not None:
        diff = pressure_noon - pressure_morn
        trend = "↑" if diff >= 0.3 else "↓" if diff <= -0.3 else "→"

    return (
        kmh_to_ms(speed_kmh) if speed_kmh is not None else None,
        int(round(direction)) if direction is not None else None,
        int(round(pressure_noon)) if pressure_noon is not None else None,
        trend,
        kmh_to_ms(max_gust_kmh) if max_gust_kmh is not None else None,
    )


def _sup_weather_sample(
    wm: Dict[str, Any],
    tz_obj: pendulum.Timezone,
    target_date: Any,
    prefer_hour: int = SUP_TARGET_HOUR,
) -> Dict[str, Any]:
    """Read wind, gust and direction from exactly one tomorrow hourly row."""

    hourly = wm.get("hourly") or {}
    raw_times = _pick(hourly, "time", "time_local", "timestamp", default=[])
    idx, sample_at = _target_source_index(raw_times, target_date, prefer_hour, tz_obj)
    speed_kmh = _number_at(
        _pick(hourly, "windspeed_10m", "windspeed", "wind_speed_10m", "wind_speed", default=[]),
        idx,
    )
    gust_kmh = _number_at(
        _pick(hourly, "windgusts_10m", "wind_gusts_10m", "wind_gusts", default=[]),
        idx,
    )
    wind_dir = _number_at(
        _pick(
            hourly,
            "winddirection_10m",
            "winddirection",
            "wind_dir_10m",
            "wind_dir",
            default=[],
        ),
        idx,
    )
    return {
        "sample_at": sample_at,
        "wind_ms": kmh_to_ms(speed_kmh),
        "gust_ms": kmh_to_ms(gust_kmh),
        "wind_dir": wind_dir,
    }


def _sup_samples_are_aligned(
    weather_at: Optional[pendulum.DateTime],
    wave_at: Optional[pendulum.DateTime],
    target_date: Any,
    tz_obj: pendulum.Timezone,
) -> bool:
    if weather_at is None or wave_at is None:
        return False
    try:
        weather_local = weather_at.in_tz(tz_obj)
        wave_local = wave_at.in_tz(tz_obj)
    except Exception:
        return False
    if weather_local.date() != target_date or wave_local.date() != target_date:
        return False
    return abs((weather_local - wave_local).total_seconds()) <= SUP_SAMPLE_MAX_OFFSET_MINUTES * 60


def sup_safety_level(
    *,
    wind_ms: Optional[float],
    gust_ms: Optional[float],
    wave_h: Optional[float],
    shore: Optional[str],
    samples_aligned: bool,
    thunder: bool = False,
) -> Optional[str]:
    """Return excellent/caution/delay; None means no confident SUP advice."""

    wind = float(wind_ms) if isinstance(wind_ms, (int, float)) and math.isfinite(float(wind_ms)) else None
    gust = float(gust_ms) if isinstance(gust_ms, (int, float)) and math.isfinite(float(gust_ms)) else None
    wave = float(wave_h) if isinstance(wave_h, (int, float)) and math.isfinite(float(wave_h)) else None
    shore_kind = shore if shore in {"onshore", "offshore", "cross"} else None

    if bool(thunder):
        return "delay"
    if gust is not None and gust >= SUP_GUST_STOP_MIN:
        return "delay"
    if shore_kind == "offshore" and (
        (wind is not None and wind >= OFFSHORE_SUP_WIND_MIN)
        or (gust is not None and gust >= SUP_GUST_CAUTION_MIN)
    ):
        return "delay"
    # The good-wave boundary is not a STOP threshold. Without trustworthy,
    # aligned wave evidence at or below it, neither positive tier is safe.
    if not samples_aligned or wave is None or wave > SUP_WAVE_GOOD_MAX:
        return None
    if gust is not None and gust >= SUP_GUST_CAUTION_MIN:
        return "caution"
    if shore_kind == "offshore":
        return "caution"

    complete = all(value is not None for value in (wind, gust, wave, shore_kind))
    if not samples_aligned or not complete:
        return None
    if shore_kind in {"onshore", "cross"} and wind <= SUP_WIND_GOOD_MAX and wave <= SUP_WAVE_GOOD_MAX:
        return "excellent"
    return None


def _activity_number(value: float) -> str:
    return str(int(round(value))) if abs(value - round(value)) < 0.05 else f"{value:.1f}"


def _sup_evidence_facts(
    wind_ms: Optional[float],
    gust_ms: Optional[float],
    wave_h: Optional[float],
) -> List[str]:
    """Only values that were actually forecast; nothing is filled in."""
    facts: List[str] = []
    if isinstance(wind_ms, (int, float)):
        facts.append(f"ветер {_activity_number(float(wind_ms))} м/с")
    if isinstance(gust_ms, (int, float)):
        facts.append(f"порывы до {_activity_number(float(gust_ms))} м/с")
    if isinstance(wave_h, (int, float)):
        # Preserve the measured wave boundary in SUP evidence: 0.61 must not
        # display as 0.6, which is the upper edge of the favorable tier.
        facts.append(f"волна {float(wave_h):.15g} м")
    return facts


_SUP_CITY_FORECAST_NOTE = (
    "🧜‍♂️ SUP: оценка по прогнозу для города — условия на конкретном пляже не подтверждены"
)
_SUP_APPROX_OFFSHORE_NOTE = "по примерной ориентации берега для города ветер может дуть с берега"


def _sup_city_forecast_note(
    *,
    wind_ms: Optional[float],
    gust_ms: Optional[float],
    wave_h: Optional[float],
    approx_offshore: bool,
) -> str:
    """Neutral, factual SUP note: no permission and no beach-specific safety claim."""
    parts = [_SUP_CITY_FORECAST_NOTE, *_sup_evidence_facts(wind_ms, gust_ms, wave_h)]
    if isinstance(gust_ms, (int, float)) and float(gust_ms) >= SUP_GUST_CAUTION_MIN:
        parts.append("порывы сильные для SUP")
    if approx_offshore:
        parts.append(_SUP_APPROX_OFFSHORE_NOTE)
    return " • ".join(parts) + "."


def _sup_guidance_line(
    level: Optional[str],
    *,
    city: str,
    wind_ms: Optional[float],
    gust_ms: Optional[float],
    wave_h: Optional[float],
    card: Optional[str],
    shore: Optional[str],
    shore_src: Optional[str],
    sst: Optional[float],
    thunder: bool = False,
) -> Optional[str]:
    if level is None:
        return None
    if level in ("excellent", "caution"):
        if not isinstance(wave_h, (int, float)) or not math.isfinite(float(wave_h)):
            return None
        if float(wave_h) > SUP_WAVE_GOOD_MAX:
            return _sup_city_forecast_note(
                wind_ms=wind_ms, gust_ms=gust_ms, wave_h=wave_h, approx_offshore=False,
            )

    facts = _sup_evidence_facts(wind_ms, gust_ms, wave_h)

    spot_part = (
        f" @{shore_src}"
        if shore_src
        and shore_src not in (city, f"ENV:SHORE_FACE_{_env_city_key(city)}")
        else ""
    )
    env_mark = " (ENV)" if shore_src and shore_src.startswith("ENV:") else ""
    dir_part = f" ({card}/{shore})" if card and shore else ""
    evidence = (" • " + " • ".join(facts)) if facts else ""

    if level == "excellent":
        suit = _wetsuit_hint(sst)
        suit_part = f" • {suit}" if suit else ""
        return f"🧜‍♂️ Отлично: SUP{spot_part}{env_mark}{evidence}{dir_part}{suit_part}"
    if level == "caution":
        return f"🧜‍♂️ SUP: только опытным и короткая сессия{evidence}{dir_part}."
    if thunder:
        return f"🧜‍♂️ SUP лучше отложить: гроза{evidence}{dir_part}."
    return f"🧜‍♂️ SUP лучше отложить{evidence}{dir_part}."


def _fetch_wave_for_tomorrow(
    lat: float,
    lon: float,
    tz_obj: pendulum.Timezone,
    prefer_hour: int = 12,
    timeout_s: int = 18,
    retries: int = 2,
    target_date: Any = None,
) -> Tuple[Optional[float], Optional[float], Optional[pendulum.DateTime]]:
    if not requests:
        return None, None, None

    url = "https://marine-api.open-meteo.com/v1/marine"
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": "wave_height,wave_period",
        "timezone": tz_obj.name,
    }

    last_exc: Optional[Exception] = None
    for attempt in range(1, max(1, retries) + 1):
        try:
            r = requests.get(url, params=params, timeout=timeout_s)
            r.raise_for_status()
            j = r.json()

            hourly = j.get("hourly") or {}
            wanted_date = target_date or pendulum.today(tz_obj).add(days=1).date()
            idx, sample_at = _target_source_index(
                hourly.get("time") or [],
                wanted_date,
                prefer_hour,
                tz_obj,
            )
            if idx is None:
                return None, None, None

            h = hourly.get("wave_height") or []
            p = hourly.get("wave_period") or []
            w_h = float(h[idx]) if idx < len(h) and h[idx] is not None else None
            w_t = float(p[idx]) if idx < len(p) and p[idx] is not None else None
            return w_h, w_t, sample_at

        except Exception as e:
            last_exc = e
            # не спамим логами: пишем только на последней попытке
            if attempt >= max(1, retries):
                logging.warning("marine fetch failed: %s", e)
                return None, None, None

    logging.warning("marine fetch failed: %s", last_exc)
    return None, None, None


def _wetsuit_hint(sst: Optional[float]) -> Optional[str]:
    if not isinstance(sst, (int, float)):
        return None
    t = float(sst)
    if t >= WSUIT_NONE:
        return None
    if t >= WSUIT_SHORTY:
        return "гидрокостюм шорти 2 мм"
    if t >= WSUIT_32:
        return "гидрокостюм 3/2 мм"
    if t >= WSUIT_43:
        return "гидрокостюм 4/3 мм (боты)"
    if t >= WSUIT_54:
        return "гидрокостюм 5/4 мм (боты, перчатки)"
    if t >= WSUIT_65:
        return "гидрокостюм 5/4 мм + капюшон (боты, перчатки)"
    return "гидрокостюм 6/5 мм + капюшон (боты, перчатки)"


def _cyprus_city_forecast_evidence(city: str, wm: Dict[str, Any], tz_obj: pendulum.Timezone, target_date: Any) -> Dict[str, Any]:
    """Fail-closed completeness for a single city's target-local-date forecast.

    Only aligned daily/hourly rows count; a valid code alone is not rain evidence.
    This is rating provenance only and never relaxes a water-sport decision.
    """
    daily = wm.get("daily") or {}
    hourly = wm.get("hourly") or {}
    day_idx = _daily_idx_for_date(wm, tz_obj, target_date)
    tmax, tmin, raw_code = _city_daily_metrics_for_date(wm, tz_obj, target_date)
    code = _weather_code_int(raw_code)
    # Never rate a code positively when the city formatter cannot convey its
    # condition or precipitation type (e.g. unhandled snow-shower codes).
    known_codes = set(WMO_DESC) | _CY_PRECIP_WMO_CODES
    raw_times = _pick(hourly, "time", "time_local", "timestamp", default=[])
    aligned = _source_indices_for_date(raw_times, target_date, tz_obj)
    wind_ms, _, _, _, gust_ms = _city_header_metrics_for_date(wm, tz_obj, target_date)
    wind_values = _pick(hourly, "windspeed_10m", "windspeed", "wind_speed_10m", "wind_speed", default=[])
    gust_values = _pick(hourly, "windgusts_10m", "wind_gusts_10m", "wind_gusts", default=[])
    paired_indices = [i for i in aligned if _number_at(wind_values, i) is not None
                      and _number_at(gust_values, i) is not None]
    wind_known = bool(paired_indices and wind_ms is not None)
    gust_known = bool(paired_indices and gust_ms is not None)

    # A zero amount/probability is genuine data; absent arrays are not a dry forecast.
    precip_values = [
        _number_at(_pick(daily, key, default=[]), day_idx)
        for key in ("precipitation_sum", "rain_sum", "precipitation_probability_max")
    ]
    for key in ("rain", "showers", "precipitation", "precipitation_probability"):
        values = _pick(hourly, key, default=[])
        precip_values.extend(_number_at(values, i) for i in aligned)
    # Probability has its own unit and valid range; reject out-of-range values.
    precip_amount = [v for v in precip_values if v is not None and v >= 0]
    precipitation_known = bool(precip_amount)
    for key in ("precipitation_probability_max",):
        value = _number_at(_pick(daily, key, default=[]), day_idx)
        if value is not None and not 0 <= value <= 100:
            precipitation_known = False
    for i in aligned:
        value = _number_at(_pick(hourly, "precipitation_probability", default=[]), i)
        if value is not None and not 0 <= value <= 100:
            precipitation_known = False

    hourly_codes = _pick(hourly, "weathercode", "weather_code", default=[])
    thunder = code in _CY_THUNDER_WMO_CODES or any(
        _weather_code_int(_value_at(hourly_codes, i)) in _CY_THUNDER_WMO_CODES for i in aligned
    )
    provenance = wm.get("_vaybometer_weather_meta") or {}
    age = provenance.get("age_sec")
    fresh = (provenance.get("source") in ("live", "cache_fresh")
             and isinstance(age, (int, float)) and not isinstance(age, bool)
             and math.isfinite(age) and 0 <= age <= 1800)
    temp_known = (tmax is not None and tmin is not None and tmin <= tmax)
    code_known = (code in known_codes and not isinstance(raw_code, bool)
                  and not (isinstance(raw_code, float) and
                           (not math.isfinite(raw_code) or not raw_code.is_integer())))
    complete = all((temp_known, code_known, wind_known, gust_known,
                    precipitation_known, fresh, day_idx is not None))
    return {
        "city": city, "date": str(target_date), "complete": bool(complete),
        "temperature_known": bool(temp_known), "wmo_known": bool(code_known),
        "wind_known": wind_known, "gust_known": gust_known,
        "precipitation_known": precipitation_known, "time_aligned": bool(aligned),
        "fresh": bool(fresh), "thunder": bool(thunder),
        # P1-C R4: the already-read target-day daily code and its provenance for the
        # structured visual weather contract. Never a current/hourly observation.
        "wmo_code": code if code_known and day_idx is not None else None,
        "weather_source": provenance.get("source") if isinstance(provenance.get("source"), str) else None,
        "weather_age_sec": age if fresh else None,
    }


def _city_detail_line(
    city: str,
    la: float,
    lo: float,
    tz_obj: pendulum.Timezone,
    include_sst: bool,
    target_date: Any = None,
    weather_evidence: Optional[Dict[str, Any]] = None,
) -> tuple[Optional[float], Optional[str]]:
    wanted_date = target_date or pendulum.today(tz_obj).add(days=1).date()
    wm = get_weather(la, lo) or {}
    if weather_evidence is not None:
        weather_evidence.setdefault("city_checks", []).append(
            _cyprus_city_forecast_evidence(city, wm, tz_obj, wanted_date)
        )
    tmax, tmin, weather_code = _city_daily_metrics_for_date(wm, tz_obj, wanted_date)
    if tmax is None:
        return None, None

    descx = code_desc(weather_code)
    precipx = _city_precipitation_summary_for_date(
        wm,
        tz_obj,
        wanted_date,
        daily_weather_code=weather_code,
    )
    wind_ms, wind_dir, press_val, press_trend, gust = _city_header_metrics_for_date(
        wm,
        tz_obj,
        wanted_date,
    )

    name_html = f"<b>{_escape_html(_ru_city(city))}</b>"
    temp_part = f"{round(float(tmax)):.0f} °C"
    if isinstance(tmin, (int, float)):
        temp_part = f"{round(float(tmax)):.0f}/{round(float(tmin)):.0f} °C"
    parts = [f"{name_html}: {temp_part}"]
    if descx:
        parts.append(descx)
    if precipx:
        desc_low = str(descx or "").lower()
        precip_low = precipx.lower()
        same_kind = (
            ("гроз" in precip_low and "гроз" in desc_low)
            or ("дожд" in precip_low and any(token in desc_low for token in ("дожд", "лив", "морос")))
        )
        if same_kind:
            probability = re.search(r"(риск осадков до \d+%)", precipx)
            if probability:
                parts.append(probability.group(1))
        else:
            parts.append(precipx)
    if isinstance(wind_ms, (int, float)):
        wind_part = f"💨 {float(wind_ms):.1f} м/с"
        if isinstance(wind_dir, int):
            wind_part += f" ({compass(wind_dir)})"
        if isinstance(gust, (int, float)):
            wind_part += f" • порывы {float(gust):.0f}"
        parts.append(wind_part)
    if isinstance(press_val, int):
        parts.append(f" {press_val} гПа {press_trend}")
    if include_sst:
        sst = get_sst_cached(la, lo)
        if isinstance(sst, (int, float)):
            parts.append(f"🌊 {float(sst):.0f}")
    return float(tmax), " • ".join(parts)


def _morning_sea_city_lines(
    sea_pairs: Sequence[tuple[str, tuple[float, float]]],
    tz_obj: pendulum.Timezone,
    target_date: Any = None,
    weather_evidence: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Build morning coastal rows through the canonical city formatter with SST."""

    wanted_date = target_date or pendulum.today(tz_obj).date()
    rows: List[str] = []
    for city, (la, lo) in sea_pairs:
        _tmax, line = _city_detail_line(
            city,
            la,
            lo,
            tz_obj,
            include_sst=True,
            target_date=wanted_date,
            weather_evidence=weather_evidence,
        )
        if line:
            rows.append(line)
    return rows


# T2-R4: kite / windsurf / wing / wave-surf are decided independently of SUP
# and of each other. A positive recommendation needs verified spot evidence;
# city-level forecasts, a city shoreline angle or a candidate spot profile are
# never treated as verified beach geometry. Without proof the result is neutral.
_WATER_SPORT_LABELS = {"kite": "Кайт", "windsurf": "Винд", "wing": "Винг", "wave_surf": "Сёрф"}


def _water_sport_evidence_provenance(city: str) -> Dict[str, str]:
    """Provenance of the non-SUP spot evidence available for ``city``.

    Forecasts are fetched for the city's coordinates, the shoreline angle is at
    best an approximate city profile, and no break/swell data is collected, so
    none of the three can be "verified" here.
    """
    return {
        "orientation": _sup_orientation_provenance(city),
        "forecast": "city",
        "break_swell": "unavailable",
    }


def _finite_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def water_sport_decision(
    sport: str,
    *,
    wind_ms: Any,
    gust_ms: Any,
    wind_dir: Any,
    wave_h: Any,
    thunder: bool,
    thunder_known: bool,
    samples_aligned: bool,
    shore: Optional[str],
    provenance: Mapping[str, str],
) -> Tuple[str, str]:
    """Fail-closed (status, reason) for one non-SUP sport; status is "positive" or "neutral".

    Only existing thresholds are used; no new safety limits are introduced.
    """
    if sport not in _WATER_SPORT_LABELS:
        return "neutral", "unsupported_sport"
    if not thunder_known:
        return "neutral", "unknown_thunder"
    if thunder:
        return "neutral", "thunder"
    if sport in ("windsurf", "wing"):
        # No independent windsurf/wing policy exists; never inherit kite.
        return "neutral", "no_independent_policy"
    wind = _finite_number(wind_ms)
    gust = _finite_number(gust_ms)
    wave = _finite_number(wave_h)
    if wind is None:
        return "neutral", "missing_wind"
    if sport == "kite" and (gust is None or _finite_number(wind_dir) is None):
        return "neutral", "missing_wind"
    if wave is None:
        return "neutral", "missing_wave"
    if samples_aligned is not True:
        return "neutral", "time_mismatch"
    if sport == "wave_surf" and provenance.get("break_swell") != "verified":
        return "neutral", "missing_break_swell_evidence"
    if provenance.get("orientation") != "verified" or shore not in ("onshore", "cross", "offshore"):
        return "neutral", "unverified_orientation"
    if provenance.get("forecast") != "verified":
        return "neutral", "unverified_forecast_location"
    if sport == "kite":
        if not (KITE_WIND_GOOD_MIN <= wind <= KITE_WIND_GOOD_MAX):
            return "neutral", "kite_wind_out_of_range"
        if shore == "offshore":
            return "neutral", "offshore"
        if gust / max(wind, 0.1) > KITE_GUST_RATIO_BAD:
            return "neutral", "gusty"
        if wave >= KITE_WAVE_WARN:
            return "neutral", "wave_too_high"
        return "positive", "kite_conditions_met"
    if SURF_WAVE_GOOD_MIN <= wave <= SURF_WAVE_GOOD_MAX and wind <= SURF_WIND_MAX:
        return "positive", "surf_conditions_met"
    return "neutral", "surf_conditions_not_met"


def _water_highlights(city: str, la: float, lo: float, tz_obj: pendulum.Timezone) -> Optional[str]:
    wm = get_weather(la, lo) or {}
    target_date = pendulum.today(tz_obj).add(days=1).date()
    _, _, local_daily_weather_code = _city_daily_metrics_for_date(wm, tz_obj, target_date)
    local_weather_code = _weather_code_int(local_daily_weather_code)
    local_thunder = local_weather_code in _CY_THUNDER_WMO_CODES
    # A missing/null/unparseable daily WMO code is unknown thunder evidence, not
    # verified absence of thunder.
    thunder_unknown = local_weather_code is None
    wave_h, _, wave_at = _fetch_wave_for_tomorrow(
        la,
        lo,
        tz_obj,
        prefer_hour=SUP_TARGET_HOUR,
        target_date=target_date,
    )
    activity_sample = _sup_weather_sample(wm, tz_obj, target_date)
    wind_ms = activity_sample.get("wind_ms")
    gust = activity_sample.get("gust_ms")
    wind_dir = activity_sample.get("wind_dir")
    sst = get_sst_cached(la, lo)
    wind_val = float(wind_ms) if isinstance(wind_ms, (int, float)) else None
    gust_val = float(gust) if isinstance(gust, (int, float)) else None
    card = _cardinal(float(wind_dir)) if isinstance(wind_dir, (int, float)) else None
    shore, shore_src = _shore_class(city, float(wind_dir) if isinstance(wind_dir, (int, float)) else None)

    sup_sample = activity_sample
    sup_wind = sup_sample.get("wind_ms")
    sup_gust = sup_sample.get("gust_ms")
    sup_dir = sup_sample.get("wind_dir")
    sup_card = _cardinal(float(sup_dir)) if isinstance(sup_dir, (int, float)) else None
    sup_shore, sup_shore_src = _shore_class(
        city,
        float(sup_dir) if isinstance(sup_dir, (int, float)) else None,
    )
    sup_orientation = _sup_orientation_provenance(city)
    # T0: an invalid override (D4-a) or an unverified spot profile is no
    # orientation evidence for SUP: no onshore/cross/offshore claim at all.
    sup_orientation_invalid = sup_orientation in ("invalid", "unverified_spot")
    if sup_orientation_invalid:
        sup_shore, sup_shore_src = None, None
    sup_samples_aligned = _sup_samples_are_aligned(
        sup_sample.get("sample_at"),
        wave_at,
        target_date,
        tz_obj,
    )
    sup_level = sup_safety_level(
        wind_ms=sup_wind,
        gust_ms=sup_gust,
        wave_h=wave_h,
        shore=sup_shore,
        samples_aligned=sup_samples_aligned,
        thunder=local_thunder,
    )
    # The same decision without orientation tells a gust/thunder STOP apart
    # from one that only the (approximate) shoreline geometry produced.
    sup_level_without_shore = sup_safety_level(
        wind_ms=sup_wind,
        gust_ms=sup_gust,
        wave_h=wave_h,
        shore=None,
        samples_aligned=sup_samples_aligned,
        thunder=local_thunder,
    )
    if thunder_unknown and sup_level in ("excellent", "caution"):
        # No confident positive SUP advice without thunder evidence; an
        # independently supported "delay" (gusts/offshore) is kept.
        sup_level = None
    if sup_orientation_invalid and sup_level in ("excellent", "caution"):
        # Invalid explicit orientation: no positive SUP advice; a "delay" from
        # gusts or confirmed thunder (orientation-independent) is kept.
        sup_level = None

    provenance = _water_sport_evidence_provenance(city)
    goods: List[str] = []
    for sport, label in _WATER_SPORT_LABELS.items():
        status, _reason = water_sport_decision(
            sport,
            wind_ms=wind_val,
            gust_ms=gust_val,
            wind_dir=wind_dir,
            wave_h=wave_h,
            thunder=local_thunder,
            thunder_known=not thunder_unknown,
            samples_aligned=sup_samples_aligned,
            shore=shore,
            provenance=provenance,
        )
        if status == "positive":
            goods.append(label)

    dir_part = f" ({card}/{shore})" if card or shore else ""
    spot_part = (
        f" @{shore_src}"
        if shore_src
        and shore_src not in (city, f"ENV:SHORE_FACE_{_env_city_key(city)}")
        else ""
    )
    env_mark = " (ENV)" if shore_src and shore_src.startswith("ENV:") else ""
    suit_txt = _wetsuit_hint(sst)
    suit_part = f" • {suit_txt}" if suit_txt else ""
    highlights: List[str] = []
    for label in goods:
        # One line per sport: a positive for one sport never covers another.
        highlights.append("🧜‍♂️ Отлично: " + label + spot_part + env_mark + dir_part + suit_part)

    # T1: a generic city orientation (or no orientation) never authorises
    # beach-specific positive SUP advice. Positive outcomes become a neutral
    # factual note; STOPs are kept without verified-geometry claims.
    sup_approximate = sup_orientation in ("approximate", "none")
    elevated_wave = (
        isinstance(wave_h, (int, float))
        and math.isfinite(float(wave_h))
        and float(wave_h) > SUP_WAVE_GOOD_MAX
        and sup_samples_aligned
    )
    if (sup_approximate and sup_level in ("excellent", "caution")) or (sup_level is None and elevated_wave):
        sup_line: Optional[str] = _sup_city_forecast_note(
            wind_ms=sup_wind,
            gust_ms=sup_gust,
            wave_h=wave_h,
            approx_offshore=sup_approximate and sup_shore == "offshore",
        )
    else:
        sup_line = _sup_guidance_line(
            sup_level,
            city=city,
            wind_ms=sup_wind,
            gust_ms=sup_gust,
            wave_h=wave_h,
            card=None if sup_approximate else sup_card,
            shore=None if sup_approximate else sup_shore,
            shore_src=None if sup_approximate else sup_shore_src,
            sst=sst,
            thunder=local_thunder,
        )
        if sup_line and sup_approximate and sup_level == "delay" and sup_level_without_shore != "delay":
            # STOP produced only by the city orientation: keep it, say it is approximate.
            sup_line = sup_line.rstrip(".") + f" • {_SUP_APPROX_OFFSHORE_NOTE}."
    if sup_line:
        highlights.append(sup_line)
    return "\n   ".join(highlights) if highlights else None


# ───────────── хэштеги ─────────────
def hashtags_line(warm_city: Optional[str], cool_city: Optional[str]) -> str:
    base = ["#Кипр", "#погода", "#здоровье"]
    if warm_city:
        base.append("#" + _ru_city(warm_city).replace(" ", ""))
    if cool_city:
        base.append("#" + _ru_city(cool_city).replace(" ", ""))
    return " ".join(base[:5])


# ───────────── AI image helpers (storm / special moons) ─────────────
def storm_visual_cues_en(storm: Dict[str, Any]) -> str:
    reasons = []
    try:
        if isinstance(storm.get("max_speed_ms"), (int, float)) and storm["max_speed_ms"] >= 13:
            reasons.append("strong wind")
        if isinstance(storm.get("max_gust_ms"), (int, float)) and storm["max_gust_ms"] >= 17:
            reasons.append("violent gusts")
        if storm.get("heavy_rain"):
            reasons.append("heavy rain")
        if storm.get("thunder"):
            reasons.append("thunderstorm")
    except Exception:
        pass
    if not reasons:
        reasons = ["storm conditions"]

    return (
        "VISUAL STORM CUES: clearly show "
        + ", ".join(reasons)
        + " — dramatic dark clouds, visible wind streaks, rough waves, rain shafts, and a high-contrast sky. "
        "No calm sea. No 'nice weather' look."
    )


def moon_goddess_prompt_en(
    *,
    date: pendulum.Date,
    phase_title_ru: str,
    percent: int,
    sign_from: str,
    sign_to: str,
    is_storm: bool,
) -> Tuple[str, str]:
    sign_from_s = zsym(str(sign_from or "")).strip()
    sign_to_s = zsym(str(sign_to or "")).strip()
    change = f"{sign_from_s}→{sign_to_s}" if (sign_from_s and sign_to_s and sign_from_s != sign_to_s) else (sign_from_s or sign_to_s or "")
    mood = "stormy and powerful" if is_storm else "mystical and serene"

    prompt = f"""
Create a cinematic, premium square illustration for a Cyprus daily forecast post.
Theme: {phase_title_ru} ({percent}% illumination), Moon sign {change if change else 'unknown'}.
Date: {date.isoformat()}.

Scene: a moon goddess over the Mediterranean coast of Cyprus at night.
The Moon is large and clearly visible, with accurate illumination consistent with {phase_title_ru}.
Atmosphere: {mood}. Elegant, magical realism, high detail, soft volumetric light.
Include subtle Cyprus coastline cues (Mediterranean cliffs, coastal pines, moonlit sea).

Style: modern cinematic digital painting, sharp details, realistic lighting, no text, no watermark.
""".strip()
    return prompt, "moon_goddess"

def _build_cy_image_moods_for_evening(
    tz_obj: pendulum.Timezone,
    storm_warning: bool,
) -> tuple[str, str, str]:
    """
    Строит более живые описания моря/суши/астро для промта картинки на ЗАВТРА.
    Выбор детерминированный от даты (чтобы ретраи не меняли картинку).
    storm_warning передаётся извне (storm_flags_for_tomorrow(...)["warning"]).
    """
    try:
        stats = day_night_stats(CY_LAT, CY_LON, tz=tz_obj.name) or {}
        tmax = stats.get("t_day_max")
        tmin = stats.get("t_night_min")
    except Exception:
        tmax = tmin = None

    # Привязываем «настроение» к завтрашней дате (вечерний пост анонсирует завтра)
    tomorrow = pendulum.today(tz_obj).add(days=1).date()
    seed = int(tomorrow.toordinal() * 10007 + (17 if storm_warning else 0))
    rnd = random.Random(seed)

    # Море
    if storm_warning:
        marine_variants = [
            "windy Mediterranean evening with strong gusts, powerful waves and a dramatic sky",
            "stormy Cyprus coastline with rough sea, fast-moving clouds and very dynamic energy",
            "dark storm clouds above the coast, loud wind and textured waves, high contrast moonlight",
        ]
    elif isinstance(tmax, (int, float)) and tmax >= 30:
        marine_variants = [
            "hot shimmering Mediterranean evening with very warm water, almost tropical, ideal for a late swim",
            "glowing hot sunset by the sea, warm breeze and dense humid air, perfect for slow seaside walks",
        ]
    elif isinstance(tmax, (int, float)) and tmax >= 24:
        marine_variants = [
            "warm Mediterranean evening with gentle breeze and calm waves, perfect for relaxed seaside walks or SUP",
            "soft golden-hour light over a warm, friendly sea, ideal for coffee by the water and an easy swim",
        ]
    elif isinstance(tmax, (int, float)) and tmax >= 18:
        marine_variants = [
            "fresh but comfortable seaside evening, a bit of wind and small waves, good for a short walk in a light jacket",
            "cooler Mediterranean evening with slightly choppy water and clear air, more for watching waves than swimming",
        ]
    else:
        marine_variants = [
            "cool windy coastal evening with noticeable waves and crisp salty air, better for watching the sea from the shore",
            "chilly Mediterranean coastline with restless water and strong breeze, cozy if you have a warm hoodie",
        ]

    marine_mood = rnd.choice(marine_variants)

    # Суша / горы
    if isinstance(tmin, (int, float)) and tmin <= 8:
        inland_variants = [
            "cold mountain-like night in the inland hills, crisp, quiet air and very clear sky",
            "chilly highland evening with fresh, thin air and a sense of silence in the Troodos area",
        ]
    elif isinstance(tmin, (int, float)) and tmin <= 14:
        inland_variants = [
            "refreshing inland evening with cooler, calmer air and a grounded mountain mood",
            "mild but fresh night in inland towns, with cooler breezes and a quieter rhythm than the coast",
        ]
    else:
        inland_variants = [
            "soft inland evening with stable, gentle air and a slower, grounded pace",
            "warm, cozy night in inland areas, less humid than the sea, good for slow walks and conversations",
        ]

    inland_mood = rnd.choice(inland_variants)

    # Астро-настрой (не перегружаем — это просто «тон»)
    astro_variants = [
        "calm, grounded Moon energy supporting gentle planning and self-care for tomorrow",
        "soft, reflective sky mood, good for closing open loops and setting simple intentions for the next day",
        "balanced and stable cosmic weather, supporting rest, recovery and slow, conscious decisions",
        "a slightly electric, inspiring night-sky mood, good for creative ideas and light re-planning",
    ]
    astro_mood_en = rnd.choice(astro_variants)

    logging.info(
        "CY_IMG: moods chosen -> storm=%s, marine=%r, inland=%r, astro=%r",
        storm_warning,
        marine_mood,
        inland_mood,
        astro_mood_en,
    )
    return marine_mood, inland_mood, astro_mood_en


# ───────────── сообщение ─────────────
def _cyprus_city_thunder_signal(city_line: Optional[str]) -> bool:
    """Positive city forecast only; negated thunder language is not evidence."""
    line = re.sub(r"<[^>]+>", "", str(city_line or ""))
    if "⛈" in line:
        return True
    if re.search(r"(?:без|нет)\s+гроз\w*|гроз\w*\s+не\s+ожида", line, flags=re.I):
        return False
    return bool(re.search(r"\bгроз(?:а|ы)\b", line, flags=re.I))


def _cyprus_morning_weather_status(storm_region: Dict[str, Any], city_thunder: bool) -> str:
    if city_thunder:
        return "локальные грозы по прогнозу"
    if storm_region.get("warning"):
        return "риск опасной погоды по прогнозу"
    # No authoritative alert input is collected here: never claim "без шторма".
    return "официальные предупреждения не проверены"


def build_message(
    region_name: str,
    sea_label: str,
    sea_cities,
    other_label: str,
    other_cities,
    tz: Union[pendulum.Timezone, str],
    mode: Optional[str] = None,
    weather_evidence: Optional[Dict[str, Any]] = None,
) -> str:
    # Защита от перепутанных аргументов (tz ←→ mode)
    if isinstance(tz, str) and tz.strip().lower() in ("morning", "evening", "am", "pm"):
        logging.warning("build_message: получен tz='%s' (похоже на mode). Перекладываю в mode.", tz)
        mode = tz
        tz = os.getenv("TZ", "Asia/Nicosia")

    logging.info(
        "build_message: mode=%s, tz=%s",
        (mode or "∅"),
        (tz if isinstance(tz, str) else getattr(tz, "name", "obj")),
    )

    tz_obj = _as_tz(tz)
    mode = (mode or os.getenv("POST_MODE") or os.getenv("MODE") or "evening").lower()
    is_morning = mode.startswith("morn")

    sea_pairs = _iter_city_pairs(sea_cities)
    other_pairs = _iter_city_pairs(other_cities)

    P: List[str] = []
    today = pendulum.today(tz_obj)
    tom = today.add(days=1)

    title_day = today if is_morning else tom
    title_word = "сегодня" if is_morning else "завтра"
    P.append(f"<b>{region_name}: погода на {title_word} ({title_day.format('DD.MM.YYYY')})</b>")

    wm_region = get_weather(CY_LAT, CY_LON) or {}
    storm_region = storm_flags_for_today(wm_region, tz_obj) if is_morning else storm_flags_for_tomorrow(wm_region, tz_obj)
    if is_morning and weather_evidence is not None:
        daily = wm_region.get("daily") or {}
        day_idx = _daily_idx_for_date(wm_region, tz_obj, today.date())
        day_code = _value_at(_pick(daily, "weathercode", "weather_code", default=[]), day_idx)
        uv_value, _ = _uv_max_for_date(wm_region, tz_obj, today.date())
        provenance = wm_region.get("_vaybometer_weather_meta") or {}
        parsed_code = _weather_code_int(day_code)
        if parsed_code in _CY_THUNDER_WMO_CODES and "гроз" not in str(storm_region.get("warning_text") or "").lower():
            existing = str(storm_region.get("warning_text") or "")
            storm_region = {
                **storm_region,
                "warning": True,
                "thunder": True,
                "warning_text": (
                    existing + ", гроза (WMO)" if existing
                    else "⚠️ <b>По прогнозу</b>: гроза (WMO)"
                ),
            }
        weather_evidence.update({
            "region_wmo_known": (
                parsed_code in (set(WMO_DESC) | _CY_PRECIP_WMO_CODES)
                and not isinstance(day_code, bool)
                and not (isinstance(day_code, float) and
                         (not math.isfinite(day_code) or not day_code.is_integer()))
            ),
            "uv_known": isinstance(uv_value, (int, float)) and math.isfinite(float(uv_value)),
            "wind_known": isinstance(storm_region.get("max_speed_ms"), (int, float)) and math.isfinite(float(storm_region["max_speed_ms"])),
            "gust_known": isinstance(storm_region.get("max_gust_ms"), (int, float)) and math.isfinite(float(storm_region["max_gust_ms"])),
            "weather_source": provenance.get("source", "unknown"),
            "weather_age_sec": provenance.get("age_sec"),
            # No authenticated official-warning observation is wired here.
            # Never upgrade a forecast warning to an official-source check.
            "official_warnings_checked": False,
            "official_warnings_source": None,
            "official_warnings_checked_at": None,
        })

    # === УТРО ===
    if is_morning:
        if weather_evidence is not None:
            # Coast is read for extrema and again for the final coastal rows.
            weather_evidence["city_checks"] = []
            weather_evidence["city_expected_checks"] = len(sea_pairs) * 2 + len(other_pairs)
        thunder_cities: List[str] = []

        def _collect_city_tmax_list(spairs, opairs):
            all_pairs = list(spairs) + list(opairs)
            out: List[Tuple[str, float]] = []
            for city, (la, lo) in all_pairs:
                tmax, _line = _city_detail_line(
                    city,
                    la,
                    lo,
                    tz_obj,
                    include_sst=False,
                    target_date=today.date(),
                    weather_evidence=weather_evidence,
                )
                if isinstance(tmax, (int, float)):
                    out.append((_ru_city(city), float(tmax)))
                latest_city = (weather_evidence or {}).get("city_checks", [])
                has_thunder = (
                    bool(latest_city and latest_city[-1].get("thunder"))
                    or _cyprus_city_thunder_signal(_line)
                )
                if has_thunder and _ru_city(city) not in thunder_cities:
                    thunder_cities.append(_ru_city(city))
            return out

        rows = _collect_city_tmax_list(sea_pairs, other_pairs)
        if thunder_cities and not storm_region.get("warning"):
            storm_region = {
                **storm_region, "warning": True,
                "warning_text": "⚠️ <b>По прогнозу</b>: локальные грозы — " + ", ".join(thunder_cities[:3]),
            }
        warm = max(rows, key=lambda x: x[1]) if rows else None
        cool = min(rows, key=lambda x: x[1]) if rows else None

        fact = get_fact(today, region_name) or ""
        fact_short = re.sub(r"\s+", " ", fact).strip()
        greeting = "👋 Доброе утро!"
        if fact_short:
            greeting += f" {fact_short} "
        if warm and cool:
            spread = ""
            if abs(warm[1] - cool[1]) >= 0.5:
                spread = f" (диапазон {cool[1]:.0f}–{warm[1]:.0f}°)"
            greeting += (
                f"Теплее всего — {_ru_city(warm[0])} ({warm[1]:.0f}°), "
                f"прохладнее — {_ru_city(cool[0])} ({cool[1]:.0f}°){spread}."
            )
        P.append(greeting.strip())

        if storm_region.get("warning"):
            P.append(storm_region["warning_text"] + " Берегите планы и закладывайте время.")
        air_now = get_air(CY_LAT, CY_LON) or {}
        if weather_evidence is not None:
            aqi = air_now.get("aqi")
            official_level = air_now.get("pollution_level") if air_now.get("src") == "cy_official" else None
            weather_evidence["air_known"] = (
                air_now.get("observation_status") == "fresh"
                and (
                    (isinstance(aqi, (int, float)) and math.isfinite(float(aqi)))
                    or (isinstance(official_level, (int, float)) and 1 <= official_level <= 4)
                )
            )
        visibility_context = get_cyprus_visibility_context(
            wm_region,
            post_type="morning",
            target_date=today.date(),
            tz=tz_obj.name,
            air_data=air_now,
        )
        visibility_line = build_cyprus_visibility_line(visibility_context, post_type="morning")
        if visibility_line:
            P.append(visibility_line)
        save_cyprus_visibility_diagnostics(
            visibility_context,
            post_type="morning",
            fog_text_added=bool(visibility_line),
        )
        # UV предупреждение (только при UV >= 6)
        uv_line = _uv_warning_line_for_morning(wm_region, tz_obj)
        if uv_line:
            P.append(uv_line)

        sea_rows_morning = _morning_sea_city_lines(
            sea_pairs, tz_obj, target_date=today.date(), weather_evidence=weather_evidence,
        )
        if sea_rows_morning:
            P.extend(sea_rows_morning)

        la_sun, lo_sun = _choose_sun_coords(sea_pairs, other_pairs)
        sun_line = sun_line_for_mode(mode, tz_obj, la_sun, lo_sun)
        if sun_line:
            P.append(sun_line)

        combo = _morning_combo_air_radiation_pollen(CY_LAT, CY_LON)
        if combo:
            P.append(combo)
            by_city = _air_by_city_line(sea_pairs + other_pairs)
            if by_city:
                P.append(by_city)
        quake_line = _cyprus_quake_line_for_morning()
        if quake_line and quake_line not in P:
            P.append(quake_line)
        bad_air, tip = _is_air_bad(air_now)
        if bad_air and tip:
            P.append(f"ℹ️ {tip}")

        kp_val = None
        kp_age = None
        kp_label = "н/д"
        if USE_WORLD_KP:
            wv, age = _fetch_world_kp()
            kp_val, kp_age = wv, age
            kp_label = _kp_status_label(kp_val)

        sw = get_solar_wind() or {}
        v, n = sw.get("speed_kms"), sw.get("density")
        wind_status = sw.get("status", "н/д")
        parts_sw = []
        if isinstance(v, (int, float)):
            parts_sw.append(f"v {v:.0f} км/с")
        if isinstance(n, (int, float)):
            parts_sw.append(f"n {n:.1f} см⁻³")
        sw_tail = (
            " — " + wind_status
            if parts_sw and isinstance(wind_status, str) and wind_status not in ("", "н/д")
            else ""
        )
        sw_chunk = (", ".join(parts_sw) + sw_tail) if parts_sw or wind_status else "н/д"

        if isinstance(kp_val, (int, float)):
            age_txt = ""
            if isinstance(kp_age, int):
                age_txt = (
                    f", {kp_age // 60} ч назад"
                    if kp_age >= 180
                    else (f", {kp_age} мин назад" if kp_age >= 0 else "")
                )
            P.append(f"🧲 Космопогода: Kp {kp_val:.1f} ({kp_label}{age_txt}) • 🌬️ {sw_chunk}")
        else:
            P.append("🧲 Космопогода: Kp н/д • 🌬️ " + sw_chunk)

        bad_air, _ = _is_air_bad(air_now)
        air_status = air_now.get("observation_status")
        air_icon = "⚪" if air_status not in (None, "fresh") else ("🟢" if not bad_air else "🟡")
        air_scope = _air_observation_city(air_now)
        air_summary = f"воздух в {air_scope} {air_icon}" if air_scope else f"воздух по текущему замеру {air_icon}"
        storm = _cyprus_morning_weather_status(storm_region, bool(thunder_cities))
        kp_status = _kp_status_label(kp_val)
        P.append(f"🔎 Итого: {air_summary} • {storm} • Kp {kp_status}")

        tips = ["вода и завтрак"]
        if not bad_air:
            tips.append("20-мин прогулка до полудня")
        tips.append(
            "короткая растяжка вечером" if not storm_region.get("warning") else "без экранов за час до сна"
        )
        P.append("✅ Сегодня: " + ", ".join(tips) + ".")

        warm_name = warm[0] if warm else None
        cool_name = cool[0] if cool else None
        P.append(hashtags_line(warm_name, cool_name))
        return "\n".join(P)

    # === ВЕЧЕР ===
    if weather_evidence is not None:
        # Reuse the already acquired target-date data; no additional provider calls.
        weather_evidence.update({
            "forecast_date": tom.date().isoformat(),
            "city_checks": [],
            "city_expected_checks": len(sea_pairs) + len(other_pairs),
            "region_weather_check": _cyprus_city_forecast_evidence(
                "Limassol", wm_region, tz_obj, tom.date()),
            "official_warnings_checked": False,
            "official_warnings_source": None,
            "official_warnings_checked_at": None,
        })
    evening_evidence_args = (
        {"target_date": tom.date(), "weather_evidence": weather_evidence}
        if weather_evidence is not None else {}
    )
    if storm_region.get("warning"):
        P.append(storm_region["warning_text"])
        P.append("———")

    sea_rows: List[tuple[float, str]] = []
    for city, (la, lo) in sea_pairs:
        tmax, line = _city_detail_line(city, la, lo, tz_obj, include_sst=True, **evening_evidence_args)
        if tmax is not None and line:
            try:
                hl = _water_highlights(city, la, lo, tz_obj)
                if hl:
                    line = line + f"\n   {hl}"
            except Exception:
                pass
            sea_rows.append((float(tmax), line))
    if sea_rows:
        P.append(f"🏖 <b>{sea_label or 'Морские города'}</b>")
        sea_rows.sort(key=lambda x: x[0], reverse=True)
        medals = ["🥵", "😎", "😌", "🥶"]
        for i, (_, text) in enumerate(sea_rows[:5]):
            med = medals[i] if i < len(medals) else "•"
            P.append(f"{med} {text}")
        P.append("———")

    oth_rows: List[tuple[float, str]] = []
    for city, (la, lo) in other_pairs:
        tmax, line = _city_detail_line(city, la, lo, tz_obj, include_sst=False, **evening_evidence_args)
        if tmax is not None and line:
            oth_rows.append((float(tmax), line))
    if oth_rows:
        P.append("🏞 <b>Континентальные города</b>")
        oth_rows.sort(key=lambda x: x[0], reverse=True)
        for _, text in oth_rows:
            P.append(text)
        P.append("———")

    air_now = get_air(CY_LAT, CY_LON) or {}
    air_line = _air_quality_line_from_data(air_now, include_pollen=False)
    if air_line:
        P.append(re.sub(r"^🏭\s*Воздух\s*:", "🏭 Воздух сейчас:", air_line, count=1))
        by_city = _air_by_city_line(sea_pairs + other_pairs)
        if by_city:
            P.append(by_city)
        P.append("———")

    visibility_context = get_cyprus_visibility_context(
        wm_region,
        post_type="evening",
        target_date=tom.date(),
        tz=tz_obj.name,
        # Today's observed AQI is not evidence for tomorrow morning.
        air_data=None,
    )
    visibility_line = build_cyprus_visibility_line(visibility_context, post_type="evening")
    if visibility_line:
        P.append(visibility_line)
    save_cyprus_visibility_diagnostics(
        visibility_context,
        post_type="evening",
        fog_text_added=bool(visibility_line),
    )

    la_sun, lo_sun = _choose_sun_coords(sea_pairs, other_pairs)
    sun_line = sun_line_for_mode(mode, tz_obj, la_sun, lo_sun)
    if sun_line:
        P.append(sun_line)

    # Астроблок: используем ту же логическую дату, что и в заголовке (tomorrow),
    # плюс при необходимости дополнительный сдвиг через ASTRO_OFFSET.
    date_for_astro = tom
    P.append(build_astro_section(date_local=date_for_astro, tz_local=tz_obj.name))

    all_rows = sea_rows + oth_rows
    warm_name = cool_name = None
    if all_rows:
        all_rows_sorted = sorted(all_rows, key=lambda x: x[0], reverse=True)
        warm_name = re.sub(
            r"^<b>(.*?)</b>.*$", r"\1",
            all_rows_sorted[0][1].split(":")[0],
        )
        cool_name = re.sub(
            r"^<b>(.*?)</b>.*$", r"\1",
            all_rows_sorted[-1][1].split(":")[0],
        )
    P.append(hashtags_line(warm_name, cool_name))

    return "\n".join(P)



# ───────────── image validation (Telegram) ─────────────
def _is_telegram_image_ok(path: Union[str, Path], min_bytes: int = 8000) -> bool:
    """Cheap sanity-check to avoid Telegram 400 Image_process_failed on broken files."""
    try:
        p = Path(path)
        if not p.exists():
            return False
        size = p.stat().st_size
        if size < int(min_bytes):
            return False
        kind = imghdr.what(str(p))
        if kind in ("jpeg", "png", "webp"):
            return True
        # signature fallback
        head = p.open("rb").read(16)
        if head.startswith(b"\xff\xd8\xff"):
            return True  # JPEG
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            return True  # PNG
        if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return True  # WEBP
    except Exception:
        return False
    return False


def _image_debug_str(path: Union[str, Path]) -> str:
    try:
        p = Path(path)
        size = p.stat().st_size if p.exists() else -1
        kind = imghdr.what(str(p)) if p.exists() else None
        return f"kind={kind}, bytes={size}"
    except Exception:
        return "kind=?, bytes=?"


# ───────────── Telegram caption helper (Cyprus evening image) ─────────────
_TELEGRAM_PHOTO_CAPTION_LIMIT = 1024


def _cyprus_short_photo_caption(full_msg: str) -> str:
    """
    Короткая подпись под фото, когда полный текст не помещается в caption (лимит 1024).
    Делаем: заголовок + (если есть) строка про шторм + маркер, что полный текст ниже.
    """
    lines = [l for l in (full_msg or "").splitlines() if l.strip()]
    if not lines:
        return "⬇️ Полный прогноз — следующим сообщением."

    out: List[str] = [lines[0]]

    for l in lines[1:6]:
        if "Штормовое предупреждение" in l or l.strip().startswith("⚠️"):
            out.append(l)
            break

    out.append("⬇️ Полный прогноз — следующим сообщением.")
    caption = "\n".join(out).strip()

    if len(caption) > _TELEGRAM_PHOTO_CAPTION_LIMIT:
        caption = caption[: _TELEGRAM_PHOTO_CAPTION_LIMIT - 1] + "…"
    return caption

_TG_CAPTION_LIMIT = 1024

def _build_short_photo_caption(full_msg: str, max_len: int = _TG_CAPTION_LIMIT) -> str:
    """
    Короткая подпись к фото, чтобы не упираться в лимит Telegram caption=1024.
    Делаем безопасно (без обрезки HTML-тегов в середине).
    """
    lines = [l.strip() for l in (full_msg or "").splitlines() if l.strip()]
    if not lines:
        return "⬇️ Полный прогноз — следующим сообщением."

    header = lines[0]
    storm_line = next((l for l in lines if "Штормовое предупреждение" in l), "")

    cand = [header]
    if storm_line:
        cand.append(storm_line)
    cand.append("⬇️ Полный прогноз — следующим сообщением.")
    caption = "\n".join(cand)

    if len(caption) <= max_len:
        return caption

    # без storm_line
    caption = "\n".join([header, "⬇️ Полный прогноз — следующим сообщением."])
    if len(caption) <= max_len:
        return caption

    # крайний случай: оставляем только заголовок (почти всегда короткий)
    if len(header) <= max_len:
        return header

    # редкий случай: если заголовок очень длинный — аккуратно обрежем, но он обычно без длинных HTML
    return header[: max_len - 1] + "…"


# ───────────── отправка ─────────────
async def send_common_post(
    bot: Bot,
    chat_id: int,
    region_name: str,
    sea_label: str,
    sea_cities,
    other_label: str,
    other_cities,
    tz: Union[pendulum.Timezone, str],
    mode: Optional[str] = None,
) -> None:
    # Собираем текст сообщения (как и раньше)
    msg = build_message(
        region_name=region_name,
        sea_label=sea_label,
        sea_cities=sea_cities,
        other_label=other_label,
        other_cities=other_cities,
        tz=tz,
        mode=mode,
    )

    # Режим
    try:
        effective_mode = (mode or os.getenv("POST_MODE") or os.getenv("MODE") or "evening").lower()
    except Exception:
        effective_mode = "evening"

    # Флаг картинки
    cy_img_env = os.getenv("CY_IMG_ENABLED", "1")
    enable_img = cy_img_env.strip().lower() not in ("0", "false", "no", "off")
    # Legacy Cyprus publisher has no qualified documentary landmark source.
    # It must not bypass the photo-only rule through a manual or OFF route.
    if enable_img:
        logging.info("CY_IMG: skipped reason=no_qualified_landmark_photo")
        enable_img = False

    logging.info(
        "CY_IMG: mode=%s, CY_IMG_ENABLED=%s -> enable_img=%s",
        effective_mode,
        cy_img_env,
        enable_img,
    )

    img_path: Optional[str] = None
    storm_warning: bool = False
    # 1) Генерация картинки (утро/вечер; приоритет: шторм > спец-луна > обычная)
    if enable_img and (effective_mode.startswith("evening") or effective_mode.startswith("morning")):
        try:
            tz_obj = _as_tz(tz)

            base_dt = pendulum.today(tz_obj)
            target_date = base_dt.date() if effective_mode.startswith("morning") else base_dt.add(days=1).date()

            # Шторм-флаг должен соответствовать фактическому дню поста
            wm_region = get_weather(CY_LAT, CY_LON) or {}
            storm_region = storm_flags_for_today(wm_region, tz_obj) if effective_mode.startswith("morning") else storm_flags_for_tomorrow(wm_region, tz_obj)
            storm_warning = bool(storm_region.get("warning"))

            # Лунный спец-эвент (если есть)
            special = lunar_special_event_for_date(target_date, tz_local=tz_obj.name)
            theme_tag = "storm" if storm_warning else (special.get("type") if isinstance(special, dict) else None) or "regular"

            prompt: str = ""
            style_name: str = "default"

            # A) Шторм — всегда главный
            if storm_warning:
                if effective_mode.startswith("evening"):
                    marine_mood, inland_mood, astro_mood_en = _build_cy_image_moods_for_evening(
                        tz_obj=tz_obj,
                        storm_warning=True,
                    )
                    prompt, style_name = build_cyprus_evening_prompt(
                        date=target_date,
                        marine_mood=marine_mood,
                        inland_mood=inland_mood,
                        astro_mood_en=astro_mood_en,
                        storm_warning=True,
                    )
                else:
                    prompt = f"""
Create a premium square illustration for a Cyprus morning forecast.
Date: {target_date.isoformat()}.

{storm_visual_cues_en(storm_region)}

Scene: Cyprus coastline and city silhouette at dawn, with clearly visible storm conditions.
Style: cinematic digital painting, high detail, realistic lighting, no text, no watermark.
""".strip()
                    style_name = "storm_morning"

                prompt = (prompt + "\n\n" + storm_visual_cues_en(storm_region)).strip()

            # B) Спец-луна (если не шторм)
            elif isinstance(special, dict) and special.get("type") in ("new_moon", "full_moon"):
                phase_title = str(special.get("title") or "Луна")
                percent = int(special.get("percent") or 0)
                sign_from = str(special.get("sign_from") or "")
                sign_to = str(special.get("sign_to") or sign_from or "")
                prompt, style_name = moon_goddess_prompt_en(
                    date=target_date,
                    phase_title_ru=phase_title,
                    percent=percent,
                    sign_from=sign_from,
                    sign_to=sign_to,
                    is_storm=False,
                )

                if effective_mode.startswith("morning"):
                    prompt = (
                        prompt
                        + "\n\nAdditional constraint: make it dawn / early morning light, but keep the Moon clearly visible."
                    )

            # C) Обычная картинка
            else:
                if effective_mode.startswith("evening"):
                    marine_mood, inland_mood, astro_mood_en = _build_cy_image_moods_for_evening(
                        tz_obj=tz_obj,
                        storm_warning=False,
                    )
                    prompt, style_name = build_cyprus_evening_prompt(
                        date=target_date,
                        marine_mood=marine_mood,
                        inland_mood=inland_mood,
                        astro_mood_en=astro_mood_en,
                        storm_warning=False,
                    )
                else:
                    # Утро: 5 стилей с авто-ротацией по дате
                    style_env = (os.getenv("CY_MORNING_STYLE", "auto") or "auto").strip().lower()
                    try:
                        seed_off = int(os.getenv("CY_MORNING_SEED_OFFSET", "0") or "0")
                    except Exception:
                        seed_off = 0

                    if style_env in ("1", "2", "3", "4", "5"):
                        style_idx = int(style_env)
                    else:
                        style_idx = ((int(target_date.toordinal()) + seed_off) % 5) + 1

                    style_variants = {
                        1: "cinematic realistic photo look, dramatic but calm",
                        2: "soft watercolor illustration, airy light, gentle textures",
                        3: "minimalist poster art, clean shapes, premium design",
                        4: "dreamy anime-inspired illustration, warm morning palette",
                        5: "3D stylized illustration, high-end render, soft shadows",
                    }
                    style_hint = style_variants.get(style_idx, style_variants[1])
                    style_name = f"cy_morning_{style_idx}"

                    try:
                        stats = day_night_stats(CY_LAT, CY_LON, tz=tz_obj.name) or {}
                        tmax = stats.get("t_day_max")
                        tmin = stats.get("t_night_min")
                    except Exception:
                        tmax = tmin = None

                    wm0 = get_weather(CY_LAT, CY_LON) or {}
                    wc0 = None
                    try:
                        wcx = (wm0.get("daily", {}) or {}).get("weathercode", [])
                        wc0 = wcx[0] if isinstance(wcx, list) and len(wcx) >= 1 else None
                    except Exception:
                        wc0 = None
                    desc0 = code_desc(wc0) or "clear conditions"

                    temp_hint = ""
                    try:
                        if isinstance(tmax, (int, float)) and isinstance(tmin, (int, float)):
                            temp_hint = f"Temperature range: {float(tmin):.0f}–{float(tmax):.0f}°C."
                    except Exception:
                        temp_hint = ""

                    prompt = f"""
Create a premium square illustration for a Cyprus morning forecast post.
Date: {target_date.isoformat()}.
Weather: {desc0}. {temp_hint}

Scene: Cyprus coastline (Mediterranean sea, rocks, coastal pines), morning sun near the horizon.
Style direction: {style_hint}.
No text, no watermark.
""".strip()

            logging.info(
                "CY_IMG: prompt selected -> mode=%s, date=%s, theme=%s, style=%s, len=%d",
                effective_mode,
                target_date.isoformat(),
                theme_tag,
                style_name,
                len(prompt),
            )

            img_dir = Path("cy_images")
            img_dir.mkdir(parents=True, exist_ok=True)

            safe_style = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(style_name) if style_name else "default")
            safe_theme = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(theme_tag) if theme_tag else "regular")
            mode_tag = "morning" if effective_mode.startswith("morning") else "evening"
            img_file = img_dir / f"cyprus_{mode_tag}_{target_date.isoformat()}_{safe_theme}_{safe_style}.jpg"

            min_bytes = int(os.getenv("CY_IMG_MIN_BYTES", "8000") or "8000")
            max_gen = int(os.getenv("CY_IMG_GEN_ATTEMPTS", "2") or "2")

            for gen_try in range(1, max_gen + 1):
                logging.info(
                    "CY_IMG: calling generate_astro_image (%d/%d) -> %s",
                    gen_try,
                    max_gen,
                    img_file,
                )
                img_path = generate_astro_image(prompt, str(img_file))
                ok = bool(
                    img_path
                    and Path(img_path).exists()
                    and _is_telegram_image_ok(img_path, min_bytes=min_bytes)
                )
                logging.info(
                    "CY_IMG: generate_astro_image returned %r (%s), ok=%s",
                    img_path,
                    _image_debug_str(img_path) if img_path else "no-file",
                    ok,
                )
                if ok:
                    break
                # remove broken file (Telegram часто отвечает Image_process_failed на мусор 0–2KB)
                try:
                    if img_path and Path(img_path).exists():
                        Path(img_path).unlink()
                except Exception:
                    pass
                img_path = None

        except Exception as exc:
            logging.exception("Cyprus image generation failed: %s", exc)
            img_path = None
    else:
        logging.info(
            "CY_IMG: skipped image generation (enable_img=%s, mode=%s)",
            enable_img,
            effective_mode,
        )

    # 2) Отправка фото (если есть) + при необходимости полный текст вторым сообщением
    if img_path and Path(img_path).exists():
        try:
            min_bytes = int(os.getenv("CY_IMG_MIN_BYTES", "8000") or "8000")
            if not _is_telegram_image_ok(img_path, min_bytes=min_bytes):
                raise RuntimeError(f"invalid image file: {_image_debug_str(img_path)}")
            logging.info("CY_IMG: sending photo %s", img_path)

            need_split = len(msg) > _TELEGRAM_PHOTO_CAPTION_LIMIT
            caption = msg if not need_split else _cyprus_short_photo_caption(msg)

            with open(img_path, "rb") as f:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=f,
                    caption=caption,
                    parse_mode=constants.ParseMode.HTML,
                )

            if need_split:
                try:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=msg,
                        parse_mode=constants.ParseMode.HTML,
                        disable_web_page_preview=True,
                        reply_to_message_id=getattr(sent, "message_id", None),
                    )
                except TypeError:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=msg,
                        parse_mode=constants.ParseMode.HTML,
                        disable_web_page_preview=True,
                    )

            return

        except Exception as exc:
            logging.exception("Sending photo failed, fallback to text: %s", exc)

    # 3) Если хотели картинку, но не получилось — лог
    if enable_img and (effective_mode.startswith("evening") or effective_mode.startswith("morning")):
        logging.warning(
            "CY_IMG: image not sent (img_path=%r, exists=%s)",
            img_path,
            bool(img_path and Path(img_path).exists()),
        )

    # 4) Фолбэк: обычное текстовое сообщение
    await bot.send_message(
        chat_id=chat_id,
        text=msg,
        parse_mode=constants.ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def main_common(
    bot: Bot,
    chat_id: int,
    region_name: str,
    sea_label: str,
    sea_cities,
    other_label: str,
    other_cities,
    tz: Union[pendulum.Timezone, str],
    mode: Optional[str] = None,
) -> None:
    await send_common_post(
        bot=bot,
        chat_id=chat_id,
        region_name=region_name,
        sea_label=sea_label,
        sea_cities=sea_cities,
        other_label=other_label,
        other_cities=other_cities,
        tz=tz,
        mode=mode,
    )


__all__ = [
    "build_message",
    "send_common_post",
    "main_common",
    "pick_tomorrow_header_metrics",
    "storm_flags_for_today",
    "storm_flags_for_tomorrow",
]
