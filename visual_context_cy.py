#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic extraction of visual facts from a Cyprus FORMAT_V2 post."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any, Mapping, Optional

from visibility_context import (
    VISIBILITY_CONDITIONS,
    normalize_number,
    normalize_visibility_m,
    visibility_condition_from_text,
)


_CITY_ALIASES = {
    "limassol": ("limassol", "лимассол"),
    "larnaca": ("larnaca", "ларнака"),
    "paphos": ("paphos", "pafos", "пафос"),
    "nicosia": ("nicosia", "никосия"),
    "paralimni": ("paralimni", "паралимни"),
    "ayia_napa": ("ayia napa", "ayia-napa", "айя-напа", "айя напа"),
    "troodos": ("troodos", "троодос"),
}
_CITY_DISPLAY = {
    "limassol": "Лимассол",
    "larnaca": "Ларнака",
    "paphos": "Пафос",
    "nicosia": "Никосия",
    "paralimni": "Паралимни",
    "ayia_napa": "Айя-Напа",
    "troodos": "Троодос",
}
_COASTAL_CITIES = {"limassol", "larnaca", "paphos", "paralimni", "ayia_napa"}

_COASTAL_WORDS = (
    "море", "моря", "морск", "вода", "воды", "у воды", "пляж", "побереж",
    "берег", "набереж", "марин", "coast", "sea", "beach", "promenade",
)
_WEATHER_WORDS = (
    "ясно", "солнеч", "облач", "пасмур", "дожд", "лив", "гроз", "шторм",
    "жар", "зной", "пыль", "дымк", "туман", "влаж", "ветер", "порыв",
    "уф", "uv", "aqi", "осад", "температур", "°",
)
_IGNORE_MARKERS = ("астро", "луна", "меркур", "венер", "марс", "зодиак", "факт дня")

_NUMBER = r"[-+]?\d+(?:[.,]\d+)?"
_TEMP_RE = re.compile(rf"(?<!\w)({_NUMBER})\s*°\s*[cс]?", re.I)
_DAY_NIGHT_TEMP_RE = re.compile(
    rf"(?<!\w)({_NUMBER})\s*/\s*({_NUMBER})\s*°\s*[cс]?", re.I
)
_RANGE_RE = re.compile(
    rf"(?<!\w)({_NUMBER})\s*(?:°\s*)?[–—-]\s*({_NUMBER})\s*°\s*[cс]?", re.I
)
_WIND_RE = re.compile(
    rf"(?:(?:ветер|ветра)\D{{0,22}})?({_NUMBER})\s*(м/с|км/ч)", re.I
)
_GUST_RE = re.compile(rf"(?:порыв\w*|gust\w*)\D{{0,18}}({_NUMBER})\s*(м/с|км/ч)", re.I)
_HUMIDITY_RE = re.compile(rf"(?:влажност\w*|humidity)\D{{0,15}}({_NUMBER})\s*%", re.I)
_UV_RE = re.compile(rf"(?:уф(?:-индекс)?|uv(?:\s*index)?)\D{{0,12}}({_NUMBER})", re.I)
_AQI_RE = re.compile(rf"\baqi\b\D{{0,12}}({_NUMBER})", re.I)
# Do not cross punctuation or unrelated weather fields from a sea mention to
# a temperature. The label must belong to the numeric value/range itself.
_SEA_TEMP_RE = re.compile(
    rf"(?<!\w)(?:(?:море|sea)(?:\s+у\s+[а-яёa-z-]+)?\s*[:=]?\s*"
    rf"(?:(?:средняя\s+)?(?:вода|температура\s+воды)\s*[:=]?\s*)?"
    rf"|(?:температура\s+воды|(?:средняя\s+)?вода)\s*[:=]?\s*)"
    rf"({_NUMBER})(?:\s*(?:°\s*[cс]?)?\s*[–—-]\s*({_NUMBER}))?\s*°\s*[cс]?",
    re.I,
)
_SEA_EMOJI_TEMP_RE = re.compile(
    rf"(?:^|(?<=•))\s*🌊\s*({_NUMBER})(?:\s*[–—-]\s*({_NUMBER}))?"
    rf"(?:\s*°\s*[cс]?)?(?=\s*(?:[.;]|•|$))", re.I,
)
_STORM_NEGATION_RE = re.compile(
    r"шторм\w*\s+не\s+ожида|без\s+шторма|штормов\w*\s+предупрежден\w*\s+нет|риск\s+шторма\s+низк",
    re.I,
)
_STORM_WIND_POSITIVE_RE = re.compile(r"\b(?:шторм\w*|шквал\w*)\b|squall|\bstorm(?:y)?\b", re.I)
_THUNDERSTORM_RE = re.compile(r"\bгроз\w*\b|thunderstorm|thunder", re.I)
_THUNDERSTORM_NEGATION_RE = re.compile(
    r"гроз\w*\s+не\s+ожида|без\s+гроз\w*|риск\s+гроз\w*\s+низк|"
    r"no\s+thunderstorms?|thunderstorms?\s+not\s+expected",
    re.I,
)
_RAIN_FACTUAL_RE = re.compile(r"дожд\w*|ливн\w*|rain|showers?", re.I)
_DRIZZLE_FACTUAL_RE = re.compile(r"морос\w*|drizzle", re.I)
_PRECIP_FACTUAL_RE = re.compile(r"дожд\w*|ливн\w*|морос\w*|rain|showers?|drizzle", re.I)
_PRECIP_EXPLICIT_RE = re.compile(
    r"осад\w*\s+(?:прогнозир\w*|ожида\w*)|ожида\w*\s+осад\w*|местами\s+осад\w*",
    re.I,
)
_PRECIP_NEGATION_RE = re.compile(
    r"осад\w*\s+не\s+ожида|без\s+осад\w*|дожд\w*\s+не\s+буд|вероятност\w*\s+осад\w*\s+низк",
    re.I,
)
_PRECIP_UNCERTAINTY_RE = re.compile(
    r"ветер\s*/\s*осад\w*\s+лучше\s+провер|осад\w*\s+лучше\s+провер|осад\w*\s+уточн|проверить\s+осад\w*|осад\w*\s+и\s+порыв\w*\s+требу\w*\s+гибк",
    re.I,
)
_DUST_RE = re.compile(
    r"пыл\w*|сахар\w+\s+пыл\w*|задымлен\w*|\bдым\s*/\s*смог\b|(?<![а-яё])дым(?!к|[а-яё])|(?<![а-яё])смог(?![а-яё])|dust|smoke|smog",
    re.I,
)
_HAZE_RE = re.compile(r"дымк\w*|туман\w*|fog|haze", re.I)
_VISIBILITY_METERS_RE = re.compile(r"(?:менее|около|до)?\s*(\d+(?:[.,]\d+)?)\s*м\b", re.I)
_MOON_PHASE_PREFIXES = ("🌑", "🌒", "🌓", "🌔", "🌕", "🌖", "🌗", "🌘", "🌙")
_DERIVED_SUMMARY_PREFIXES = (
    "✨ VayboMeter",
    "🧭 Главное",
    "⚠️ Нюанс",
    "⚠️ Главный нюанс",
    "💬 Настрой",
    "🎯 Уверенность",
    "✅ План",
    "☀️",
    "💚",
    "⚫️",
)


@dataclass
class VisualContextCY:
    post_type: str = "morning"
    weather_main: str = "unknown"
    primary_weather: str = "unknown"
    hazards: list[str] = field(default_factory=list)
    visual_forecast_period: str = "representative_daytime"
    scene_focus: str = "island_wide"
    temp_max: Optional[float] = None
    temp_min: Optional[float] = None
    wind_max: Optional[float] = None
    gust_max: Optional[float] = None
    humidity_hint: Optional[str] = None
    uv_level: Optional[str] = None
    aqi_level: Optional[str] = None
    dust_hint: Optional[str] = None
    visibility_haze: bool = False
    visibility_condition: str = "clear"
    visibility_forecast_window: str = "none"
    current_visibility_m: Optional[float] = None
    morning_min_visibility_m: Optional[float] = None
    humidity_pct: Optional[float] = None
    temperature_c: Optional[float] = None
    dew_point_c: Optional[float] = None
    dew_point_spread_c: Optional[float] = None
    weather_code: Optional[int] = None
    weather_code_source: Optional[str] = None
    observation_time: Optional[str] = None
    confidence: Optional[str] = None
    classification_reason: Optional[str] = None
    location_label: Optional[str] = None
    visibility_evidence: Optional[str] = None
    dust_vs_fog_classification: str = "clear"
    actual_precipitation: bool = False
    actual_rain: bool = False
    actual_drizzle: bool = False
    thunderstorm: bool = False
    storm_wind: bool = False
    coastal_precipitation: bool = False
    inland_precipitation: bool = False
    inland_thunder_risk: bool = False
    strong_wind: bool = False
    severe_wind: bool = False
    explicit_storm: bool = False
    sea_temp: Optional[float] = None
    sea_temp_min: Optional[float] = None
    sea_temp_max: Optional[float] = None
    sea_state_hint: Optional[str] = None
    coastal_focus: bool = False
    inland_heat_focus: bool = False
    inland_max_temp: Optional[float] = None
    hottest_city: Optional[str] = None
    coastal_temp_min: Optional[float] = None
    coastal_temp_max: Optional[float] = None
    city_weather_lines: list[str] = field(default_factory=list)
    coastal_weather_lines: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    # P1-C R4 provenance of the clear/cloudy classification.
    sky_source: str = "text"
    structured_weather_status: str = "absent"

    @property
    def visibility_m(self) -> Optional[float]:
        """Compatibility alias without fabricating either source measurement."""
        if self.morning_min_visibility_m is not None:
            return self.morning_min_visibility_m
        return self.current_visibility_m


# P1-C R4: structured visual weather contract. Built only from the already-read
# per-city target-local-date daily forecast evidence (no provider request, no RAW
# MESSAGE). It may decide clear/cloudy only; every other weather class keeps its
# existing source and priority, and anything incomplete stays unknown.
STRUCTURED_VISUAL_WEATHER_SCHEMA = "cy_visual_weather_v1"
_STRUCTURED_SOURCE = "daily_forecast_wmo"
_STRUCTURED_PERIOD = "representative_daytime"
_STRUCTURED_MAX_AGE_SEC = 1800
_STRUCTURED_FRESH_SOURCES = ("live", "cache_fresh")
# Daily WMO sky codes only. Fog, precipitation and thunder codes never become sky.
# Per-city class follows the visual taxonomy: WMO 2 (переменная облачность) is
# partly cloudy, never overcast; only WMO 3 (пасмурно) is overcast.
_STRUCTURED_SKY_WMO = {0: "clear", 1: "clear", 2: "partly_cloudy", 3: "overcast"}
# Factual city-row sky wording (same WMO descriptions the city rows are built from).
_TEXT_SKY_PATTERNS = (
    ("overcast", re.compile(r"пасмур", re.I)),
    ("partly_cloudy", re.compile(r"переменн\w*\s+облач|облачно\s+с\s+прояснен|малооблач|небольш\w*\s+облач", re.I)),
    ("cloudy_unspecified", re.compile(r"облач", re.I)),
    ("clear", re.compile(r"ясно|безоблач|солнечн", re.I)),
)
_STRUCTURED_CITY_FIELDS = (
    "city", "date", "wmo_code", "complete", "fresh", "time_aligned", "thunder",
    "weather_source", "weather_age_sec",
)
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_TEXT_DATE_RE = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{4})\b")


def build_structured_visual_weather(
    weather_evidence: Optional[Mapping[str, Any]],
    *,
    post_type: str,
    target_date: str,
    expected_city_reads: Optional[Mapping[str, int]] = None,
) -> Optional[dict[str, Any]]:
    """Copy the minimal allowlisted per-city daily forecast facts into the contract.

    ``expected_city_reads`` is the orchestrator's mandatory city set with the read
    multiplicity of the post type (it never comes from the evidence itself).
    """
    if not isinstance(weather_evidence, Mapping):
        return None
    checks = weather_evidence.get("city_checks")
    if not isinstance(checks, list):
        return None
    cities: list[dict[str, Any]] = []
    for item in checks:
        if isinstance(item, Mapping):
            cities.append({key: item.get(key) for key in _STRUCTURED_CITY_FIELDS})
        else:
            cities.append({"invalid_record": True})
    return {
        "schema": STRUCTURED_VISUAL_WEATHER_SCHEMA,
        "post_type": str(post_type or "").strip().lower(),
        "target_date": str(target_date or ""),
        "period": _STRUCTURED_PERIOD,
        "source": _STRUCTURED_SOURCE,
        "expected_city_checks": weather_evidence.get("city_expected_checks"),
        "expected_city_reads": (
            {str(key): value for key, value in expected_city_reads.items()}
            if isinstance(expected_city_reads, Mapping) else None
        ),
        "cities": cities,
    }


def _structured_city_key(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    low = value.strip().lower()
    return next((key for key, aliases in _CITY_ALIASES.items() if low in aliases), None)


def _text_target_date(text: str) -> Optional[str]:
    match = _TEXT_DATE_RE.search(str(text or ""))
    return f"{match.group(3)}-{match.group(2)}-{match.group(1)}" if match else None


def _text_city_sky(city_lines: list[str]) -> dict[str, str]:
    """Sky class stated by factual single-city weather rows (editorial lines excluded)."""
    found: dict[str, str] = {}
    for line in city_lines:
        if _is_derived_summary_line(line):
            continue
        cities = _cities_in_line(line.lower())
        if len(cities) != 1:
            continue
        label = next((name for name, pattern in _TEXT_SKY_PATTERNS if pattern.search(line)), None)
        if label is None:
            continue
        previous = found.setdefault(cities[0], label)
        if previous != label:
            found[cities[0]] = "ambiguous"
    return found


def _text_sky_compatible(structured_class: str, text_class: str) -> bool:
    if text_class == "cloudy_unspecified":
        return structured_class in {"partly_cloudy", "overcast"}
    return structured_class == text_class


def _combined_sky(classes: set[str]) -> str:
    if classes == {"clear"}:
        return "clear"
    if classes == {"overcast"}:
        return "cloudy"
    return "mixed"


def _structured_daytime_sky(
    structured: Any,
    *,
    post_type: str,
    text_target_date: Optional[str],
    scene_focus: str,
    text_city_sky: Optional[Mapping[str, str]] = None,
) -> tuple[Optional[set[str]], dict[str, Any]]:
    """Fail-closed validation. Returns (sky classes or None, diagnostics)."""
    info: dict[str, Any] = {"status": "absent", "classes": [], "cities": []}
    if structured is None:
        return None, info

    def reject(status: str) -> tuple[None, dict[str, Any]]:
        info["status"] = status
        return None, info

    if not isinstance(structured, Mapping):
        return reject("invalid_type")
    if structured.get("schema") != STRUCTURED_VISUAL_WEATHER_SCHEMA:
        return reject("invalid_schema")
    if structured.get("post_type") != post_type:
        return reject("post_type_mismatch")
    target = structured.get("target_date")
    if not isinstance(target, str) or not _ISO_DATE_RE.fullmatch(target):
        return reject("invalid_target_date")
    info["target_date"] = target
    if text_target_date is None or target != text_target_date:
        return reject("target_date_mismatch")
    if structured.get("period") != _STRUCTURED_PERIOD or structured.get("source") != _STRUCTURED_SOURCE:
        return reject("invalid_period_or_source")
    cities = structured.get("cities")
    expected = structured.get("expected_city_checks")
    if not isinstance(cities, list) or not cities:
        return reject("insufficient_no_cities")
    if type(expected) is not int or expected != len(cities):
        return reject("insufficient_city_count")
    # Every mandatory city must be read exactly as often as the post type reads it;
    # a duplicate of one city never compensates for a missing city.
    expected_reads = structured.get("expected_city_reads")
    if not isinstance(expected_reads, Mapping) or not expected_reads:
        return reject("missing_expected_city_reads")
    required: dict[str, int] = {}
    for name, count in expected_reads.items():
        key = _structured_city_key(name)
        if key is None or key in required or type(count) is not int or count < 1:
            return reject("invalid_expected_city_reads")
        required[key] = count
    if sum(required.values()) != expected:
        return reject("invalid_expected_city_reads")
    actual_reads: dict[str, int] = {}
    for item in cities:
        if not isinstance(item, Mapping) or item.get("invalid_record"):
            return reject("invalid_city_record")
        key = _structured_city_key(item.get("city"))
        if key is None:
            return reject("unknown_city")
        actual_reads[key] = actual_reads.get(key, 0) + 1
    if actual_reads != required:
        return reject("city_read_multiplicity_mismatch")

    codes: dict[str, int] = {}
    unusable: set[str] = set()
    for item in cities:
        if not isinstance(item, Mapping) or item.get("invalid_record"):
            return reject("invalid_city_record")
        key = _structured_city_key(item.get("city"))
        if key is None:
            return reject("unknown_city")
        if item.get("date") != target:
            return reject("city_date_mismatch")
        # Thunder evidence is kept even for incomplete rows; it always wins.
        if item.get("thunder") is not False:
            return reject("thunder_or_unknown_thunder")
        code = item.get("wmo_code")
        if code is not None:
            if type(code) is not int:
                return reject("invalid_wmo_code")
            if codes.setdefault(key, code) != code:
                return reject("contradictory_city_reads")
            # Precipitation, fog or any non-sky code anywhere defers to the
            # existing hazard/text logic instead of a partial sky claim.
            if code not in _STRUCTURED_SKY_WMO:
                return reject("non_sky_condition")
        age = item.get("weather_age_sec")
        complete = (
            code is not None
            and item.get("complete") is True
            and item.get("fresh") is True
            and item.get("time_aligned") is True
            and item.get("weather_source") in _STRUCTURED_FRESH_SOURCES
            and type(age) in (int, float)
            and math.isfinite(float(age))
            and 0 <= float(age) <= _STRUCTURED_MAX_AGE_SEC
        )
        if not complete:
            # One incomplete/stale read makes that city unusable, even if another
            # read of the same city was complete.
            unusable.add(key)

    present = {_structured_city_key(item.get("city")) for item in cities}
    if scene_focus == "coastal":
        relevant = {key for key in present if key in _COASTAL_CITIES}
    elif scene_focus == "inland":
        relevant = {key for key in present if key not in _COASTAL_CITIES}
    else:
        relevant = set(present)
    if not relevant:
        return reject("insufficient_geography")
    if relevant & unusable:
        return reject("insufficient_incomplete_or_stale")
    # A factual city row that states a different sky is a confirmed contradiction.
    for key, text_class in (text_city_sky or {}).items():
        if key in codes and (
            text_class == "ambiguous"
            or not _text_sky_compatible(_STRUCTURED_SKY_WMO[codes[key]], text_class)
        ):
            info["conflict_city"] = key
            return reject("conflict_with_text")
    classes = {_STRUCTURED_SKY_WMO[codes[key]] for key in relevant}
    info.update(status="valid", classes=sorted(classes), cities=sorted(relevant))
    return classes, info


def _plain_line(raw: str) -> str:
    line = re.sub(r"<[^>]+>", "", raw)
    line = line.replace("\xa0", " ")
    return re.sub(r"\s+", " ", line).strip()


def _number(value: str) -> float:
    return float(value.replace(",", "."))


# Temperature facts have their own domain; do not promote SST or point-time
# observations to the representative daily air maximum.
_SEA_ONLY_TEMP_LINE_RE = re.compile(
    r"^(?:🌊\s*)?(?:море\b|температура\s+воды\b|вода\b|sea\b)", re.I
)
_NON_DAY_TEMP_RE = re.compile(
    r"\b(?:сейчас|текущ\w*\s+температур\w*|ощуща\w*|точк[аи]\s+росы|"
    r"dew\s+point|feels\s+like|current\s+temperature|observed\s+temperature|"
    r"ночн\w*\s+температур\w*|ночной\s+минимум)\b|"
    rf"\b(?:утром|вечером|ночью)\s*(?:до\s*)?{_NUMBER}\s*°",
    re.I,
)
_DAY_SUMMARY_PREFIX_RE = re.compile(r"^(?:🌡️?\s*)?теплее всего\b", re.I)
_DAY_SUMMARY_RE = re.compile(
    rf"^(?:🌡️?\s*)?теплее всего\s*[—–-]\s*([^()]+?)\s*\(({_NUMBER})\s*°\s*[cс]?\)"
    rf"(?:\s*,\s*прохладнее\s*[—–-]\s*([^()]+?)\s*\(({_NUMBER})\s*°\s*[cс]?\))?"
    rf"(?:\s*\(диапазон\s+({_NUMBER})\s*[–—-]\s*({_NUMBER})\s*°\s*[cс]?\))?\s*\.?$",
    re.I,
)


def _split_visual_temperature_sources(line: str) -> tuple[str, list[float]]:
    """Mask only temperature parsing input; keep the original weather/sea cues."""
    air_line = line
    waters: list[float] = []
    # Mask complete labelled values/ranges, never an unrelated coastal mention.
    for pattern in (_SEA_TEMP_RE, _SEA_EMOJI_TEMP_RE):
        def mask(match: re.Match[str]) -> str:
            waters.extend(_number(value) for value in match.groups() if value is not None)
            return " " * len(match.group(0))
        air_line = pattern.sub(mask, air_line)
    if _SEA_ONLY_TEMP_LINE_RE.match(line) or line.startswith("🌫 Видимость:"):
        return "", waters
    # Explicit observation/apparent/night-only values do not establish a daily
    # maximum. Keep other independently delimited forecast fields on the row.
    air_line = " • ".join(
        part for part in re.split(r"[•;]", air_line) if not _NON_DAY_TEMP_RE.search(part)
    ).strip()
    return air_line, waters


# The canonical post spells Troodos «Тродос»; the shared alias table keeps «Троодос».
# Normalise only inside the temperature summary, without widening shared geography.
_DAY_SUMMARY_CITY_SPELLINGS = {"тродос": "troodos"}


def _daily_summary_city_key(name: str) -> Optional[str]:
    key = _structured_city_key(name)
    if key is not None:
        return key
    return _DAY_SUMMARY_CITY_SPELLINGS.get(str(name or "").strip().lower())


def _daily_summary_air_facts(line: str) -> Optional[list[tuple[str, float]]]:
    """Canonical extrema summary is derived from named target-day city maxima.

    None means this is not that summary; [] means malformed/ambiguous summary.
    """
    if not _DAY_SUMMARY_PREFIX_RE.match(line):
        return None
    match = _DAY_SUMMARY_RE.fullmatch(line)
    if match is None:
        return []
    warm_name, warm_raw, cool_name, cool_raw, low_raw, high_raw = match.groups()
    warm_city = _daily_summary_city_key(warm_name)
    if warm_city is None:
        return []
    warm = _number(warm_raw)
    facts = [(warm_city, warm)]
    if cool_name is not None:
        cool_city = _daily_summary_city_key(cool_name)
        cool = _number(cool_raw)
        if cool_city is None or cool > warm or (cool_city == warm_city and cool != warm):
            return []
        facts.append((cool_city, cool))
    if low_raw is not None and (
        cool_raw is None or _number(low_raw) != _number(cool_raw) or _number(high_raw) != warm
    ):
        return []
    return facts


def _to_ms(value: str, unit: str) -> float:
    result = _number(value)
    return result / 3.6 if unit.lower() == "км/ч" else result


def _level_from_number(value: float, thresholds: tuple[float, float, float]) -> str:
    if value >= thresholds[2]:
        return "extreme"
    if value >= thresholds[1]:
        return "high"
    if value >= thresholds[0]:
        return "moderate"
    return "low"


def _detect_post_type(text: str, explicit: Optional[str]) -> str:
    if explicit:
        value = explicit.strip().lower()
        if value not in {"morning", "evening"}:
            raise ValueError("post_type must be 'morning' or 'evening'")
        return value
    low = text.lower()
    morning_score = sum(token in low for token in ("доброе утро", "на сегодня", "сегодня"))
    evening_score = sum(token in low for token in ("добрый вечер", "на завтра", "завтра"))
    return "evening" if evening_score > morning_score else "morning"


def _cities_in_line(low: str) -> list[str]:
    return [
        canonical
        for canonical, aliases in _CITY_ALIASES.items()
        if any(alias in low for alias in aliases)
    ]


def _qualitative_level(line: str, kind: str) -> Optional[str]:
    low = line.lower()
    if kind == "uv":
        if any(x in low for x in ("экстрем", "очень высок")):
            return "extreme"
        if "высок" in low or "сильн" in low:
            return "high"
        if "средн" in low or "умерен" in low:
            return "moderate"
        if "низк" in low:
            return "low"
    if kind == "aqi":
        if any(x in low for x in ("опасн", "очень плох")):
            return "very_poor"
        if any(x in low for x in ("плох", "нездоров")):
            return "poor"
        if "умерен" in low or "средн" in low:
            return "moderate"
        if any(x in low for x in ("хорош", "чист")):
            return "good"
    return None


def _normalized_sea_state(lines: list[str]) -> Optional[str]:
    low = " ".join(lines).lower()
    if not low:
        return None
    if _STORM_NEGATION_RE.search(low):
        low = _STORM_NEGATION_RE.sub(" ", low)
    if any(token in low for token in ("шторм", "бурн", "сильн", "неспокойн", "прибой")):
        return "rough"
    if any(token in low for token in ("волн", "бриз")):
        return "breezy"
    if any(token in low for token in ("штиль", "спокойн")):
        return "calm"
    return "present"


def _has_actual_storm_signal(line: str) -> bool:
    if _is_derived_summary_line(line):
        return False
    if _STORM_NEGATION_RE.search(str(line or "")):
        return False
    return bool(_STORM_WIND_POSITIVE_RE.search(str(line or "")))


def _has_thunderstorm_signal(line: str) -> bool:
    if _is_derived_summary_line(line):
        return False
    text = str(line or "")
    if _THUNDERSTORM_NEGATION_RE.search(text):
        return False
    return bool(_THUNDERSTORM_RE.search(text))


def _is_derived_summary_line(line: str) -> bool:
    stripped = str(line or "").strip()
    return stripped.startswith(_DERIVED_SUMMARY_PREFIXES) or stripped.startswith(_MOON_PHASE_PREFIXES)


def _precipitation_is_negated_or_uncertain(line: str) -> bool:
    text = str(line or "")
    low = text.lower()
    return bool(
        _is_derived_summary_line(text)
        or _PRECIP_NEGATION_RE.search(low)
        or _PRECIP_UNCERTAINTY_RE.search(low)
    )


def _has_actual_rain(line: str) -> bool:
    text = str(line or "")
    low = text.lower()
    if _precipitation_is_negated_or_uncertain(text):
        return False
    if _RAIN_FACTUAL_RE.search(low):
        return True
    return bool(
        "гроз" in low
        and any(token in low for token in ("дожд", "лив", "rain", "wet"))
    )


def _has_actual_drizzle(line: str) -> bool:
    text = str(line or "")
    if _precipitation_is_negated_or_uncertain(text):
        return False
    return bool(_DRIZZLE_FACTUAL_RE.search(text.lower()))


def _has_actual_precipitation(line: str) -> bool:
    text = str(line or "")
    low = text.lower()
    if _precipitation_is_negated_or_uncertain(text):
        return False
    if _PRECIP_FACTUAL_RE.search(low) or _PRECIP_EXPLICIT_RE.search(low):
        return True
    if low.startswith("🌦 локально:") and "гроз" in low:
        return True
    if "гроз" in low and any(token in low for token in ("дожд", "лив", "осад", "мокр", "rain", "wet")):
        return True
    return False


def _has_dust_signal(line: str) -> bool:
    text = re.sub(r"пыльца\w*", "", str(line or ""), flags=re.I)
    return bool(_DUST_RE.search(text))


def _has_visibility_haze(line: str) -> bool:
    return bool(_HAZE_RE.search(str(line or ""))) and not _has_dust_signal(line)


def _visibility_facts(lines: list[str]) -> dict[str, Any]:
    visibility_lines = [line for line in lines if line.startswith("🌫 Видимость:")]
    if not visibility_lines:
        return {
            "condition": "clear",
            "evidence": None,
            "reported_visibility_m": None,
            "classification_reason": "no finalized visibility line",
        }
    line = visibility_lines[0]
    match = _VISIBILITY_METERS_RE.search(line)
    reported_visibility = normalize_visibility_m(match.group(1)) if match else None
    return {
        "condition": visibility_condition_from_text(line),
        "evidence": line,
        # The compact human line describes an effective/local minimum, not
        # necessarily the current observation. Keep it diagnostic-only unless
        # the sidecar metadata supplies the source-specific measurements.
        "reported_visibility_m": reported_visibility,
        "classification_reason": "parsed from finalized visibility line",
    }


def _visibility_metadata_values(metadata: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    data = metadata if isinstance(metadata, Mapping) else {}
    condition = str(data.get("condition") or data.get("visibility_condition") or "").strip()
    return {
        "condition": condition if condition in VISIBILITY_CONDITIONS else None,
        "current_visibility_m": normalize_visibility_m(data.get("current_visibility_m")),
        "morning_min_visibility_m": normalize_visibility_m(data.get("morning_min_visibility_m")),
        "humidity_pct": normalize_number(data.get("humidity_pct"), non_negative=True),
        "temperature_c": normalize_number(data.get("temperature_c")),
        "dew_point_c": normalize_number(data.get("dew_point_c")),
        "dew_point_spread_c": normalize_number(data.get("dew_point_spread_c"), non_negative=True),
        "weather_code": (
            int(value)
            if (value := normalize_number(data.get("weather_code"), non_negative=True)) is not None
            else None
        ),
        "weather_code_source": str(data.get("weather_code_source") or "").strip() or None,
        "observation_time": str(data.get("observation_time") or "").strip() or None,
        "confidence": str(data.get("confidence") or "").strip() or None,
        "classification_reason": str(data.get("classification_reason") or "").strip() or None,
        "location_label": str(data.get("location_label") or "").strip() or None,
        "evidence_source": str(data.get("evidence_source") or "").strip() or None,
    }


def _visibility_forecast_window(
    post_type: str,
    condition: str,
    finalized_visibility_line: Optional[str],
) -> str:
    if condition == "clear":
        return "none"
    if post_type == "morning":
        return "current_morning"
    if post_type == "evening" and "завтра утром" in str(finalized_visibility_line or "").lower():
        return "tomorrow_morning"
    return "none"


def _visual_forecast_period(
    post_type: str,
    visibility_window: str,
    factual_weather_lines: list[str],
) -> str:
    if visibility_window in {"current_morning", "tomorrow_morning"}:
        return visibility_window
    timed_event = re.compile(
        r"дожд\w*|ливн\w*|морос\w*|осад\w*|шторм\w*|гроз\w*|шквал\w*|"
        r"туман\w*|дымк\w*|пыл\w*|fog|rain|storm|thunder|squall|dust",
        re.I,
    )
    for line in factual_weather_lines:
        if _is_derived_summary_line(line) or not timed_event.search(line):
            continue
        low = line.lower()
        if post_type == "morning" and re.search(r"утр\w*|this morning", low):
            return "current_morning"
        if post_type == "evening" and re.search(r"завтра\s+утр\w*|tomorrow morning", low):
            return "tomorrow_morning"
        if re.search(r"ноч\w*|overnight|at night", low):
            return "overnight"
        if re.search(r"вечер\w*|вечером|in the evening", low):
            return "evening"
    return "representative_daytime"


def parse_visual_context_cy(
    text: str,
    post_type: Optional[str] = None,
    visibility_metadata: Optional[Mapping[str, Any]] = None,
    structured_weather: Optional[Mapping[str, Any]] = None,
) -> VisualContextCY:
    """Parse finalized Cyprus FORMAT_V2 text without network or model calls.

    ``structured_weather`` (P1-C R4) is the optional ``cy_visual_weather_v1``
    contract. It can only supply the representative-daytime clear/cloudy class.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")

    lines = [_plain_line(raw) for raw in text.splitlines()]
    lines = [line for line in lines if line]
    evidence: dict[str, Any] = {
        "weather_lines": [],
        "coastal_lines": [],
        "temp_candidates": [],
        "wind_candidates": [],
        "uv_candidates": [],
        "dust_lines": [],
        "haze_lines": [],
        "coastal_haze_lines": [],
        "inland_haze_lines": [],
        "generic_haze_lines": [],
        "scene_haze_lines": [],
        "visibility_lines": [],
        "precipitation_lines": [],
        "rain_lines": [],
        "drizzle_lines": [],
        "coastal_precipitation_lines": [],
        "inland_precipitation_lines": [],
        "generic_precipitation_lines": [],
        "coastal_thunder_lines": [],
        "inland_thunder_lines": [],
        "generic_thunder_lines": [],
        "coastal_storm_lines": [],
        "inland_storm_lines": [],
        "generic_storm_lines": [],
        "sea_lines": [],
        "ignored_lines": [],
    }

    temps: list[float] = []
    winds: list[float] = []
    gusts: list[float] = []
    humidity_values: list[float] = []
    uv_values: list[float] = []
    aqi_values: list[float] = []
    city_lines: list[str] = []
    coastal_lines: list[str] = []
    sea_temps: list[float] = []
    sea_state_lines: list[str] = []
    city_day_temps: dict[str, float] = {}
    coastal_day_temps: list[float] = []
    dust_lines: list[str] = []
    haze_lines: list[str] = []
    coastal_haze_lines: list[str] = []
    inland_haze_lines: list[str] = []
    generic_haze_lines: list[str] = []
    actual_precipitation = False
    actual_rain = False
    actual_drizzle = False
    coastal_precipitation = False
    inland_precipitation = False
    inland_thunder_risk = False
    weather_hits: set[str] = set()
    nicosia_hot = False
    troodos_relevant = False
    visibility_facts = _visibility_facts(lines)
    visibility_metadata_values = _visibility_metadata_values(visibility_metadata)
    visibility_condition = (
        visibility_metadata_values["condition"] or visibility_facts["condition"]
    )
    resolved_post_type = _detect_post_type(text, post_type)
    visibility_forecast_window = _visibility_forecast_window(
        resolved_post_type,
        visibility_condition,
        visibility_facts["evidence"],
    )
    if visibility_condition == "dust_haze":
        weather_hits.add("dusty")

    for line in lines:
        low = line.lower()
        cities = _cities_in_line(low)
        is_ignored = any(marker in low for marker in _IGNORE_MARKERS)
        is_weather = any(word in low for word in _WEATHER_WORDS)
        is_coastal = bool(set(cities) & _COASTAL_CITIES) or any(word in low for word in _COASTAL_WORDS)

        if is_ignored and not is_weather:
            evidence["ignored_lines"].append(line)
            continue
        if is_weather:
            evidence["weather_lines"].append(line)
        if line.startswith("🌫 Видимость:"):
            evidence["visibility_lines"].append(line)
        if cities and is_weather:
            city_lines.append(line)
        if is_coastal:
            coastal_lines.append(line)
            evidence["coastal_lines"].append(line)

        air_line, line_sea_temps = _split_visual_temperature_sources(line)
        sea_temps.extend(line_sea_temps)
        summary = _daily_summary_air_facts(air_line)
        if summary is not None:
            if summary:
                values = [value for _, value in summary]
                temps.extend(values)
                evidence["temp_candidates"].append({"line": line, "values": values})
                for city, value in summary:
                    city_day_temps[city] = max(city_day_temps.get(city, value), value)
                # An island-wide range is not a coastal range. A coastal
                # extrema pair is justified only when BOTH named ends are coastal.
                if len(summary) == 2 and all(city in _COASTAL_CITIES for city, _ in summary):
                    coastal_day_temps.extend(values)
        else:
            # Keep the legacy forecast grammar, but never assign mixed inland/
            # coastal geography to a coastal range or multiple values to one city.
            temp_is_coastal = set(cities) <= _COASTAL_CITIES if cities else is_coastal
            day_night_matches = list(_DAY_NIGHT_TEMP_RE.finditer(air_line))
            day_night_values: list[float] = []
            for match in day_night_matches:
                pair = [_number(match.group(1)), _number(match.group(2))]
                if pair[1] > pair[0]:
                    continue  # invalid max/min pair, not a higher daytime maximum
                day_night_values.extend(pair)
                evidence["temp_candidates"].append({"line": line, "values": pair})
                if len(cities) == 1:
                    city = cities[0]
                    city_day_temps[city] = max(city_day_temps.get(city, pair[0]), pair[0])
                if temp_is_coastal:
                    coastal_day_temps.append(pair[0])
            range_values: list[float] = []
            if not day_night_matches:
                for match in _RANGE_RE.finditer(air_line):
                    pair = [_number(match.group(1)), _number(match.group(2))]
                    range_values.extend(pair)
                    evidence["temp_candidates"].append({"line": line, "values": pair})
                    if temp_is_coastal:
                        coastal_day_temps.extend(pair)
            if day_night_matches:
                temps.extend(day_night_values)
            elif range_values:
                temps.extend(range_values)
            else:
                found_temps = [_number(match.group(1)) for match in _TEMP_RE.finditer(air_line)]
                if found_temps:
                    temps.extend(found_temps)
                    evidence["temp_candidates"].append({"line": line, "values": found_temps})
                    if len(found_temps) == 1:
                        for city in cities:
                            city_day_temps[city] = max(city_day_temps.get(city, found_temps[0]), found_temps[0])
                    if temp_is_coastal:
                        coastal_day_temps.extend(found_temps)

        for match in _WIND_RE.finditer(line):
            value = _to_ms(match.group(1), match.group(2))
            winds.append(value)
            evidence["wind_candidates"].append(
                {"line": line, "kind": "wind", "value_ms": round(value, 2)}
            )
        line_gusts: list[float] = []
        for match in _GUST_RE.finditer(line):
            value = _to_ms(match.group(1), match.group(2))
            gusts.append(value)
            line_gusts.append(value)
            evidence["wind_candidates"].append(
                {"line": line, "kind": "gust", "value_ms": round(value, 2)}
            )

        humidity_values.extend(_number(m.group(1)) for m in _HUMIDITY_RE.finditer(line))
        uv_line_values = [_number(m.group(1)) for m in _UV_RE.finditer(line)]
        if uv_line_values:
            uv_values.extend(uv_line_values)
            evidence["uv_candidates"].append({"line": line, "values": uv_line_values})
        aqi_values.extend(_number(m.group(1)) for m in _AQI_RE.finditer(line))

        if any(word in low for word in _COASTAL_WORDS):
            evidence["sea_lines"].append(line)
            if any(x in low for x in ("волн", "штиль", "спокойн", "бриз", "прибой")):
                sea_state_lines.append(line)

        line_has_precipitation = _has_actual_precipitation(line)
        line_has_rain = _has_actual_rain(line)
        line_has_drizzle = _has_actual_drizzle(line)
        line_has_dust = _has_dust_signal(line)
        line_has_haze = _has_visibility_haze(line)
        is_troodos_or_mountain = "troodos" in cities or any(x in low for x in ("тродос", "горы", "горн", "mountain"))

        if line_has_precipitation:
            actual_precipitation = True
            evidence["precipitation_lines"].append(line)
            if line_has_rain:
                actual_rain = True
                evidence["rain_lines"].append(line)
            if line_has_drizzle:
                actual_drizzle = True
                evidence["drizzle_lines"].append(line)
            if is_coastal:
                coastal_precipitation = True
                evidence["coastal_precipitation_lines"].append(line)
            elif cities or is_troodos_or_mountain:
                inland_precipitation = True
                evidence["inland_precipitation_lines"].append(line)
            else:
                coastal_precipitation = True
                evidence["generic_precipitation_lines"].append(line)

        if line_has_dust:
            dust_lines.append(line)
            evidence["dust_lines"].append(line)
        elif line_has_haze:
            haze_lines.append(line)
            evidence["haze_lines"].append(line)
            if set(cities) & _COASTAL_CITIES:
                coastal_haze_lines.append(line)
                evidence["coastal_haze_lines"].append(line)
            elif cities or is_troodos_or_mountain:
                inland_haze_lines.append(line)
                evidence["inland_haze_lines"].append(line)
            elif is_coastal:
                coastal_haze_lines.append(line)
                evidence["coastal_haze_lines"].append(line)
            else:
                generic_haze_lines.append(line)
                evidence["generic_haze_lines"].append(line)

        line_has_storm = _has_actual_storm_signal(line)
        line_has_thunderstorm = _has_thunderstorm_signal(line)
        if line_has_storm:
            if is_coastal:
                evidence["coastal_storm_lines"].append(line)
            elif cities or is_troodos_or_mountain:
                inland_thunder_risk = True
                evidence["inland_storm_lines"].append(line)
            else:
                evidence["generic_storm_lines"].append(line)
        if line_has_thunderstorm:
            if is_coastal:
                evidence["coastal_thunder_lines"].append(line)
            elif cities or is_troodos_or_mountain:
                inland_thunder_risk = True
                evidence["inland_thunder_lines"].append(line)
            else:
                evidence["generic_thunder_lines"].append(line)
        if line_has_rain:
            weather_hits.add("rain")
        elif line_has_drizzle:
            weather_hits.add("drizzle")
        elif line_has_precipitation:
            # Keep legacy generic precipitation routing as rain; only factual drizzle
            # gets the narrower primary_weather value.
            weather_hits.add("rain")
        if line_has_dust:
            weather_hits.add("dusty")
        if any(x in low for x in ("жар", "зной", "пекло")):
            weather_hits.add("hot")
        if any(x in low for x in ("пасмур", "облач")):
            weather_hits.add("cloudy")
        if any(x in low for x in ("ясно", "солнеч", "безоблач")):
            weather_hits.add("clear")

        line_hot = any(x in low for x in ("жар", "зной", "пекло"))
        nicosia_hot = nicosia_hot or ("nicosia" in cities and line_hot)
        troodos_relevant = troodos_relevant or ("troodos" in cities and is_weather)

    temp_max = max(temps) if temps else None
    temp_min = min(temps) if temps else None
    if temp_max is not None and temp_max >= 33:
        weather_hits.add("hot")

    coastal_focus = bool(coastal_lines)
    # Legacy/free-text haze is scene-scoped. Named inland fog/haze must not
    # contaminate an otherwise clear coastal scene, while generic island-wide
    # and real coastal evidence remain usable.
    if coastal_focus:
        scene_haze_lines = [*coastal_haze_lines, *generic_haze_lines]
    elif inland_haze_lines:
        scene_haze_lines = [*inland_haze_lines, *generic_haze_lines]
    else:
        scene_haze_lines = list(generic_haze_lines)
    evidence["scene_haze_lines"] = list(scene_haze_lines)
    weather_code_source = str(visibility_metadata_values["weather_code_source"] or "").lower()
    structured_thunderstorm = bool(
        visibility_metadata_values["weather_code"] in {95, 96, 99}
        and (
            resolved_post_type == "morning"
            or any(token in weather_code_source for token in ("forecast", "hourly", "tomorrow"))
        )
    )
    storm_wind = bool(
        evidence["coastal_storm_lines"]
        or evidence["generic_storm_lines"]
        or evidence["inland_storm_lines"]
    )
    thunderstorm = bool(
        structured_thunderstorm
        or evidence["coastal_thunder_lines"]
        or evidence["generic_thunder_lines"]
        or evidence["inland_thunder_lines"]
    )
    # Compatibility: provider/prompt logic still treats thunderstorm as an explicit
    # storm-like visual hazard. Safety-critical storm-wind copy uses storm_wind.
    explicit_storm = bool(storm_wind or thunderstorm)

    if "rain" in weather_hits:
        weather_main = "rain"
    elif "drizzle" in weather_hits:
        weather_main = "drizzle"
    elif "dusty" in weather_hits:
        weather_main = "dusty"
    elif (
        visibility_forecast_window in {"current_morning", "tomorrow_morning"}
        and visibility_condition in {"dense_fog", "fog", "mist"}
    ):
        weather_main = "fog"
    elif "hot" in weather_hits:
        weather_main = "hot"
    elif len(weather_hits & {"clear", "cloudy"}) > 1:
        weather_main = "mixed"
    elif "cloudy" in weather_hits:
        weather_main = "cloudy"
    elif "clear" in weather_hits:
        weather_main = "clear"
    else:
        weather_main = "unknown"

    uv_level = None
    if uv_values:
        uv_level = _level_from_number(max(uv_values), (3, 6, 11))
    else:
        for line in evidence["weather_lines"]:
            if "уф" in line.lower() or re.search(r"\buv\b", line, re.I):
                uv_level = _qualitative_level(line, "uv")
                if uv_level:
                    break

    aqi_level = None
    if aqi_values:
        maximum = max(aqi_values)
        if maximum > 150:
            aqi_level = "very_poor"
        elif maximum > 100:
            aqi_level = "poor"
        elif maximum > 50:
            aqi_level = "moderate"
        else:
            aqi_level = "good"
    else:
        for line in evidence["weather_lines"]:
            if "aqi" in line.lower():
                aqi_level = _qualitative_level(line, "aqi")
                if aqi_level:
                    break

    if resolved_post_type == "morning" and aqi_level in {"poor", "very_poor"} and not dust_lines:
        dust_lines.append("poor AQI/PM visibility signal")

    humidity_hint = None
    if humidity_values:
        maximum = max(humidity_values)
        humidity_hint = "high" if maximum >= 70 else "moderate" if maximum >= 45 else "low"
    elif any("влаж" in line.lower() for line in evidence["weather_lines"]):
        humidity_hint = "present"

    inland_heat_candidate = nicosia_hot or (
        temp_max is not None
        and temp_max >= 33
        and any("nicosia" in _cities_in_line(line.lower()) for line in city_lines)
    )
    inland_heat_focus = inland_heat_candidate
    if troodos_relevant:
        evidence["weather_lines"].append("INLAND_MOUNTAIN_RELEVANCE: Troodos")

    gust_max = max(gusts) if gusts else None
    wind_max = max(winds) if winds else None
    strongest_wind = max(
        [value for value in (wind_max, gust_max) if isinstance(value, (int, float))],
        default=None,
    )
    strong_wind = bool(strongest_wind is not None and strongest_wind >= 9)
    severe_wind = bool(gust_max is not None and gust_max >= 15)
    if coastal_focus and inland_heat_focus:
        scene_focus = "coast_inland_contrast"
    elif coastal_focus:
        scene_focus = "coastal"
    elif inland_heat_focus:
        scene_focus = "inland"
    else:
        scene_focus = "island_wide"
    visual_forecast_period = _visual_forecast_period(
        resolved_post_type,
        visibility_forecast_window,
        list(evidence["weather_lines"]),
    )
    # P1-C R4: the editorial text may drop the city sky descriptions. A valid
    # structured daily forecast decides clear/cloudy for the representative day
    # only when no higher-priority weather, storm or reduced visibility exists.
    sky_source = "text"
    structured_classes, structured_info = _structured_daytime_sky(
        structured_weather,
        post_type=resolved_post_type,
        text_target_date=_text_target_date(text),
        scene_focus=scene_focus,
        text_city_sky=_text_city_sky(city_lines),
    )
    if structured_classes is not None:
        blocked_by = None
        if weather_main not in {"unknown", "clear", "cloudy", "mixed"}:
            blocked_by = "higher_priority_weather"
        elif thunderstorm or explicit_storm or actual_precipitation:
            blocked_by = "storm_or_precipitation"
        elif visibility_condition != "clear":
            blocked_by = "reduced_visibility"
        elif visual_forecast_period != "representative_daytime":
            blocked_by = "non_daytime_period"
        if blocked_by:
            structured_info["status"] = f"not_applied:{blocked_by}"
        else:
            weather_main = _combined_sky(structured_classes)
            sky_source = "structured_daily_forecast"
    if structured_weather is not None and sky_source != "structured_daily_forecast":
        # A supplied but rejected/unapplied contract never leaves a text-derived
        # positive sky (editorial wording, stale data, hazards or contradictions).
        # Higher-priority weather classes are untouched.
        if weather_main in {"clear", "cloudy", "mixed"}:
            structured_info["text_sky_suppressed"] = weather_main
            weather_main = "unknown"
            sky_source = "none"
    structured_info["text_sky_hits"] = sorted(weather_hits & {"clear", "cloudy"})
    evidence["structured_weather"] = structured_info
    hazards: list[str] = []
    if inland_heat_candidate or (temp_max is not None and temp_max >= 33):
        hazards.append("heat")
    if severe_wind:
        hazards.append("severe_wind")
    elif strong_wind:
        hazards.append("strong_wind")
    if explicit_storm:
        hazards.append("storm")
    if actual_precipitation:
        hazards.append("precipitation")
    if dust_lines or visibility_condition == "dust_haze":
        hazards.append("dust")
    if visibility_condition in {"dense_fog", "fog", "mist"}:
        hazards.append("fog")
    hottest_city_key = max(city_day_temps, key=city_day_temps.get) if city_day_temps else None
    if hottest_city_key is not None and city_day_temps[hottest_city_key] != temp_max:
        hottest_city_key = None  # do not label an unmatched island maximum as a city fact

    return VisualContextCY(
        post_type=resolved_post_type,
        weather_main=weather_main,
        primary_weather=weather_main,
        hazards=hazards,
        visual_forecast_period=visual_forecast_period,
        scene_focus=scene_focus,
        temp_max=temp_max,
        temp_min=temp_min,
        wind_max=wind_max,
        gust_max=gust_max,
        humidity_hint=humidity_hint,
        uv_level=uv_level,
        aqi_level=aqi_level,
        dust_hint="; ".join(dust_lines) if dust_lines else None,
        visibility_haze=bool(scene_haze_lines),
        visibility_condition=visibility_condition,
        visibility_forecast_window=visibility_forecast_window,
        current_visibility_m=visibility_metadata_values["current_visibility_m"],
        morning_min_visibility_m=visibility_metadata_values["morning_min_visibility_m"],
        humidity_pct=visibility_metadata_values["humidity_pct"],
        temperature_c=visibility_metadata_values["temperature_c"],
        dew_point_c=visibility_metadata_values["dew_point_c"],
        dew_point_spread_c=visibility_metadata_values["dew_point_spread_c"],
        weather_code=visibility_metadata_values["weather_code"],
        weather_code_source=visibility_metadata_values["weather_code_source"],
        observation_time=visibility_metadata_values["observation_time"],
        confidence=visibility_metadata_values["confidence"],
        classification_reason=(
            visibility_metadata_values["classification_reason"]
            or visibility_facts["classification_reason"]
        ),
        location_label=visibility_metadata_values["location_label"],
        visibility_evidence=(
            visibility_metadata_values["evidence_source"]
            or visibility_facts["evidence"]
        ),
        dust_vs_fog_classification=visibility_condition,
        actual_precipitation=actual_precipitation,
        actual_rain=actual_rain,
        actual_drizzle=actual_drizzle,
        thunderstorm=thunderstorm,
        storm_wind=storm_wind,
        coastal_precipitation=coastal_precipitation,
        inland_precipitation=inland_precipitation,
        inland_thunder_risk=inland_thunder_risk,
        strong_wind=strong_wind,
        severe_wind=severe_wind,
        explicit_storm=explicit_storm,
        sea_temp=max(sea_temps) if sea_temps else None,
        sea_temp_min=min(sea_temps) if sea_temps else None,
        sea_temp_max=max(sea_temps) if sea_temps else None,
        sea_state_hint=_normalized_sea_state(sea_state_lines),
        coastal_focus=coastal_focus,
        inland_heat_focus=inland_heat_focus,
        inland_max_temp=city_day_temps.get("nicosia"),
        hottest_city=_CITY_DISPLAY.get(hottest_city_key) if hottest_city_key else None,
        coastal_temp_min=min(coastal_day_temps) if coastal_day_temps else None,
        coastal_temp_max=max(coastal_day_temps) if coastal_day_temps else None,
        city_weather_lines=city_lines,
        coastal_weather_lines=coastal_lines,
        evidence=evidence,
        sky_source=sky_source,
        structured_weather_status=str(structured_info["status"]),
    )


def has_forecast_scene_haze(ctx: VisualContextCY) -> bool:
    """Narrow provider-only exception for explicit legacy morning haze forecasts.

    This is not a sky classification or a curated asset route. The existing
    parser's scene_haze_lines already exclude named inland haze from coastal
    scenes. Require positive forecast wording as well: that list alone also
    contains advice, negations and other non-forecast mentions.
    """
    expected_period = {"morning": "current_morning", "evening": "tomorrow_morning"}.get(ctx.post_type)
    if (
        expected_period is None
        or ctx.primary_weather != "unknown"
        or ctx.weather_main != "unknown"
        or not ctx.visibility_haze
        or ctx.visibility_condition != "clear"
        or ctx.visibility_forecast_window != "none"
        or ctx.visual_forecast_period != expected_period
    ):
        return False
    lines = ctx.evidence.get("scene_haze_lines", ())
    if not isinstance(lines, (list, tuple)) or not lines:
        return False
    qualifiers = r"(?:(?:местами|локальная|л[её]гкая|влажная|небольшая)\s+)*"
    timing = r"утром\s+" if ctx.post_type == "morning" else r"завтра\s+утром\s+"
    haze = r"дымка(?:\s*/\s*туман)?"
    description = timing + qualifiers + haze
    if ctx.post_type == "morning":
        description = r"(?:" + description + "|" + qualifiers + r"утренняя\s+" + qualifiers + haze + ")"
    # Only permit the legacy factual qualifier/measurement suffixes; do not
    # turn an arbitrary sentence containing haze into affirmative evidence.
    number = r"\d+(?:[.,]\d+)?"
    suffix = (r"(?:,\s*aqi\s+" + number
              + r"(?:\s*[,/]\s*pm[₂2][.．][₅5]\s+" + number
              + r"\s*[,/]\s*pm[₁1][₀0]\s+" + number + r")?)?"
              + r"(?:,\s*море\s+(?:спокойно|у побережья))?\s*[.!]?")
    for raw in lines:
        if not isinstance(raw, str):
            return False
        line = raw.strip().lower().removeprefix("🌫").strip()
        if ":" in line:
            label, line = (part.strip() for part in line.split(":", 1))
            city = next((key for key, aliases in _CITY_ALIASES.items() if label in aliases), None)
            if city is None or (ctx.coastal_focus and city not in _COASTAL_CITIES):
                return False
        if not re.fullmatch(description + suffix, line):
            return False
    return True


__all__ = [
    "STRUCTURED_VISUAL_WEATHER_SCHEMA",
    "VisualContextCY",
    "build_structured_visual_weather",
    "parse_visual_context_cy",
]
