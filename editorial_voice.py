#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic editorial voice helpers for Cyprus VayboMeter posts."""
from __future__ import annotations

import hashlib
from datetime import date
from typing import Any, Iterable


CYPRUS_MORNING_VARIANTS = {
    "LOCAL_WEATHER": [
        "погода сегодня локально неоднородная: в разных частях острова условия могут заметно различаться.",
        "день лучше держать гибким: побережье, центр острова и горы могут ощущаться по-разному.",
    ],
    # E1 contract: bank sizes and, per index, the words that the existing visual
    # parser reads (dust, haze, heat, sky) match the previous bank, because the final
    # text including this line feeds visual fact extraction. See tools/test_e1_editorial_cy.py.
    # E1-R1 repair: HOT_UV/POOR_AIR phrases are templates. "{d}" names only the driver
    # that actually fired in the parsed evidence (see _hot_uv_driver/_poor_air_driver);
    # no references to other lines and no comparison with "usual" values.
    "HOT_UV": [
        "главный фактор дня — {d}.",
        "днём на первом плане — {d}.",
        "в фокусе дня — {d}.",
        "главное по погоде сегодня — {d}.",
    ],
    "WINDY_COAST": [
        "у воды порывы будут заметно менять ощущение комфорта.",
        "ветер сегодня заметно меняет картину дня: ощущения у моря будут меняться от порыва к порыву.",
        "море сегодня живое и шумное — ветер будет ощущаться даже с берега.",
    ],
    "POOR_AIR": [
        # E1: report the measured air signal; no causal health claims.
        "качество воздуха: {d}.",
        "сегодня стоит учитывать качество воздуха: {d}.",
        "при чувствительности к пыли стоит учитывать качество воздуха: {d}.",
    ],
    # E1: CALM is chosen when no signal fired, which can also mean missing data.
    # The caller cannot prove complete evidence, so no voice line is published.
    "CALM": [],
}

CYPRUS_EVENING_VARIANTS = {
    "LOCAL_WEATHER": [
        "погода завтра будет разной в разных концах острова — одного ощущения дня не будет.",
        "побережье, центр и горы завтра проживут день по-своему.",
    ],
    "HOT_UV": [
        "главный фактор завтра — {d}.",
        "завтра днём на первом плане — {d}.",
        "в фокусе завтрашнего дня — {d}.",
    ],
    "WINDY_COAST": [
        "у моря завтра ветер будет заметно менять ощущение комфорта.",
        "завтра побережье будет ветреным и живым — порывы заметно повлияют на ощущения у воды.",
        "ветер завтра станет главным ощущением дня у воды.",
    ],
    "POOR_AIR": [
        "качество воздуха по прогнозу на завтра: {d}.",
        "при чувствительности к пыли завтра стоит учитывать качество воздуха: {d}.",
        "завтра стоит учитывать качество воздуха: {d}.",
    ],
    "CALM": [],
}

# E1: the weekly line states what the post is based on, not a motivational rhythm.
CYPRUS_WEEKLY_VARIANTS = [
    "Ключевые ориентиры недели — в блоках погоды, моря и воздуха ниже; решения по конкретным дням лучше сверять с ежедневными прогнозами.",
    "Неделя описана по собранному прогнозу ниже; детали по дням уточнят ежедневные выпуски.",
]
CYPRUS_WEEKLY_INCOMPLETE = (
    "Полный недельный прогноз пока не собран, поэтому общих выводов о неделе нет; ориентир — ежедневные выпуски."
)


def deterministic_variant(region: str, date_value: Any, scenario: str, variants: Iterable[str]) -> str:
    choices = list(variants)
    if not choices:
        return ""
    seed = hashlib.sha256(f"{region}|{date_value}|{scenario}".encode("utf-8")).hexdigest()
    return choices[int(seed[:8], 16) % len(choices)]


def _num(value: Any) -> float | None:
    try:
        if value in (None, "", "н/д"):
            return None
        return float(str(value).replace(",", "."))
    except Exception:
        return None


def _scenario(conditions: dict[str, Any]) -> str:
    aqi = _num(conditions.get("aqi"))
    pm25 = _num(conditions.get("pm25"))
    pm10 = _num(conditions.get("pm10"))
    if (
        conditions.get("poor_air")
        or isinstance(aqi, (int, float)) and aqi >= 100
        or isinstance(pm25, (int, float)) and pm25 >= 20
        or isinstance(pm10, (int, float)) and pm10 >= 50
    ):
        return "POOR_AIR"

    if conditions.get("rain"):
        return "LOCAL_WEATHER"

    max_temp = _num(conditions.get("max_temp"))
    uv = _num(conditions.get("uv"))
    if conditions.get("heat") or conditions.get("uv_high") or isinstance(max_temp, (int, float)) and max_temp >= 32 or isinstance(uv, (int, float)) and uv >= 6:
        return "HOT_UV"

    gust = _num(conditions.get("gust"))
    wind = _num(conditions.get("wind"))
    if conditions.get("wind") or isinstance(gust, (int, float)) and gust >= 10 or isinstance(wind, (int, float)) and wind >= 6:
        return "WINDY_COAST"

    return "CALM"


def _hot_uv_driver(conditions: dict[str, Any]) -> str:
    """Name only the HOT_UV driver(s) present in the parsed evidence (thresholds of _scenario)."""
    max_temp = _num(conditions.get("max_temp"))
    uv = _num(conditions.get("uv"))
    heat = bool(conditions.get("heat")) or isinstance(max_temp, (int, float)) and max_temp >= 32
    sun = bool(conditions.get("uv_high")) or isinstance(uv, (int, float)) and uv >= 6
    if heat and sun:
        return "жара и высокий УФ"
    if heat:
        return "дневная жара"
    return "высокий УФ" if sun else ""


def _poor_air_driver(conditions: dict[str, Any]) -> str:
    """Name only the measured air parameters over the existing _scenario thresholds."""
    aqi, pm25, pm10 = (_num(conditions.get(k)) for k in ("aqi", "pm25", "pm10"))
    # "общий индекс" (AQI) avoids the token "aqi": the visual parser treats a line holding a
    # weather token and "пыл" as dust evidence, so "AQI" next to the dust wording would add a fact.
    params = [name for name, value, limit in (("общий индекс", aqi, 100), ("PM₂.₅", pm25, 20), ("PM₁₀", pm10, 50))
              if isinstance(value, (int, float)) and value >= limit]
    if params:
        names = params[0] if len(params) == 1 else ", ".join(params[:-1]) + " и " + params[-1]
        return f"{names} — в неблагоприятной зоне"
    # Explicit wording in the post ("воздух неидеален", smoke/dust) without a measured exceedance.
    return "отмечено как неидеальное" if conditions.get("poor_air") else ""


def _evidence_phrase(template: str, scenario: str, conditions: dict[str, Any]) -> str:
    if "{d}" not in template:
        return template
    driver = _hot_uv_driver(conditions) if scenario == "HOT_UV" else _poor_air_driver(conditions)
    # No evidence for the driver means no claim: publish no voice line.
    return template.replace("{d}", driver) if driver else ""


def build_morning_human_line(region: str, date_value: Any, conditions: dict[str, Any]) -> str:
    scenario = _scenario(conditions)
    phrase = deterministic_variant(region, date_value, scenario, CYPRUS_MORNING_VARIANTS[scenario])
    phrase = _evidence_phrase(phrase, scenario, conditions)
    return f"💬 По ощущениям дня: {phrase}" if phrase else ""


def build_evening_human_line(region: str, date_value: Any, conditions: dict[str, Any]) -> str:
    scenario = _scenario(conditions)
    phrase = deterministic_variant(region, date_value, f"EVENING_{scenario}", CYPRUS_EVENING_VARIANTS[scenario])
    phrase = _evidence_phrase(phrase, scenario, conditions)
    return f"💬 Настрой на завтра: {phrase}" if phrase else ""


def build_weekly_meaning(region: str, start_date: date | str, metrics: dict[str, Any]) -> str:
    # The caller passes {} when weekly coverage is incomplete: no conclusion then.
    if not metrics:
        return CYPRUS_WEEKLY_INCOMPLETE
    scenario = "WEEKLY_HOT_UV" if _num(metrics.get("tmax_max")) and float(metrics["tmax_max"]) >= 32 else "WEEKLY"
    return deterministic_variant(region, start_date, scenario, CYPRUS_WEEKLY_VARIANTS)
