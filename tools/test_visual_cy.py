#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic, offline checks for the Cyprus visual context/rules pipeline."""

from __future__ import annotations

from pathlib import Path
from datetime import date, timedelta
import hashlib
import os
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from visual_context_cy import parse_visual_context_cy
from visual_rules_cy import apply_visual_rules_cy
import image_prompt_cy_scene
from cyprus_visual_policy import cyprus_scene_macro_family
from image_prompt_cy_scene import (
    CYPRUS_VISUAL_PROMPT_VERSION,
    _CYPRUS_SCENE_FAMILIES,
    _CY_COASTAL_COMPOSITIONS,
    _CY_SCENE_COMPOSITIONS,
    _dedupe_semantic_items,
    build_cyprus_scene_prompt,
    build_cyprus_scene_prompt_with_metadata,
    build_cyprus_visual_cache_key,
)
from format_v2 import build_evening_format_v2


def _macro_scene_cue(prompt: str) -> str:
    positive, _negative = _prompt_sections(prompt)
    clauses = [part.strip() for part in positive.split(";") if part.strip()]
    scene = next((clause for clause in clauses if clause.lower().startswith("dominant ")), "")
    assert scene
    return scene.lower()


def _prompt_sections(prompt: str) -> tuple[str, str]:
    assert prompt.count(". Avoid: ") == 1
    return tuple(prompt.split(". Avoid: ", 1))  # type: ignore[return-value]


def _assert_compact_prompt_contract(prompt: str, metadata: dict[str, object]) -> None:
    positive, negative = _prompt_sections(prompt)
    positive_clauses = [part.strip(" .") for part in positive.split(";") if part.strip()]
    negative_items = [part.strip(" .") for part in negative.split(";") if part.strip(" .")]
    assert 450 <= len(prompt) <= 1600
    assert len(prompt) <= 2200
    assert len(negative_items) <= 15
    assert negative_items == _dedupe_semantic_items(negative_items)
    assert positive.lower().startswith("weather truth:")
    assert "photorealistic" in positive.lower()
    assert any(clause.lower().startswith("dominant ") for clause in positive_clauses)
    assert metadata["prompt_length_chars"] == len(prompt)
    assert int(metadata["positive_clause_count"]) >= 7
    assert metadata["negative_item_count"] == len(negative_items)
    assert int(metadata["pollinations_encoded_url_length"]) <= 3500


def _all_cues(scene) -> str:
    values = [
        scene.base_scene,
        scene.sky_cue,
        scene.light_cue,
        scene.sea_cue,
        scene.air_cue,
        scene.activity_cue,
        scene.mood_cue,
        *scene.must_show,
        *scene.must_avoid,
    ]
    return " ".join(values).lower()


def cy_morning_clear_high_uv() -> None:
    text = """
    <b>Кипр: погода на сегодня</b>
    👋 Доброе утро!
    ☀️ Ясно и жарко, Лимассол +34°, Никосия +37°.
    УФ-индекс 9 — высокий, солнце очень активное.
    Море у Ларнаки 27°, на побережье спокойно.
    """
    ctx = parse_visual_context_cy(text)
    scene = apply_visual_rules_cy(ctx)
    assert ctx.weather_main in {"clear", "hot"}
    assert ctx.uv_level == "high"
    assert "representative cyprus daytime" in scene.light_cue.lower()
    assert "strong sun cue" in scene.light_cue.lower()


def cy_morning_dust_haze() -> None:
    text = """
    Доброе утро, Кипр. Сегодня сухо.
    Пыль из Сахары и заметная дымка, AQI 112.
    Лимассол: +30°, у воды влажность 72%.
    """
    ctx = parse_visual_context_cy(text)
    scene = apply_visual_rules_cy(ctx)
    assert ctx.weather_main == "dusty"
    assert ctx.dust_hint
    assert "hazy muted sky" in scene.sky_cue.lower()
    assert "muted filtered sun" in scene.light_cue.lower()


def cy_evening_hot_coast() -> None:
    text = """
    <b>Кипр: погода на завтра</b>
    Вечером готовимся к жаркому дню: Лимассол +35°, Ларнака +36°.
    На побережье и у моря слабый бриз, вода +28°.
    """
    ctx = parse_visual_context_cy(text)
    scene = apply_visual_rules_cy(ctx)
    assert ctx.post_type == "evening"
    assert ctx.coastal_focus is True
    assert ctx.visual_forecast_period == "representative_daytime"
    assert "representative cyprus daytime" in scene.light_cue.lower()
    assert "heat shimmer" in _all_cues(scene)


def cy_evening_rain() -> None:
    text = """
    Кипр: прогноз на завтра.
    Вечером: дождь в Пафосе и Лимассоле, местами гроза и сильные порывы 14 м/с.
    На побережье мокро, море неспокойное.
    """
    ctx = parse_visual_context_cy(text)
    scene = apply_visual_rules_cy(ctx)
    assert ctx.weather_main in {"rain", "storm"}
    assert "wet promenade" in _all_cues(scene)
    assert "no beach leisure mood" in scene.activity_cue.lower()


def cy_inland_heat_nicosia() -> None:
    text = """
    Кипр: погода на завтра.
    Никосия: жара до +39°, сухо и без ветра.
    """
    ctx = parse_visual_context_cy(text)
    scene = apply_visual_rules_cy(ctx)
    assert ctx.inland_heat_focus is True
    assert "dry urban inland" in scene.base_scene.lower()
    assert "nicosia" in _all_cues(scene)


def cy_coastal_wind() -> None:
    text = """
    Доброе утро. Ларнака и Паралимни: +27°.
    На побережье ветер 8 м/с, порывы до 12 м/с, у воды свежо.
    Море с умеренной волной.
    """
    ctx = parse_visual_context_cy(text)
    scene = apply_visual_rules_cy(ctx)
    assert ctx.coastal_focus is True
    assert ctx.wind_max is not None and ctx.wind_max >= 8
    cues = _all_cues(scene)
    assert "textured mediterranean water surface" in cues
    assert "visible wind response in palm fronds and coastal grass" in cues
    assert "occasional small whitecaps" in cues


def cy_visual_negated_storm_phrase_is_not_storm() -> None:
    text = """
    Кипр: прогноз на завтра.
    Штормовых предупреждений нет, риск шторма низкий.
    Ларнака: ясно, ветер 5 м/с, порывы до 8 м/с.
    """
    ctx = parse_visual_context_cy(text, post_type="evening")
    assert ctx.weather_main != "storm"


def cy_visual_gust_17_without_storm_word_is_severe_wind_only() -> None:
    text = """
    Кипр: прогноз на завтра.
    Лимассол: ясно, ветер 7 м/с, порывы до 17 м/с.
    """
    ctx = parse_visual_context_cy(text, post_type="evening")
    scene = apply_visual_rules_cy(ctx)
    assert ctx.weather_main != "storm"
    assert ctx.severe_wind is True
    assert ctx.explicit_storm is False
    assert ctx.actual_precipitation is False
    assert scene.diagnostics["severe_wind_rule"] is True
    assert scene.diagnostics["wet_rule"] is False


def cy_visual_gust_17_with_rain_is_wet_and_severe() -> None:
    text = """
    Кипр: прогноз на завтра.
    Лимассол: местами дождь, ветер 7 м/с, порывы до 17 м/с.
    На побережье мокро.
    """
    ctx = parse_visual_context_cy(text, post_type="evening")
    scene = apply_visual_rules_cy(ctx)
    assert ctx.severe_wind is True
    assert ctx.actual_precipitation is True
    assert scene.diagnostics["severe_wind_rule"] is True
    assert scene.diagnostics["wet_rule"] is True


def cy_visual_problem_scenario_keeps_heat_wind_and_coast_inland_truth() -> None:
    text = """
    🌅 Кипр завтра (20.07.2026)
    🏙 Никосия — 38/24 °C • жарко • переменная облачность
    🏙 Лимассол — 33/24 °C • переменная облачность • ветер 8 м/с, порывы до 15 м/с • 🌊 28°C
    🏙 Ларнака — 32/24 °C • облачно • ветер 7 м/с • 🌊 29°C
    ✅ План завтра: тень в центре, у моря проверить порывы.
    #Кипр #погода
    """
    ctx = parse_visual_context_cy(text, post_type="evening")
    assert ctx.weather_main == "hot"
    assert ctx.primary_weather == "hot"
    assert ctx.hazards == ["heat", "severe_wind"]
    assert ctx.severe_wind is True
    assert ctx.explicit_storm is False
    assert ctx.actual_precipitation is False
    assert ctx.visual_forecast_period == "representative_daytime"
    assert ctx.coastal_focus is True
    assert ctx.inland_heat_focus is True
    assert ctx.scene_focus == "coast_inland_contrast"
    assert ctx.inland_max_temp == 38
    assert ctx.coastal_temp_min == 32
    assert ctx.coastal_temp_max == 33

    prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(text, post_type="evening")
    positive, negative = _prompt_sections(prompt)
    positive_low = positive.lower()
    negative_low = negative.lower()
    for cue in (
        "weather truth",
        "hot cyprus daytime",
        "inland heat haze",
        "breezy mediterranean coast",
        "representative daytime tomorrow",
    ):
        assert cue in positive_low
    for cue in ("no rain", "no storm", "no night", "no moon-led scene"):
        assert cue in negative_low
    for leak in ("rainy", "raindrops", "stormy evening", "dark blue hour", "wet coast"):
        assert leak not in positive_low
    assert metadata["primary_weather"] == "hot"
    assert metadata["hazards"] == "heat,severe_wind"
    assert metadata["scene_focus"] == "coast_inland_contrast"
    current_air = parse_visual_context_cy(
        text + "\n🏭 Воздух сейчас: AQI 130.",
        post_type="evening",
    )
    assert current_air.primary_weather == "hot"
    assert current_air.dust_hint is None
    assert "dust" not in current_air.hazards


def cy_visual_explicit_dry_storm_keeps_rain_false() -> None:
    text = """
    🌅 Кипр завтра (21.07.2026)
    ⚠️ Официальное предупреждение: штормовой ветер у западного побережья, без осадков.
    🏙 Пафос — 29/23 °C • облачно • порывы до 16 м/с.
    """
    ctx = parse_visual_context_cy(text, post_type="evening")
    scene = apply_visual_rules_cy(ctx)
    prompt, _style = build_cyprus_scene_prompt(text, post_type="evening")
    positive, negative = _prompt_sections(prompt)
    assert ctx.explicit_storm is True
    assert ctx.actual_precipitation is False
    assert ctx.severe_wind is True
    assert scene.diagnostics["explicit_storm_rule"] is True
    assert scene.diagnostics["wet_rule"] is False
    assert "storm: explicitly confirmed" in positive.lower()
    assert "factual rain" not in positive.lower()
    assert "no rain" in negative.lower()
    editorial = parse_visual_context_cy(
        "Кипр завтра.\n⚠️ Главный нюанс: штормовой характер дня лучше перепроверить утром.\nЛарнака: облачно.",
        post_type="evening",
    )
    assert editorial.explicit_storm is False
    current_wmo = parse_visual_context_cy(
        "Кипр завтра.\nЛарнака: облачно.",
        post_type="evening",
        visibility_metadata={"weather_code": 95, "weather_code_source": "current_observation"},
    )
    forecast_wmo = parse_visual_context_cy(
        "Кипр завтра.\nЛарнака: облачно.",
        post_type="evening",
        visibility_metadata={"weather_code": 95, "weather_code_source": "hourly_tomorrow"},
    )
    assert current_wmo.explicit_storm is False
    assert forecast_wmo.explicit_storm is True


def cy_visual_precipitation_uncertainty_is_not_rain() -> None:
    false_cases = (
        "осадки не ожидаются",
        "без осадков",
        "дождя не будет",
        "вероятность осадков низкая",
        "ветер/осадки лучше проверить утром",
        "осадки уточнить утром",
        "проверить осадки перед поездкой",
        "осадки и порывы требуют гибкого плана",
        "на побережье мокрые камни после полива",
        "✨ VayboMeter завтра: 6.4/10 — с оговорками; осадки и порывы требуют гибкого плана.",
        "🎯 Уверенность: температура высокая; ветер/осадки лучше проверить утром.",
    )
    for phrase in false_cases:
        ctx = parse_visual_context_cy("Кипр завтра.\n" + phrase, post_type="evening")
        assert ctx.actual_precipitation is False, phrase

    factual = parse_visual_context_cy("Кипр завтра.\nЛимассол: местами дождь, ветер 4 м/с.", post_type="evening")
    assert factual.actual_precipitation is True



def cy_visual_drizzle_is_wet_but_not_rain() -> None:
    text = """
    Кипр: прогноз на завтра.
    Лимассол: утром морось, ветер 4 м/с.
    """
    ctx = parse_visual_context_cy(text, post_type="evening")
    scene = apply_visual_rules_cy(ctx)
    assert ctx.actual_precipitation is True
    assert ctx.actual_drizzle is True
    assert ctx.actual_rain is False
    assert ctx.primary_weather == "drizzle"
    assert scene.diagnostics["wet_rule"] is True


def cy_visual_thunderstorm_is_independent_from_storm_wind() -> None:
    thunder = parse_visual_context_cy(
        "Кипр завтра.\nПафос: местами гроза, ветер 4 м/с.",
        post_type="evening",
    )
    assert thunder.thunderstorm is True
    assert thunder.storm_wind is False
    assert thunder.actual_rain is False

    explicit_wind = parse_visual_context_cy(
        "Кипр завтра.\nПафос: штормовой ветер, без осадков.",
        post_type="evening",
    )
    assert explicit_wind.storm_wind is True
    assert explicit_wind.actual_rain is False

    inland = parse_visual_context_cy(
        "Кипр завтра.\nЛарнака: ясно.\nТроодос: местами гроза.",
        post_type="evening",
    )
    assert inland.coastal_focus is True
    assert inland.inland_thunder_risk is True
    assert inland.thunderstorm is True
    assert inland.storm_wind is False


def cy_visual_ordinary_haze_is_not_dust() -> None:
    text = """
    Кипр: прогноз на завтра.
    Ларнака: локальная утренняя дымка/туман, AQI 40, море у побережья.
    """
    ctx = parse_visual_context_cy(text, post_type="evening")
    scene = apply_visual_rules_cy(ctx)
    cues = _all_cues(scene)
    assert ctx.visibility_haze is True
    assert not ctx.dust_hint
    assert scene.diagnostics["dust_rule"] is False
    assert "soft humid" in cues
    assert "beige-gold" not in cues
    assert "suspended dust" not in cues


def cy_inland_only_haze_does_not_bleed_into_clear_coastal_scene() -> None:
    text = """
    Добрый вечер, Кипр. 2026-10-05
    Ларнака: ясно, море спокойно.
    Никосия: утром туман.
    Троодос: местами дымка в горах.
    """
    visibility_metadata = {
        "condition": "clear",
        "weather_code": 1,
        "weather_code_source": "hourly_tomorrow",
    }
    ctx = parse_visual_context_cy(text, post_type="evening", visibility_metadata=visibility_metadata)
    scene = apply_visual_rules_cy(ctx)
    prompt, _style = build_cyprus_scene_prompt(
        text,
        post_type="evening",
        visibility_metadata=visibility_metadata,
    )
    assert ctx.coastal_focus is True
    assert ctx.visibility_condition == "clear"
    assert ctx.visibility_haze is False
    assert scene.diagnostics["visibility_haze_rule"] is False
    assert "Soft humid haze with reduced distant visibility" not in prompt
    assert ctx.evidence["inland_haze_lines"]
    assert ctx.evidence["scene_haze_lines"] == []


def cy_coastal_haze_remains_scene_relevant_when_structured_visibility_is_clear() -> None:
    text = """
    Добрый вечер, Кипр. 2026-10-05
    Ларнака: утром локальная дымка, море спокойно.
    Никосия: ясно.
    """
    visibility_metadata = {
        "condition": "clear",
        "weather_code": 1,
        "weather_code_source": "hourly_tomorrow",
    }
    ctx = parse_visual_context_cy(text, post_type="evening", visibility_metadata=visibility_metadata)
    scene = apply_visual_rules_cy(ctx)
    prompt, _style = build_cyprus_scene_prompt(
        text,
        post_type="evening",
        visibility_metadata=visibility_metadata,
    )
    assert ctx.visibility_haze is True
    assert scene.diagnostics["visibility_haze_rule"] is True
    assert "Soft humid haze with reduced distant visibility" in prompt
    assert ctx.evidence["coastal_haze_lines"]


def cy_visual_dust_haze_is_dust() -> None:
    text = """
    Кипр: прогноз на завтра.
    Ларнака: пылевая дымка, AQI 110, море у побережья.
    """
    ctx = parse_visual_context_cy(text, post_type="evening")
    scene = apply_visual_rules_cy(ctx)
    cues = _all_cues(scene)
    assert ctx.dust_hint
    assert scene.diagnostics["dust_rule"] is True
    assert "beige-gold" in cues or "suspended dust" in cues


def cy_no_baltic_leak() -> None:
    text = """
    Доброе утро, Кипр. Лимассол +29°, ясно.
    Море спокойное, лёгкий ветер 3 м/с.
    """
    scene = apply_visual_rules_cy(parse_visual_context_cy(text))
    positive_cues = " ".join(
        [
            scene.base_scene,
            scene.sky_cue,
            scene.light_cue,
            scene.sea_cue,
            scene.air_cue,
            scene.activity_cue,
            scene.mood_cue,
            *scene.must_show,
        ]
    ).lower()
    forbidden = ("baltic", "kaliningrad", "kld")
    assert not any(word in positive_cues for word in forbidden)


def cy_prompt_morning_sanitized() -> None:
    message = """
    <b>Кипр: погода на сегодня</b>
    Доброе утро. Лимассол +32°, ясно, УФ-индекс 9.
    Море спокойное, на побережье лёгкая дымка.
    Moon poster weather card with logo, text and Baltic sunset.
    """
    prompt, style, metadata = build_cyprus_scene_prompt_with_metadata(message, post_type="morning")
    low = prompt.lower()
    positive, negative = _prompt_sections(prompt)
    assert "mediterranean" in low
    assert "daylight" in low
    assert "representative cyprus daytime" in low
    assert "representative daytime today" in low
    assert "natural shadows" in low
    assert "weather card" not in low
    assert "baltic sunset" not in low
    assert "no text or logo" in negative.lower()
    assert "no watermark or signature" in negative.lower()
    assert "no illustration or fantasy" in negative.lower()
    assert "no night" in negative.lower()
    assert "no moon-led scene" in negative.lower()
    for forbidden in ("sunrise", "sunset", "moon", "night", "baltic", "kaliningrad"):
        assert not re.search(rf"\b{forbidden}\b", positive.lower())
    assert style.startswith("cyprus_morning_mediterranean_landscape_")
    assert re.search(r"_[0-9a-f]{8}$", style)
    _assert_compact_prompt_contract(prompt, metadata)


def cy_prompt_evening_dust_heat() -> None:
    message = """
    Кипр: прогноз на завтра.
    Никосия: жара до +39°, сухой воздух.
    Ларнака и Лимассол: пыль, дымка, AQI 118, у моря +35°.
    """
    prompt, style = build_cyprus_scene_prompt(message, post_type="evening")
    low = prompt.lower()
    assert "dust" in low or "haze" in low
    assert "heat shimmer" in low
    assert "baltic" not in low
    assert "kaliningrad" not in low
    assert style.startswith("cyprus_evening_mediterranean_landscape_")
    assert re.search(r"_[0-9a-f]{8}$", style)


def cy_prompt_rain_not_leisure() -> None:
    message = """
    Кипр: прогноз на завтра.
    Пафос и Лимассол: дождь, местами гроза, порывы 13 м/с.
    На побережье мокро, море неспокойное.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="evening")
    low = prompt.lower()
    assert "rain clouds" in low
    assert "factual rain" in low
    assert "wet coastal surfaces" in low
    for forbidden in ("beach leisure", "party", "vacation", "carefree swimming"):
        assert forbidden not in low
    assert "no illustration or fantasy" in low


def cy_prompt_generic_warning_gust_10_is_windy_not_storm() -> None:
    message = """
    27.06.2026
    Кипр завтра.
    ⚠️ Предупреждение: высокий УФ.
    Ларнака: ясно, ветер 6 м/с, порывы до 10 м/с, море у побережья.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="evening")
    low = prompt.lower()
    assert "gusty wind visible in textured water and leaning coastal grass" in low
    assert "dramatic rain clouds" not in low
    assert "storm: not confirmed" in low
    assert "no storm" in low


def cy_prompt_gust_13_has_whitecaps_without_flat_water() -> None:
    message = """
    27.06.2026
    Кипр завтра.
    Лимассол: ясно, ветер 7 м/с, порывы до 13 м/с, море у побережья.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="evening")
    low = prompt.lower()
    assert "gusty wind visible in textured water and leaning coastal grass" in low
    assert "occasional small whitecaps" in low
    assert "no mirror-flat water" in low
    assert "still vegetation" in low


def cy_prompt_dry_gust_17_does_not_create_rain() -> None:
    message = """
    27.06.2026
    Кипр завтра.
    Лимассол: ясно, ветер 7 м/с, порывы до 17 м/с, море у побережья.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="evening")
    low = prompt.lower()
    assert "strong dry coastal wind in textured water" in low
    assert "frequent small whitecaps" in low
    assert "leaning coastal grass" in low
    assert "dry promenade" in low
    assert "dry coastal" in low
    assert "dramatic rain clouds" not in low
    assert "wet promenade" not in low
    assert "rain-darkened coast" not in low


def cy_prompt_evening_high_uv_has_no_direct_sun_cue() -> None:
    message = """
    27.06.2026
    Кипр завтра.
    Ларнака: тепло, УФ-индекс 9, море спокойное.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="evening")
    low = prompt.lower()
    assert "strong direct sunlight" not in low
    assert "strong sun cue" not in low
    assert "strong sunlight cue" not in low


def cy_prompt_morning_high_uv_keeps_direct_sun_cue() -> None:
    message = """
    27.06.2026
    Кипр сегодня.
    Ларнака: ясно, УФ-индекс 9, море спокойное.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="morning")
    low = prompt.lower()
    assert "crisp direct sunlight" in low


def cy_prompt_real_evening_wind_moon_haze_has_no_rain_or_dust_contradictions() -> None:
    message = """
    27.06.2026
    Кипр завтра.
    Никосия: жара до 37°, УФ-индекс 9.
    Ларнака: локальная утренняя дымка/туман, AQI 40, PM₂.₅ 8 / PM₁₀ 14.
    Лимассол: ясно, ветер 7 м/с, порывы до 17 м/с, море у побережья.
    🌖 Убывающая Луна в ♐ — мягкий вечерний ритм.
    ✨ 92% освещённости — Луна яркая.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="evening")
    low = prompt.lower()
    assert "representative daytime tomorrow" in low
    assert "realistic waning gibbous moon" not in low
    assert "blue-hour" not in low
    assert "strong dry coastal wind in textured water and leaning coastal grass" in low
    assert "frequent small whitecaps" in low
    assert "dry promenade" in low
    assert "dry promenade and rocks" in low
    assert "dramatic rain clouds" not in low
    assert "wet promenade" not in low
    assert "rain-darkened coast" not in low
    assert "strong direct sunlight" not in low
    assert "beige-gold dust" not in low
    assert "suspended dust" not in low
    assert "no moon-led scene" in low


DRY_SEVERE_WIND_SOURCE = """<b>🌅 Кипр: погода на завтра (27.06.2026)</b>
✨ VayboMeter завтра: 7.2/10 — хорошо; сильная жара, порывы у моря.
🏖 <b>Морские города</b>
Лимассол: 34/25 °C • ясно • 💨 7 м/с • порывы до 17 м/с
Ларнака: 33/24 °C • локальная утренняя дымка/туман • 💨 6 м/с • порывы до 12 м/с
———
🏞 <b>Континентальные города</b>
Никосия: 37/25 °C • ясно • УФ-индекс 9
———
🏭 Воздух: AQI 40 (низкий) • PM₂.₅ 8 / PM₁₀ 14
🌅 Рассвет завтра: 05:37
🌖 Убывающая Луна в ♐ — мягкий вечерний ритм.
✨ 92% освещённости — Луна яркая.
💚 В плюсе: планы.
#Кипр #погода #здоровье #Никосия #Тродос
"""


WET_SEVERE_WIND_SOURCE = """<b>🌅 Кипр: погода на завтра (27.06.2026)</b>
✨ VayboMeter завтра: 6.8/10 — рабочий день; порывы у моря.
🏖 <b>Морские города</b>
Лимассол: 30/24 °C • местами дождь • 💨 7 м/с • порывы до 17 м/с
Ларнака: 31/24 °C • ясно • 💨 6 м/с
———
🏞 <b>Континентальные города</b>
Никосия: 34/24 °C • ясно
———
🌅 Рассвет завтра: 05:37
🌖 Убывающая Луна в ♐ — мягкий вечерний ритм.
✨ 92% освещённости — Луна яркая.
💚 В плюсе: планы.
#Кипр #погода #здоровье #Никосия #Тродос
"""


def cy_prompt_format_v2_dry_severe_wind_advice_does_not_create_rain() -> None:
    final_text = build_evening_format_v2("Кипр", DRY_SEVERE_WIND_SOURCE)
    assert "порывы лучше перепроверить утром" in final_text
    prompt, _style = build_cyprus_scene_prompt(final_text, post_type="evening")
    low = prompt.lower()
    assert "strong dry coastal wind in textured water" in low
    assert "frequent small whitecaps" in low
    assert "leaning coastal grass" in low
    assert "dry promenade" in low
    assert "representative daytime tomorrow" in low
    assert "realistic waning gibbous moon" not in low
    assert "dramatic rain clouds" not in low
    assert "wet promenade" not in low
    assert "rain-darkened coast" not in low


LOCAL_MOUNTAIN_THUNDER_SOURCE = """<b>🌅 Кипр: погода на завтра (27.06.2026)</b>
✨ VayboMeter завтра: 8.1/10 — хорошо для обычных дел.
🏖 <b>Морские города</b>
Ларнака: 30/25 °C • переменная облачность • 💨 7 м/с • порывы до 12 м/с
Лимассол: 30/23 °C • переменная облачность • 💨 8 м/с • порывы до 11 м/с
Паралимни: 29/25 °C • облачно с прояснениями • 💨 6 м/с • порывы до 10 м/с
Пафос: 28/24 °C • переменная облачность • 💨 6 м/с • порывы до 9 м/с
———
🏞 <b>Континентальные города</b>
Никосия: 33/24 °C • жарко
Тродос: 25/18 °C • возможна гроза в горах
———
🏭 Воздух: AQI 48 (низкий) • PM₂.₅ 12 / PM₁₀ 19
🌅 Рассвет завтра: 05:37
🌇 Закат завтра: 20:05
🌖 Убывающая Луна в ♐ — мягкий вечерний ритм.
✨ 92% освещённости — Луна яркая.
💚 В плюсе: планы.
#Кипр #погода #здоровье #Никосия #Тродос
"""


def cy_prompt_local_mountain_thunder_keeps_coast_dry_and_windy() -> None:
    final_text = build_evening_format_v2("Кипр", LOCAL_MOUNTAIN_THUNDER_SOURCE)
    prompt, _style, meta = build_cyprus_scene_prompt_with_metadata(final_text, post_type="evening")
    low = prompt.lower()
    assert meta["cloud_haze_category"] == "inland_cloud_development"
    assert "distant convective cloud towers over troodos" in low
    assert "gusty wind visible in textured water and leaning coastal grass" in low
    assert "occasional small whitecaps" in low
    assert "dry coast" in low
    assert "dramatic rain clouds" not in low
    assert "wet promenade" not in low
    assert "rain-darkened coast" not in low


def cy_prompt_small_harbour_scene_has_harbour_logic() -> None:
    scenario = """
    2026-07-01
    Кипр завтра.
    Лимассол и Ларнака: тёплый вечер у моря, ветер 6 м/с, порывы до 10 м/с.
    🌙 Растущая Луна в ♐.
    """
    selected: tuple[str, str, dict[str, str]] | None = None
    for attempt in range(20):
        prompt, style, meta = build_cyprus_scene_prompt_with_metadata(
            scenario,
            post_type="evening",
            variation_attempt=attempt,
        )
        if meta["selected_scene"] == "small_harbour":
            selected = (prompt, style, meta)
            break
    assert selected is not None
    prompt, _style, meta = selected
    low = prompt.lower()
    assert meta["selected_scene"] == "small_harbour"
    assert "linear stone harbour basin and quay" in low
    assert "mooring posts" in low
    assert "low waterfront buildings" in low
    assert "no scenic curved tourist bay" in low


def cy_prompt_format_v2_wet_severe_wind_keeps_rain_visual() -> None:
    final_text = build_evening_format_v2("Кипр", WET_SEVERE_WIND_SOURCE)
    prompt, _style = build_cyprus_scene_prompt(final_text, post_type="evening")
    low = prompt.lower()
    assert "rain clouds" in low
    assert "factual rain" in low
    assert "wet coastal surfaces" in low


def cy_prompt_no_raw_source_hints() -> None:
    message = """
    <b>Кипр: погода на завтра</b>
    Ларнака +34°, Никосия +38°.
    Море у Ларнаки +28°, вода спокойная, на побережье солнечно.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="evening")
    assert "source:" not in prompt.lower()
    assert "°" not in prompt
    assert not re.search(r"[\u0400-\u04FF]", prompt)
    assert "<b>" not in prompt.lower()


def cy_prompt_coastal_priority_over_nicosia() -> None:
    message = """
    Кипр: прогноз на завтра.
    Лимассол +34°, Ларнака +35°, Никосия +39°.
    Море у Ларнаки +28°, порывы до 15 м/с, на побережье жарко.
    """
    prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(message, post_type="evening")
    low = prompt.lower()
    assert metadata["selected_scene"] not in {
        "inland_urban_rooftop",
        "troodos_landscape",
        "inland_village",
        "dry_inland_landscape",
    }
    assert any(term in low for term in ("sea", "water", "beach", "harbour", "coastal", "salt-lake"))
    assert metadata["scene_focus"] == "coast_inland_contrast"
    assert "inland heat haze" in low
    assert "breezy mediterranean coast" in low


def cy_prompt_inland_only_when_no_coast() -> None:
    message = """
    Кипр: прогноз на завтра.
    Никосия: жара до +40°, сухой воздух, УФ-индекс 10.
    Ветер 3 м/с, порывы до 6 м/с.
    """
    prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(message, post_type="evening")
    low = prompt.lower()
    assert metadata["selected_scene"] in {
        "inland_urban_rooftop",
        "troodos_landscape",
        "inland_village",
        "dry_inland_landscape",
    }
    assert any(term in low for term in ("nicosia", "troodos", "inland"))
    assert "uninterrupted sea and coast" not in low
    assert "mediterranean coast" not in low
    assert "coastal promenade" not in low


def cy_prompt_controlled_variety_is_stable() -> None:
    message = """
    19.06.2026
    Кипр: прогноз на завтра.
    Лимассол +34°, Ларнака +35°.
    Море спокойное, на побережье солнечно и жарко.
    """
    prompt_a, _, metadata_a = build_cyprus_scene_prompt_with_metadata(message, post_type="evening")
    prompt_b, _, metadata_b = build_cyprus_scene_prompt_with_metadata(message, post_type="evening")
    assert prompt_a == prompt_b
    assert metadata_a["selected_scene"] == metadata_b["selected_scene"]
    assert metadata_a["visual_archetype"] == metadata_b["visual_archetype"]
    assert metadata_a["cache_key"] == metadata_b["cache_key"]
    assert _macro_scene_cue(prompt_a).startswith("dominant ")
    assert "heat shimmer" in prompt_a.lower()
    assert "baltic" not in prompt_a.lower()


def cy_prompt_morning_evening_same_date_differ() -> None:
    message = """
    20.06.2026
    Кипр: прогноз.
    Лимассол +34°, Ларнака +35°.
    Море спокойное, на побережье солнечно и жарко.
    """
    morning, morning_style = build_cyprus_scene_prompt(message, post_type="morning")
    evening, evening_style = build_cyprus_scene_prompt(message, post_type="evening")
    assert morning != evening
    assert morning_style != evening_style
    assert "daylight" in morning.lower()
    assert "representative daytime today" in morning.lower()
    assert "representative daytime tomorrow" in evening.lower()
    assert "twilight" not in evening.lower().split(". avoid:", 1)[0]
    assert _macro_scene_cue(morning) != _macro_scene_cue(evening)


def cy_prompt_adjacent_dates_change_macro_viewpoint() -> None:
    scenario = """
    Кипр: прогноз на завтра.
    Лимассол +34°, Ларнака +35°.
    Море спокойное, на побережье солнечно и жарко.
    """
    prompt_a, _ = build_cyprus_scene_prompt("20.06.2026\n" + scenario, post_type="morning")
    prompt_b, _ = build_cyprus_scene_prompt("21.06.2026\n" + scenario, post_type="morning")
    assert _macro_scene_cue(prompt_a) != _macro_scene_cue(prompt_b)
    assert prompt_a != prompt_b


def cy_prompt_controlled_variety_changes_by_date() -> None:
    scenario = """
    Кипр: прогноз на завтра.
    Пафос и Лимассол: дождь, местами гроза, порывы 13 м/с.
    На побережье мокро, море неспокойное.
    """
    prompt_a, _ = build_cyprus_scene_prompt("19.06.2026\n" + scenario, post_type="evening")
    prompt_b, _ = build_cyprus_scene_prompt("20.06.2026\n" + scenario, post_type="evening")
    assert prompt_a != prompt_b
    for prompt in (prompt_a, prompt_b):
        low = prompt.lower()
        assert "rain clouds" in low
        assert "factual rain" in low
        assert "wet coastal surfaces" in low
        assert "baltic" not in low

    morning, _ = build_cyprus_scene_prompt("20.06.2026\n" + scenario, post_type="morning")
    positive, negative = _prompt_sections(morning)
    low = positive.lower()
    for forbidden in ("lunar", "crescent", "night"):
        assert not re.search(rf"\b{forbidden}\b", low)
    assert "sunset" not in positive.lower()
    assert "no sunset" in negative.lower()


def cy_prompt_full_moon_block_does_not_override_tomorrow_daytime() -> None:
    message = """
    27.06.2026
    Кипр завтра.
    Лимассол и Ларнака: тепло, море спокойное.
    🌕 Полнолуние в ♑ — пик эмоций и результатов.
    ✨ 100% освещённости — Луна яркая.
    """
    prompt, style, metadata = build_cyprus_scene_prompt_with_metadata(message, post_type="evening")
    low = prompt.lower()
    positive, negative = _prompt_sections(prompt)
    assert "realistic full moon" not in positive.lower()
    assert "blue-hour" not in positive.lower()
    assert "representative daytime tomorrow" in positive.lower()
    assert "no moon-led scene" in negative.lower()
    assert "no text or logo" in low
    assert "no watermark" in low
    assert "signature" in low
    assert "baltic" not in low
    assert metadata["visibility_forecast_window"] == "none"
    assert style.startswith("cyprus_evening_mediterranean_landscape_")


def cy_prompt_waning_92_does_not_override_tomorrow_daytime() -> None:
    message = """
    27.06.2026
    Кипр завтра.
    Лимассол и Ларнака: тепло, море спокойное.
    🌖 Убывающая Луна в ♐ — мягкий вечерний ритм.
    ✨ 92% освещённости — Луна яркая.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="evening")
    low = prompt.lower()
    positive, negative = _prompt_sections(prompt)
    assert "realistic waning gibbous moon" not in positive.lower()
    assert "blue-hour" not in positive.lower()
    assert "representative daytime tomorrow" in positive.lower()
    assert "no moon-led scene" in negative.lower()


def cy_visual_cache_key_contains_identity_fields() -> None:
    scenario = """
    Кипр: прогноз.
    Лимассол +34°, Ларнака +35°.
    Море спокойно, ветер 6 м/с, порывы до 10 м/с.
    🌖 Убывающая Луна в ♐.
    ✨ 92% освещённости.
    """
    key_a = build_cyprus_visual_cache_key(
        "2026-07-04\n" + scenario,
        post_type="evening",
    )
    key_b = build_cyprus_visual_cache_key(
        "2026-07-05\n" + scenario,
        post_type="evening",
    )
    assert key_a != key_b
    assert "forecast_date=2026-07-04" in key_a
    assert "forecast_date=2026-07-05" in key_b
    assert "post_type=evening" in key_a
    assert "target_date=tomorrow" in key_a
    assert f"prompt_version={CYPRUS_VISUAL_PROMPT_VERSION}" in key_a
    assert "selected_scene=" in key_a
    assert "visual_archetype=" in key_a
    assert "weather_scenario=" in key_a
    assert "wind_gust_category=" in key_a
    assert "cloud_haze_category=" in key_a
    assert "lunar_phase=not_applicable" in key_a
    assert "lunar_illumination=not_applicable" in key_a
    assert "visual_forecast_period=representative_daytime" in key_a


def cy_scene_rotation_week_has_no_obvious_repeats() -> None:
    scenario = """
    Кипр: прогноз.
    Лимассол +34°, Ларнака +35°.
    Море спокойно, на побережье солнечно и жарко.
    """
    families: list[str] = []
    morning_compositions: list[str] = []
    previous_morning = ""
    previous_evening = ""
    for offset in range(7):
        day = (date(2026, 7, 1) + timedelta(days=offset)).isoformat()
        morning_prompt, _ms, morning_meta = build_cyprus_scene_prompt_with_metadata(
            day + "\n" + scenario,
            post_type="morning",
        )
        _ep, _es, evening_meta = build_cyprus_scene_prompt_with_metadata(
            day + "\n" + scenario,
            post_type="evening",
        )
        morning_scene = morning_meta["selected_scene"]
        evening_scene = evening_meta["selected_scene"]
        assert morning_scene != evening_scene
        if previous_morning:
            assert morning_scene != previous_morning
        if previous_evening:
            assert evening_scene != previous_evening
        families.extend([morning_scene, evening_scene])
        morning_compositions.append(str(morning_meta["composition"]).lower())
        previous_morning = morning_scene
        previous_evening = evening_scene
    assert len(set(families)) >= 5
    for index, composition in enumerate(morning_compositions):
        assert composition not in morning_compositions[max(0, index - 5):index]


def cy_scene_retry_rotates_scene_family() -> None:
    scenario = """
    2026-07-05
    Кипр: прогноз.
    Лимассол +34°, Ларнака +35°.
    Море спокойно, на побережье солнечно и жарко.
    """
    _p0, _s0, meta0 = build_cyprus_scene_prompt_with_metadata(
        scenario,
        post_type="evening",
        variation_attempt=0,
    )
    _p1, _s1, meta1 = build_cyprus_scene_prompt_with_metadata(
        scenario,
        post_type="evening",
        variation_attempt=1,
    )
    assert meta0["selected_scene"] != meta1["selected_scene"]
    assert meta0["cache_key"] != meta1["cache_key"]


def cy_prompt_cloudy_uses_cloud_cover_without_blazing_sun() -> None:
    message = """
    27.06.2026
    Кипр сегодня.
    Ларнака: облачно, ветер 4 м/с, море у побережья.
    """
    prompt, _style = build_cyprus_scene_prompt(message, post_type="morning")
    low = prompt.lower()
    assert "layered mediterranean cloud cover" in low
    assert "blazing" not in low
    assert "strong direct sunlight" not in low


def cy_scene_strong_gusts_use_exposed_coast_family() -> None:
    text = """
    Добрый вечер, Кипр. 2026-07-21
    Лимассол: ясно, ветер 7 м/с, порывы до 13 м/с.
    🌊 Море: волна умеренная.
    """
    allowed = {
        "windy_exposed_coast",
        "breakwater_coast",
        "open_sea_cliffs",
        "long_sandy_beach",
        "coastal_promenade",
        "mountain_coast_view",
    }
    for attempt in range(5):
        _prompt, _style, meta = build_cyprus_scene_prompt_with_metadata(
            text,
            post_type="evening",
            variation_attempt=attempt,
        )
        assert meta["selected_scene"] in allowed
        assert meta["selected_scene"] != "quiet_blue_lagoon"


def cy_scene_plain_haze_prefers_visibility_friendly_coast() -> None:
    text = """
    Добрый вечер, Кипр. 2026-07-22
    Ларнака: утром местами дымка/туман, AQI 40, PM₂.₅ 8, PM₁₀ 14.
    🌊 Море: спокойно.
    """
    allowed = {"coastal_promenade", "small_harbour"}
    for attempt in range(4):
        prompt, _style, meta = build_cyprus_scene_prompt_with_metadata(
            text,
            post_type="evening",
            variation_attempt=attempt,
        )
        assert meta["selected_scene"] in allowed
        assert "dust haze with muted beige-gold" not in prompt


def cy_scene_strong_wind_pool_avoids_three_scene_deadlock() -> None:
    text = """
    Добрый вечер, Кипр. 2026-07-23
    Лимассол: ясно, ветер 8 м/с, порывы до 13 м/с.
    🌊 Море: волна умеренная.
    """
    recently_used = {"windy_exposed_coast", "breakwater_coast", "open_sea_cliffs"}
    scenes: list[str] = []
    for attempt in range(6):
        _prompt, _style, meta = build_cyprus_scene_prompt_with_metadata(
            text,
            post_type="evening",
            variation_attempt=attempt,
        )
        scenes.append(meta["selected_scene"])
    assert any(scene not in recently_used for scene in scenes)
    assert "quiet_blue_lagoon" not in scenes


def cy_composition_selection_uses_eligible_before_backend() -> None:
    text = """
    Доброе утро, Кипр. 2026-07-24
    Лимассол: ясно, ветер 4 м/с.
    🌊 Море: волна спокойная.
    """
    first_five = [
        build_cyprus_scene_prompt_with_metadata(text, post_type="morning", variation_attempt=attempt)[2]["composition"]
        for attempt in range(5)
    ]
    _prompt, _style, meta = build_cyprus_scene_prompt_with_metadata(
        text,
        post_type="morning",
        variation_attempt=0,
        blocked_compositions=tuple(first_five),
    )
    assert meta["composition"] not in set(first_five)
    assert meta["composition"] in set(_CY_COASTAL_COMPOSITIONS)


def cy_composition_selection_uses_lru_when_everything_recent() -> None:
    text = """
    Доброе утро, Кипр. 2026-07-25
    Лимассол: ясно, ветер 4 м/с.
    🌊 Море: волна спокойная.
    """
    recent = tuple(_CY_COASTAL_COMPOSITIONS)
    _prompt, _style, meta = build_cyprus_scene_prompt_with_metadata(
        text,
        post_type="morning",
        variation_attempt=0,
        blocked_compositions=recent,
    )
    scene_options = _CY_SCENE_COMPOSITIONS[str(meta["selected_scene"])]
    assert meta["composition"] == scene_options[0]


def cy_disable_bay_visuals_excludes_bays_and_adds_negative_constraints() -> None:
    text = """
    2026-07-15
    Кипр завтра: ясно, у моря ветер 7 м/с, порывы до 12 м/с.
    🌙 Убывающая Луна, 92% освещённости.
    """
    old_value = os.environ.get("CY_DISABLE_BAY_VISUALS")
    os.environ["CY_DISABLE_BAY_VISUALS"] = "1"
    try:
        for attempt in range(32):
            prompt, _style, meta = build_cyprus_scene_prompt_with_metadata(
                text,
                post_type="evening",
                variation_attempt=attempt,
            )
            scene = meta["selected_scene"].lower()
            composition = meta["composition"].lower()
            assert not any(token in scene for token in ("bay", "cove", "lagoon"))
            assert meta["visual_archetype"] not in {"bay_panorama", "elevated_cliff_panorama"}
            assert not any(token in composition for token in ("aerial", "raised", "wide panorama", "beach curve"))
            low = prompt.lower()
            for clause in (
                "no map",
                "satellite imagery",
                "cartographic view",
                "aerial map",
                "screenshot",
                "browser or app interface",
                "ui chrome",
                "screen capture",
                "no scenic curved bay",
                "no natural cove",
                "no enclosed tourist lagoon",
                "no elevated postcard coastline",
                "no mirror-flat water",
                "still vegetation",
            ):
                assert clause in low
            _assert_compact_prompt_contract(prompt, meta)
    finally:
        if old_value is None:
            os.environ.pop("CY_DISABLE_BAY_VISUALS", None)
        else:
            os.environ["CY_DISABLE_BAY_VISUALS"] = old_value


def cy_prompt_compact_contract_covers_weather_and_inland_matrix() -> None:
    cases = (
        ("morning", "2026-07-01\nЛарнака: ясно, УФ-индекс 4. Море спокойное."),
        ("morning", "2026-07-02\nЛимассол: жара 36°, УФ-индекс 9. Море спокойное."),
        ("evening", "2026-07-03\nЛарнака: ясно, ветер 7 м/с, порывы до 13 м/с. Море у побережья."),
        ("morning", "2026-07-04\nПафос: облачно, ветер 4 м/с. Море у побережья."),
        ("evening", "2026-07-05\nЛимассол: местами дождь, ветер 6 м/с. На побережье мокро."),
        ("evening", "2026-07-06\nЛарнака: пылевая дымка, AQI 125. Море у побережья."),
        ("evening", "2026-07-07\nНикосия: жара 39°, сухо, ветер 3 м/с."),
    )
    for post_type, text in cases:
        prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(
            text,
            post_type=post_type,
        )
        _assert_compact_prompt_contract(prompt, metadata)
        assert prompt.count("no text") == 1
        assert prompt.count("logo") == 1
        assert prompt.count("watermark") == 1


def cy_prompt_semantic_dedupe_collapses_equivalent_cues() -> None:
    items = [
        "no text",
        "no visible text",
        "no letters or pseudo-caption",
        "no logo",
        "no brand marks",
        "no watermark",
        "no artist signature",
        "natural moon scale",
        "small-to-medium Moon",
        "no oversized moon",
        "textured water",
        "wind-ruffled sea with uneven water",
        "no perfect tourist calm",
        "no tourist calm",
        "palms distant",
        "no foreground palms",
    ]
    assert len(_dedupe_semantic_items(items)) == 7


def _find_prompt_for_scene(scene_family: str) -> tuple[str, dict[str, object]]:
    for day_offset in range(7):
        forecast_date = (date(2026, 7, 8) + timedelta(days=day_offset)).isoformat()
        text = (
            forecast_date
            + "\nКипр: ясная погода у моря."
            + "\nЛимассол и Ларнака: ветер 4 м/с, море спокойное."
        )
        for attempt in range(32):
            prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(
                text,
                post_type="evening",
                variation_attempt=attempt,
            )
            if metadata["selected_scene"] == scene_family:
                return prompt, metadata
    raise AssertionError(f"scene was not selected: {scene_family}")


def cy_prompt_scene_foundations_are_specific_and_compatible() -> None:
    old_value = os.environ.pop("CY_DISABLE_BAY_VISUALS", None)
    try:
        infrastructure_scenes = (
            "coastal_promenade",
            "marina_walkway",
            "small_harbour",
            "harbour_pier_waterlevel",
            "breakwater_coast",
            "coastal_urban_rooftop",
            "beach_cafe_terrace",
        )
        for scene_family in infrastructure_scenes:
            prompt, metadata = _find_prompt_for_scene(scene_family)
            assert "human-made elements distant and non-focal" not in prompt.lower()
            _assert_compact_prompt_contract(prompt, metadata)

        beach_prompt, _beach_meta = _find_prompt_for_scene("open_beach_horizon")
        beach_positive, _beach_negative = _prompt_sections(beach_prompt)
        for unrelated in ("marina", "harbour", "coastal road"):
            assert unrelated not in beach_positive.lower()

        marina_prompt, _marina_meta = _find_prompt_for_scene("marina_walkway")
        marina_positive, _marina_negative = _prompt_sections(marina_prompt)
        assert "cliff" not in marina_positive.lower()
        assert "coastal road" not in marina_positive.lower()

        harbour_prompt, _harbour_meta = _find_prompt_for_scene("small_harbour")
        assert "linear stone harbour basin and quay" in harbour_prompt.lower()
        assert "no scenic curved tourist bay" in harbour_prompt.lower()
        assert "no enclosed water" not in harbour_prompt.lower()
    finally:
        if old_value is not None:
            os.environ["CY_DISABLE_BAY_VISUALS"] = old_value


def cy_prompt_no_bay_mode_keeps_small_harbour_basin() -> None:
    old_value = os.environ.get("CY_DISABLE_BAY_VISUALS")
    os.environ["CY_DISABLE_BAY_VISUALS"] = "1"
    try:
        prompt, metadata = _find_prompt_for_scene("small_harbour")
        low = prompt.lower()
        assert "harbour basin" in low
        assert "no scenic curved bay" in low
        assert "no enclosed tourist lagoon" in low
        assert "no enclosed water" not in low
        _assert_compact_prompt_contract(prompt, metadata)
    finally:
        if old_value is None:
            os.environ.pop("CY_DISABLE_BAY_VISUALS", None)
        else:
            os.environ["CY_DISABLE_BAY_VISUALS"] = old_value


def cy_prompt_evening_moon_context_is_not_forced_or_duplicated() -> None:
    ordinary = "2026-07-09\nЛимассол: ясно, море спокойно, ветер 3 м/с."
    prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(
        ordinary,
        post_type="evening",
    )
    positive, negative = _prompt_sections(prompt)
    assert "moon" not in positive.lower()
    assert "no moon-led scene" in negative.lower()
    _assert_compact_prompt_contract(prompt, metadata)

    lunar_cases = (
        "2026-07-10\nЛимассол: ясно, море спокойно. 🌕 Полнолуние. ✨ 100% освещённости.",
        "2026-07-11\nЛимассол: ясно, море спокойно. 🌖 Убывающая Луна. ✨ 92% освещённости.",
    )
    for text in lunar_cases:
        lunar_prompt, _style, lunar_meta = build_cyprus_scene_prompt_with_metadata(
            text,
            post_type="evening",
        )
        lunar_positive, lunar_negative = _prompt_sections(lunar_prompt)
        assert "realistic full moon" not in lunar_positive.lower()
        assert "gibbous moon" not in lunar_positive.lower()
        assert "no moon-led scene" in lunar_negative.lower()
        _assert_compact_prompt_contract(lunar_prompt, lunar_meta)


def cy_morning_dense_fog_overrides_hot_clear_visuals() -> None:
    text = """
    <b>🌅 Кипр сегодня (16.07.2026)</b>
    Никосия: 36/25 °C • ясно
    Лимассол: 33/26 °C • ясно • 🌊 Море 28°C
    ☀️ УФ-индекс 10 — очень высокий.
    🌫 Видимость: сильный утренний туман в Лимассоле — местами около 320 м.
    #Кипр #погода
    """
    ctx = parse_visual_context_cy(text, post_type="morning")
    scene = apply_visual_rules_cy(ctx)
    prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(text, post_type="morning")
    low = prompt.lower()
    assert ctx.visibility_condition == "dense_fog"
    assert scene.diagnostics["fog_visual_rule"] is True
    for cue in (
        "dense humid fog",
        "heavily reduced distant visibility",
        "partially obscured horizon",
        "soft diffused",
        "muted contrast",
        "moist atmospheric depth",
        "no crisp distant horizon",
        "no perfectly clear horizon",
        "no sharp postcard visibility",
        "no completely transparent air",
    ):
        assert cue in low
    assert "heat shimmer" not in low
    assert "crisp direct sunlight" not in low
    assert metadata["visibility_condition"] == "dense_fog"
    assert metadata["fog_visual_rule"] == "true"
    _assert_compact_prompt_contract(prompt, metadata)


def cy_morning_mixed_haze_does_not_become_dry_dust_scene() -> None:
    text = """
    <b>🌅 Кипр сегодня (16.07.2026)</b>
    Лимассол: 31/25 °C • облачно • 🌊 Море 27°C
    🏭 Воздух: AQI 130 • PM₁₀ 65
    🌫 Видимость: утром снижена, местами около 600 м; возможна смесь влажной дымки и загрязнения воздуха.
    #Кипр #погода
    """
    ctx = parse_visual_context_cy(text, post_type="morning")
    prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(text, post_type="morning")
    assert ctx.visibility_condition == "mixed_visibility"
    assert ctx.dust_vs_fog_classification == "mixed_visibility"
    assert "muted grey atmospheric haze" in prompt.lower()
    assert "restrained humid softness" in prompt.lower()
    assert "restrained polluted-air haze" in prompt.lower()
    assert "no exaggerated sahara palette" in prompt.lower()
    assert "dense humid coastal fog" not in prompt.lower()
    assert "beige-gold atmospheric dust" not in prompt.lower()
    _assert_compact_prompt_contract(prompt, metadata)


def cy_morning_visibility_states_have_distinct_prompt_cues_and_metadata() -> None:
    text = """
    <b>🌅 Кипр сегодня (16.07.2026)</b>
    Лимассол: 29/24 °C • облачно • 🌊 Море 27°C
    🌫 Видимость: утром местами снижена.
    #Кипр #погода
    """
    cases = {
        "dense_fog": ("dense humid fog", "heavily reduced distant visibility"),
        "fog": ("humid coastal fog", "softened horizon"),
        "mist": ("humid morning mist", "gentle atmospheric depth"),
        "reduced_visibility": ("reduced distant clarity", "restrained contrast"),
        "dust_haze": ("muted beige-grey dry atmospheric haze", "dry suspended particles"),
        "mixed_visibility": ("muted grey atmospheric haze", "restrained polluted-air haze"),
    }
    prompts: dict[str, str] = {}
    for condition, required in cases.items():
        visibility_metadata = {
            "condition": condition,
            "current_visibility_m": 7000,
            "morning_min_visibility_m": 2200,
            "humidity_pct": 91,
            "temperature_c": 24,
            "dew_point_c": 23,
            "dew_point_spread_c": 1,
            "weather_code": 45,
            "weather_code_source": "hourly_morning",
            "evidence_source": "hourly_morning+air_quality",
            "observation_time": "2026-07-16T06:00",
            "confidence": "high",
            "classification_reason": f"offline fixture: {condition}",
            "location_label": "Лимассол",
        }
        prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(
            text,
            post_type="morning",
            visibility_metadata=visibility_metadata,
        )
        positive, negative = _prompt_sections(prompt)
        positive_low = positive.lower()
        for cue in required:
            assert cue in positive_low, (condition, cue, prompt)
        if condition in {"fog", "mist", "reduced_visibility", "mixed_visibility"}:
            assert "dense humid fog" not in positive_low
        if condition == "mist":
            assert "dense" not in positive_low
        if condition == "reduced_visibility":
            assert "humid fog" not in positive_low
            assert "wet atmosphere" not in positive_low
        if condition == "dust_haze":
            assert "no humid fog cues" in positive_low
        if condition == "mixed_visibility":
            assert "exaggerated sahara palette" not in positive_low
            assert "no exaggerated sahara palette" in negative.lower()
        assert metadata["prompt_version"] == CYPRUS_VISUAL_PROMPT_VERSION
        assert metadata["current_visibility_m"] == 7000
        assert metadata["morning_min_visibility_m"] == 2200
        assert metadata["humidity_pct"] == 91
        assert metadata["temperature_c"] == 24
        assert metadata["dew_point_c"] == 23
        assert metadata["dew_point_spread_c"] == 1
        assert metadata["weather_code"] == 45
        assert metadata["observation_time"] == "2026-07-16T06:00"
        assert metadata["confidence"] == "high"
        assert metadata["classification_reason"] == f"offline fixture: {condition}"
        assert metadata["location_label"] == "Лимассол"
        prompts[condition] = prompt

    assert len(set(prompts.values())) == len(cases)
    fallback_context = parse_visual_context_cy(
        text.replace("местами снижена", "влажная дымка, местами около 2200 м"),
        post_type="morning",
    )
    assert fallback_context.visibility_condition == "mist"
    assert fallback_context.current_visibility_m is None
    assert fallback_context.morning_min_visibility_m is None


def _evening_visibility_prompt(visibility_line: str) -> tuple[str, str, dict[str, object]]:
    message = f"""
    <b>🌅 Кипр завтра (17.07.2026)</b>
    Лимассол: 29/23 °C • облачно • 🌊 Море 27°C
    {visibility_line}
    🌕 Полнолуние в ♑ — пик эмоций и результатов.
    ✨ 100% освещённости — Луна яркая.
    #Кипр #погода
    """
    prompt, _style, metadata = build_cyprus_scene_prompt_with_metadata(
        message,
        post_type="evening",
    )
    positive, negative = _prompt_sections(prompt)
    assert metadata["visibility_forecast_window"] == "tomorrow_morning"
    assert "next-day early-morning forecast window only" in positive.lower()
    assert "restrained cyprus late twilight" not in positive.lower()
    assert "blue-hour" not in positive.lower()
    assert "realistic full moon" not in positive.lower()
    assert "no evening twilight or moon-led scene" in negative.lower()
    return positive.lower(), negative.lower(), metadata


def cy_evening_tomorrow_morning_fog_overrides_moon_twilight() -> None:
    positive, negative, metadata = _evening_visibility_prompt(
        "🌫 Видимость: завтра утром туман, местами около 900 м; дальние объекты плохо различимы."
    )
    assert "humid coastal fog" in positive
    for cue in (
        "no crisp distant horizon",
        "no perfectly clear horizon",
        "no sharp postcard visibility",
        "no completely transparent air",
    ):
        assert cue in negative
    assert metadata["visibility_condition"] == "fog"


def cy_evening_tomorrow_morning_mist_is_not_dense_fog() -> None:
    positive, _negative, metadata = _evening_visibility_prompt(
        "🌫 Видимость: завтра утром влажная дымка, местами около 2200 м; у моря видимость снижена."
    )
    assert "humid morning mist" in positive
    assert "dense humid fog" not in positive
    assert metadata["visibility_condition"] == "mist"


def cy_evening_tomorrow_morning_reduced_visibility_has_no_fog_claim() -> None:
    positive, negative, metadata = _evening_visibility_prompt(
        "🌫 Видимость: завтра утром местами снижена, местами около 4000 м; нужна дополнительная дистанция."
    )
    assert "reduced distant clarity" in positive
    assert "humid fog" not in positive
    assert "no invented humid fog or wet atmosphere" in negative
    assert metadata["visibility_condition"] == "reduced_visibility"


def cy_evening_tomorrow_morning_dust_haze_is_dry() -> None:
    positive, negative, metadata = _evening_visibility_prompt(
        "🌫 Видимость: завтра утром возможна сухая пылевая дымка, местами около 4000 м; проверить дальность обзора."
    )
    assert "muted beige-grey dry atmospheric haze" in positive
    assert "humid coastal fog" not in positive
    assert "no humid coastal fog" in negative
    assert metadata["visibility_condition"] == "dust_haze"


def cy_evening_tomorrow_morning_mixed_visibility_stays_mixed() -> None:
    positive, negative, metadata = _evening_visibility_prompt(
        "🌫 Видимость: завтра утром снижена, местами около 600 м; возможна смесь влажной дымки и загрязнения воздуха."
    )
    assert "mixed grey haze" in positive
    assert "dense wall of fog" not in positive
    assert "exaggerated sahara palette" not in positive
    assert "no dense wall of fog" in negative
    assert "no exaggerated sahara palette" in negative
    assert metadata["visibility_condition"] == "mixed_visibility"


CANONICAL_DECISION_SOURCE = """<b>🌅 Кипр: погода на завтра (27.06.2026)</b>
🏖 <b>Морские города</b>
🥵 <b>Ларнака</b>: 34/25 °C • ☀️ ясно • 💨 5.0 м/с (Ю) • 1009 гПа → • 🌊 28
😎 <b>Лимассол</b>: 33/25 °C • ☀️ ясно • 💨 4.0 м/с (Ю) • 1009 гПа → • 🌊 27
🏙 <b>Центр и горы</b>
<b>Никосия</b>: 37/23 °C • ☀️ ясно
🏭 Воздух: AQI 58 (умеренный)
"""


def cy_canonical_decision_reuses_precomputed_context_without_reparse() -> None:
    """A supplied context must be used as-is: the parser must not run again."""
    precomputed = image_prompt_cy_scene.build_visual_context_cy(
        CANONICAL_DECISION_SOURCE,
        post_type="evening",
    )

    def _explode(*_args, **_kwargs):
        raise AssertionError("visual context was parsed a second time")

    original_parse = image_prompt_cy_scene.parse_visual_context_cy
    original_build = image_prompt_cy_scene.build_visual_context_cy
    image_prompt_cy_scene.parse_visual_context_cy = _explode
    image_prompt_cy_scene.build_visual_context_cy = _explode
    try:
        decision = image_prompt_cy_scene.build_cyprus_visual_decision(
            CANONICAL_DECISION_SOURCE,
            post_type="evening",
            visual_context=precomputed,
        )
    finally:
        image_prompt_cy_scene.parse_visual_context_cy = original_parse
        image_prompt_cy_scene.build_visual_context_cy = original_build

    assert decision.context is precomputed


def cy_canonical_decision_matches_legacy_wrapper_output() -> None:
    """The legacy wrapper and the canonical builder must agree byte-for-byte."""
    for mode in ("morning", "evening"):
        for attempt in (0, 1, 3):
            prompt, style, metadata = build_cyprus_scene_prompt_with_metadata(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=attempt,
            )
            decision = image_prompt_cy_scene.build_cyprus_visual_decision(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=attempt,
            )
            assert decision.prompt == prompt
            assert decision.style_name == style
            assert decision.metadata["cache_key"] == metadata["cache_key"]
            # A precomputed context must not shift prompt/style/cache identity either.
            reused = image_prompt_cy_scene.build_cyprus_visual_decision(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=attempt,
                visual_context=image_prompt_cy_scene.build_visual_context_cy(
                    CANONICAL_DECISION_SOURCE,
                    post_type=mode,
                ),
            )
            assert reused.prompt == prompt
            assert reused.style_name == style
            assert reused.metadata["cache_key"] == metadata["cache_key"]


def cy_canonical_decision_exposes_routing_and_cooldown_inputs() -> None:
    blocked_scenes = ("protected_bay", "long_sandy_beach")
    blocked_compositions = ("Low sheltered-water composition led by rocks and shallow water",)
    blocked_archetypes = ("bay_panorama",)
    decision = image_prompt_cy_scene.build_cyprus_visual_decision(
        CANONICAL_DECISION_SOURCE,
        post_type="evening",
        variation_attempt=2,
        blocked_scenes=blocked_scenes,
        blocked_compositions=blocked_compositions,
        blocked_archetypes=blocked_archetypes,
    )

    routing = decision.metadata["routing_inputs"]
    for key in (
        "primary_weather",
        "hazards",
        "scene_focus",
        "visual_forecast_period",
        "visibility_condition",
        "weather_scenario",
        "variation_attempt",
    ):
        assert key in routing, key
        assert routing[key] == decision.metadata[key]

    cooldown = decision.metadata["cooldown_inputs"]
    assert cooldown["blocked_scenes"] == list(blocked_scenes)
    assert cooldown["blocked_compositions"] == list(blocked_compositions)
    assert cooldown["blocked_archetypes"] == list(blocked_archetypes)

    assert decision.decision_id
    identity = decision.identity()
    assert identity["cache_key"] == decision.metadata["cache_key"]
    assert identity["style_name"] == decision.style_name


def cy_canonical_diagnostics_fields_do_not_change_cache_key() -> None:
    """Diagnostics-only fields are appended after identity, so they cannot shift it."""
    for mode in ("morning", "evening"):
        for attempt in (0, 2):
            for blocked in ((), ("protected_bay",)):
                decision = image_prompt_cy_scene.build_cyprus_visual_decision(
                    CANONICAL_DECISION_SOURCE,
                    post_type=mode,
                    variation_attempt=attempt,
                    blocked_scenes=blocked,
                )
                legacy_key = build_cyprus_visual_cache_key(
                    CANONICAL_DECISION_SOURCE,
                    post_type=mode,
                    variation_attempt=attempt,
                    blocked_scenes=blocked,
                )
                assert decision.metadata["cache_key"] == legacy_key

                # The ordered cache key must not mention any diagnostics-only field.
                for diagnostics_field in (
                    "decision_id",
                    "routing_inputs",
                    "cooldown_inputs",
                    "style_name",
                ):
                    assert f"{diagnostics_field}=" not in legacy_key

                # The style digest is derived from cache_key + prompt only.
                expected_style_digest = hashlib.sha256(
                    f"{legacy_key}|{decision.prompt}".encode("utf-8")
                ).hexdigest()[:8]
                assert decision.style_name.endswith(expected_style_digest)


MACRO_SANDY_SCENES = ("long_sandy_beach", "open_beach_horizon")


def cy_macro_taxonomy_covers_every_scene_family() -> None:
    """Every existing Cyprus scene family maps to its expected macro."""
    expected = {
        "rocky_cove_overlook": "rocky_natural_coast",
        "open_sea_cliffs": "rocky_natural_coast",
        "protected_bay": "rocky_natural_coast",
        "windy_exposed_coast": "rocky_natural_coast",
        "quiet_blue_lagoon": "rocky_natural_coast",
        "long_sandy_beach": "open_sandy_coast",
        "open_beach_horizon": "open_sandy_coast",
        "coastal_promenade": "urban_seafront",
        "coastal_urban_rooftop": "urban_seafront",
        "beach_cafe_terrace": "urban_seafront",
        "marina_walkway": "harbour_marina",
        "small_harbour": "harbour_marina",
        "harbour_pier_waterlevel": "harbour_marina",
        "breakwater_coast": "harbour_marina",
        "mountain_coast_view": "mountain_inland",
        "troodos_landscape": "mountain_inland",
        "dry_inland_landscape": "mountain_inland",
        "inland_urban_rooftop": "urban_inland",
        "inland_village": "village_cultural",
        "salt_lake_landscape": "salt_lake_flatland",
    }
    for scene, macro in expected.items():
        assert cyprus_scene_macro_family(scene) == macro, scene

    # No coastal scene family may be left unclassified.
    for scene in _CYPRUS_SCENE_FAMILIES:
        assert scene in expected, scene
        assert cyprus_scene_macro_family(scene) != "unknown", scene


def cy_macro_local_cover_and_unknown_are_deterministic() -> None:
    assert cyprus_scene_macro_family("local_informative_cover") == "local_cover"
    assert cyprus_scene_macro_family("local_cover") == "local_cover"
    assert cyprus_scene_macro_family("") == "unknown"
    assert cyprus_scene_macro_family(None) == "unknown"
    assert cyprus_scene_macro_family("no_such_scene_family") == "unknown"


def cy_empty_macro_policy_keeps_prompt_style_and_cache_identical() -> None:
    """An empty macro policy must not disturb the existing selection at all."""
    for mode in ("morning", "evening"):
        for attempt in (0, 1, 2, 3):
            base_prompt, base_style, base_meta = build_cyprus_scene_prompt_with_metadata(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=attempt,
            )
            macro_prompt, macro_style, macro_meta = build_cyprus_scene_prompt_with_metadata(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=attempt,
                blocked_macro_families=(),
            )
            assert macro_prompt == base_prompt
            assert macro_style == base_style
            assert macro_meta["cache_key"] == base_meta["cache_key"]
            assert macro_meta["selected_scene"] == base_meta["selected_scene"]
            assert macro_meta["composition"] == base_meta["composition"]


def cy_blocked_sandy_macro_excludes_both_sandy_scenes() -> None:
    """Blocking open_sandy_coast must exclude both sandy scenes, not just one."""
    blocked_any = False
    for mode in ("morning", "evening"):
        for attempt in range(8):
            baseline = image_prompt_cy_scene.build_cyprus_visual_decision(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=attempt,
            )
            decision = image_prompt_cy_scene.build_cyprus_visual_decision(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=attempt,
                blocked_macro_families=("open_sandy_coast",),
            )
            assert decision.metadata["selected_scene"] not in MACRO_SANDY_SCENES
            assert decision.metadata["scene_macro_family"] != "open_sandy_coast"
            if baseline.metadata["selected_scene"] in MACRO_SANDY_SCENES:
                blocked_any = True
                # The blocked case must actually have moved to a different scene.
                assert decision.metadata["selected_scene"] != baseline.metadata["selected_scene"]
    assert blocked_any, "fixture never selected a sandy scene, regression is vacuous"


def cy_macro_blocking_preserves_weather_constraints() -> None:
    """Macro blocking must not smuggle in a scene the weather rules exclude."""
    sources = (
        ("evening", DRY_SEVERE_WIND_SOURCE),
        ("evening", WET_SEVERE_WIND_SOURCE),
        ("evening", LOCAL_MOUNTAIN_THUNDER_SOURCE),
    )
    for mode, source in sources:
        final_text = build_evening_format_v2("Кипр", source)
        for attempt in range(4):
            unblocked = image_prompt_cy_scene.build_cyprus_visual_decision(
                final_text, post_type=mode, variation_attempt=attempt
            )
            blocked = image_prompt_cy_scene.build_cyprus_visual_decision(
                final_text,
                post_type=mode,
                variation_attempt=attempt,
                blocked_macro_families=("open_sandy_coast",),
            )
            # Weather-derived routing inputs stay identical; only the scene may move.
            for key in (
                "weather_scenario",
                "primary_weather",
                "hazards",
                "visual_forecast_period",
                "scene_focus",
                "visibility_condition",
                "wind_gust_category",
            ):
                assert blocked.metadata[key] == unblocked.metadata[key], key
            assert blocked.metadata["selected_scene"] in set(_CYPRUS_SCENE_FAMILIES) | {
                "inland_urban_rooftop",
                "troodos_landscape",
                "inland_village",
                "dry_inland_landscape",
            }


def cy_metadata_macro_matches_selected_scene() -> None:
    for mode in ("morning", "evening"):
        for attempt in range(6):
            decision = image_prompt_cy_scene.build_cyprus_visual_decision(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=attempt,
            )
            assert decision.metadata["scene_macro_family"] == cyprus_scene_macro_family(
                decision.metadata["selected_scene"]
            )
            assert decision.metadata["scene_macro_family"] != "unknown"


def cy_cooldown_inputs_include_blocked_macro_families() -> None:
    decision = image_prompt_cy_scene.build_cyprus_visual_decision(
        CANONICAL_DECISION_SOURCE,
        post_type="evening",
        variation_attempt=1,
        blocked_scenes=("protected_bay",),
        blocked_macro_families=("open_sandy_coast", "harbour_marina"),
    )
    cooldown = decision.metadata["cooldown_inputs"]
    assert cooldown["blocked_macro_families"] == ["open_sandy_coast", "harbour_marina"]
    assert cooldown["blocked_scenes"] == ["protected_bay"]


def cy_macro_fields_are_absent_from_the_ordered_cache_key() -> None:
    """Macro identity is diagnostics/history only and must stay out of cache identity."""
    for mode in ("morning", "evening"):
        for blocked in ((), ("open_sandy_coast",)):
            decision = image_prompt_cy_scene.build_cyprus_visual_decision(
                CANONICAL_DECISION_SOURCE,
                post_type=mode,
                variation_attempt=0,
                blocked_macro_families=blocked,
            )
            cache_key = decision.metadata["cache_key"]
            assert "scene_macro_family=" not in cache_key
            assert "blocked_macro_families=" not in cache_key
            assert decision.metadata["scene_macro_family"] not in cache_key.split("|")
            # The style digest is still cache_key + prompt only.
            expected_digest = hashlib.sha256(
                f"{cache_key}|{decision.prompt}".encode("utf-8")
            ).hexdigest()[:8]
            assert decision.style_name.endswith(expected_digest)



# ---------------------------------------------------------------------------
# P1-C R4 structured visual weather context.
# PRODUCTION-DERIVED FIXTURE, not original production evidence:
# - the FORMAT_V2 text is the exact published morning post of 2026-12-08
#   (job 147525316327, run 48080046355; final_text_length=1002);
# - the per-city daily WMO codes are reconstructed from that run's RAW MESSAGE
#   (переменная облачность=2, преимущественно ясно=1); Nicosia/Troodos are not
#   shown in the RAW post, so their records are deliberately unknown/incomplete;
# - visibility metadata mirrors the run's image diagnostics (single hourly code 0);
# - provenance/freshness values are synthetic. The original provider payload
#   was not preserved.
# ---------------------------------------------------------------------------
P1C_R4_FORMAT_V2_0812 = '<b>🌅 Кипр сегодня (08.12.2026)</b>\n🌡 Теплее всего — Лимассол (12°), прохладнее — Тродос (4°) (диапазон 4–12°).\n💨 Ветер: 2.5 м/с (ЗЮЗ) • порывы до 8 м/с • 🔹 1021 гПа ↑\n🌡 Ощущается: тепло в Лимассол; свежее на Тродосе.\n✨ VayboMeter: н/д — официальные предупреждения не проверены.\n💬 По ощущениям дня: погода сегодня предсказуемая — без сюрпризов в обе стороны.\n🏭 Воздух: AQI 35 (низкий) • PM₂.₅ 3 / PM₁₀ 4 • 🌿 пыльца: низкий • 🛰 OM • данные на 16:00\n🏭 Воздух по городам: везде 🟢\n\n🌊 Море: средняя вода 19.5°C.\n\n🌍 Сейсмика 24ч: 3 микрособытия и 3 слабых события; сильнейшее M2.2, 242 км от Никосии.\n🧲 Космопогода: Kp 1.7 • 🌬️\n☀️ <b>Солнце, Луна и ритм дня</b>\n🌇 Закат сегодня: 16:37\n🌑 Новолуние в Стрельце — время намерений и мягкого планирования.\n✨ 1% освещённости — не спеши — сначала настрой и наблюдение.\n➿ Общий фон: нейтрально — ориентируйся на самочувствие.\n💚 В плюсе: ✈️ поездки.\n✅ План: вода и завтрак, 20-мин прогулка до полудня, короткая растяжка вечером.\n#Кипр #погода #здоровье #Никосия #Тродос'
P1C_R4_VISIBILITY_0812 = {
    "condition": "clear", "current_visibility_m": 42540.0, "morning_min_visibility_m": 37760.0,
    "weather_code": 0, "weather_code_source": "hourly_morning",
    "observation_time": "2026-12-08T04:00", "confidence": "high",
    "classification_reason": "visibility 37760 m is above reduced-visibility threshold",
    "location_label": "Лимассол", "evidence_source": "hourly_morning+air_quality",
}
_P1C_R4_COAST_CODES = (("Limassol", 2), ("Pafos", 2), ("Paralimni", 1), ("Larnaca", 2))
_P1C_R4_SEA_LINE = "🌊 Море: средняя вода 19.5°C."


def _r4_city(city, code, date="2026-12-08", **overrides):
    record = {
        "city": city, "date": date, "complete": True, "fresh": True, "time_aligned": True,
        "thunder": False, "wmo_code": code, "weather_source": "live", "weather_age_sec": 0,
    }
    record.update(overrides)
    return record


def _r4_unknown_city(city, date="2026-12-08"):
    return _r4_city(city, None, date, complete=False)


def _r4_structured(post_type="morning", target="2026-12-08", coast=_P1C_R4_COAST_CODES,
                   inland=(("Nicosia", None), ("Troodos", None)), mutate=None):
    from visual_context_cy import build_structured_visual_weather

    def row(city, code):
        return _r4_city(city, code, target) if code is not None else _r4_unknown_city(city, target)

    if post_type == "morning":
        # Same order as build_message: extrema pass (coast + inland), then coastal rows.
        checks = ([row(c, k) for c, k in coast] + [row(c, k) for c, k in inland]
                  + [row(c, k) for c, k in coast])
    else:
        checks = [row(c, k) for c, k in coast] + [row(c, k) for c, k in inland]
    evidence = {"city_checks": checks, "city_expected_checks": len(checks)}
    if mutate:
        mutate(evidence)
    contract = build_structured_visual_weather(evidence, post_type=post_type, target_date=target)
    # The orchestrator's mandatory city set (see _cy_structured_visual_weather). Set on the
    # contract directly so these behavioural tests also run unchanged against older builders.
    contract["expected_city_reads"] = _r4_expected_reads(post_type)
    return contract


def _r4_expected_reads(post_type="morning"):
    # Mirrors safe_test_post._cy_structured_visual_weather (orchestrator city set).
    coastal = 2 if post_type == "morning" else 1
    reads = {city: coastal for city, _code in _P1C_R4_COAST_CODES}
    reads.update({"Nicosia": 1, "Troodos": 1})
    return reads


def _r4_parse(text=None, structured=None, metadata=P1C_R4_VISIBILITY_0812, post_type="morning"):
    return parse_visual_context_cy(
        P1C_R4_FORMAT_V2_0812 if text is None else text,
        post_type=post_type,
        visibility_metadata=metadata,
        structured_weather=structured,
    )


def cy_r4_production_replay_cloudiness_survives_format_v2() -> None:
    from curated_fallback_cy import scenario_for_context

    legacy = parse_visual_context_cy(
        P1C_R4_FORMAT_V2_0812, post_type="morning", visibility_metadata=P1C_R4_VISIBILITY_0812,
    )
    # The published text lost every city sky description; the single hourly code 0
    # is not representative-day evidence and must not turn into a clear day.
    assert legacy.primary_weather == "unknown" and legacy.weather_code == 0
    assert scenario_for_context(legacy) == "unknown"
    ctx = _r4_parse(structured=_r4_structured())
    assert ctx.primary_weather == ctx.weather_main == "mixed", ctx.evidence["structured_weather"]
    assert ctx.sky_source == "structured_daily_forecast"
    assert ctx.structured_weather_status == "valid"
    assert ctx.evidence["structured_weather"]["cities"] == ["larnaca", "limassol", "paphos", "paralimni"]
    assert ctx.scene_focus == "coastal" and ctx.visual_forecast_period == "representative_daytime"
    assert not ctx.actual_precipitation and not ctx.explicit_storm
    assert scenario_for_context(ctx) != "unknown"


def cy_r4_structured_sky_is_independent_of_editorial_text() -> None:
    structured = _r4_structured()
    variants = (
        P1C_R4_FORMAT_V2_0812,
        P1C_R4_FORMAT_V2_0812.replace(
            "💬 По ощущениям дня: погода сегодня предсказуемая — без сюрпризов в обе стороны.\n", ""),
        P1C_R4_FORMAT_V2_0812.replace("✅ План:", "💬 По ощущениям дня: солнечно и ясно.\n✅ План:"),
        P1C_R4_FORMAT_V2_0812.replace("✅ План:", "🧭 Главное сегодня: облачно, но спокойно.\n✅ План:"),
    )
    assert len(set(variants)) == len(variants)
    results = {_r4_parse(text, structured).primary_weather for text in variants}
    assert results == {"mixed"}, results
    # Same texts, different valid forecasts: the forecast decides, not editorial copy.
    clear = _r4_structured(coast=tuple((c, 0) for c, _ in _P1C_R4_COAST_CODES))
    cloudy = _r4_structured(coast=tuple((c, 3) for c, _ in _P1C_R4_COAST_CODES))
    for structured, expected in ((clear, "clear"), (cloudy, "cloudy")):
        for text in variants:
            assert _r4_parse(text, structured).primary_weather == expected, (expected, text[-80:])


def cy_r4_incomplete_contradictory_stale_or_misdated_stays_unknown() -> None:
    def set_city(index, **values):
        return lambda ev: ev["city_checks"][index].update(values)

    def clear_all(ev):
        ev["city_checks"].clear()
        ev["city_expected_checks"] = 0

    cases = {
        "absent": None,
        "invalid_type": ["not", "a", "mapping"],
        "invalid_schema": dict(_r4_structured(), schema="cy_visual_weather_v0"),
        "post_type_mismatch": dict(_r4_structured(), post_type="evening"),
        "target_date_mismatch": _r4_structured(target="2026-12-09"),
        "invalid_target_date": dict(_r4_structured(), target_date="08.12.2026"),
        "invalid_period_or_source": dict(_r4_structured(), period="current"),
        "insufficient_city_count": _r4_structured(mutate=lambda ev: ev["city_checks"].pop()),
        "insufficient_no_cities": _r4_structured(mutate=clear_all),
        "city_date_mismatch": _r4_structured(mutate=set_city(1, date="2026-12-07")),
        "unknown_city": _r4_structured(mutate=set_city(0, city="Atlantis")),
        "invalid_city_record": _r4_structured(mutate=lambda ev: ev["city_checks"].__setitem__(0, "x")),
        "invalid_wmo_code": _r4_structured(mutate=set_city(0, wmo_code=True)),
        "contradictory_city_reads": _r4_structured(mutate=set_city(6, wmo_code=0)),
        "non_sky_condition": _r4_structured(mutate=set_city(4, wmo_code=61)),
        "thunder_or_unknown_thunder": _r4_structured(mutate=set_city(5, thunder=True)),
        "insufficient_incomplete_or_stale": _r4_structured(mutate=set_city(2, fresh=False)),
    }
    stale = {
        "cache_stale": set_city(0, weather_source="cache_stale"),
        "old": set_city(7, weather_age_sec=1801),
        "nan_age": set_city(1, weather_age_sec=float("nan")),
        "bool_age": set_city(1, weather_age_sec=True),
        "not_aligned": set_city(3, time_aligned=False),
        "incomplete_repeat_read": set_city(9, complete=False),
        "missing_thunder_flag": set_city(0, thunder=None),
        "code_float": set_city(0, wmo_code=2.0),
    }
    for name, mutate in stale.items():
        cases["stale:" + name] = _r4_structured(mutate=mutate)
    for name, structured in cases.items():
        ctx = _r4_parse(structured=structured)
        assert ctx.primary_weather == "unknown", (name, ctx.evidence["structured_weather"])
        assert ctx.sky_source == "text", name
        expected = name.split(":", 1)[0]
        if expected == "stale":
            assert ctx.structured_weather_status in {
                "insufficient_incomplete_or_stale", "invalid_wmo_code", "thunder_or_unknown_thunder",
            }, (name, ctx.structured_weather_status)
        else:
            assert ctx.structured_weather_status == expected, (name, ctx.structured_weather_status)
    # A single current/hourly code is never representative-day sky evidence.
    for code, source in ((0, "current"), (1, "hourly_morning"), (3, "forecast")):
        metadata = dict(P1C_R4_VISIBILITY_0812, weather_code=code, weather_code_source=source)
        assert _r4_parse(metadata=metadata).primary_weather == "unknown", (code, source)


def cy_r4_haze_and_reduced_visibility_never_become_false_clear() -> None:
    from visual_context_cy import has_forecast_scene_haze
    from visibility_context import VISIBILITY_CONDITIONS

    clear = _r4_structured(coast=tuple((c, 0) for c, _ in _P1C_R4_COAST_CODES))
    reduced = sorted(VISIBILITY_CONDITIONS - {"clear"})
    assert reduced
    for condition in reduced:
        metadata = dict(P1C_R4_VISIBILITY_0812, condition=condition)
        legacy = _r4_parse(metadata=metadata)
        ctx = _r4_parse(metadata=metadata, structured=clear)
        assert ctx.visibility_condition == condition
        assert ctx.primary_weather == legacy.primary_weather != "clear", (condition, ctx.primary_weather)
        assert ctx.sky_source == "text"
        # Dust/fog visibility already sets a higher-priority weather class.
        assert ctx.structured_weather_status in {
            "not_applied:reduced_visibility", "not_applied:higher_priority_weather",
        }, (condition, ctx.structured_weather_status)
    # A forecast morning haze line keeps the narrow provider-only haze route intact.
    haze_text = P1C_R4_FORMAT_V2_0812.replace(
        _P1C_R4_SEA_LINE, _P1C_R4_SEA_LINE + "\n🌫 Лимассол: утром местами дымка.")
    legacy = _r4_parse(haze_text)
    ctx = _r4_parse(haze_text, clear)
    assert has_forecast_scene_haze(legacy) and has_forecast_scene_haze(ctx)
    assert ctx.primary_weather == "unknown"
    assert ctx.structured_weather_status == "not_applied:non_daytime_period"


def cy_r4_precipitation_thunder_and_heat_keep_priority() -> None:
    clear = _r4_structured(coast=tuple((c, 0) for c, _ in _P1C_R4_COAST_CODES))
    rain = P1C_R4_FORMAT_V2_0812.replace(_P1C_R4_SEA_LINE, _P1C_R4_SEA_LINE + "\nЛимассол: 12/8 °C • 🌧 дождь")
    hot = P1C_R4_FORMAT_V2_0812.replace(_P1C_R4_SEA_LINE, _P1C_R4_SEA_LINE + "\nНикосия: 35/22 °C, жара")
    thunder = P1C_R4_FORMAT_V2_0812.replace(
        _P1C_R4_SEA_LINE, _P1C_R4_SEA_LINE + "\n⚠️ По прогнозу: локальные грозы — Пафос")
    # The Nicosia heat line widens the scene to coast+inland, so every city is required.
    clear_all = _r4_structured(coast=tuple((c, 0) for c, _ in _P1C_R4_COAST_CODES),
                               inland=(("Nicosia", 0), ("Troodos", 0)))
    for text, expected, structured in ((rain, "rain", clear), (hot, "hot", clear_all)):
        ctx = _r4_parse(text, structured)
        assert ctx.primary_weather == expected, (expected, ctx.primary_weather)
        assert ctx.structured_weather_status == "not_applied:higher_priority_weather"
    ctx = _r4_parse(thunder, clear)
    assert ctx.thunderstorm and ctx.explicit_storm and ctx.primary_weather != "clear"
    assert ctx.structured_weather_status == "not_applied:storm_or_precipitation"
    # Structured thunder from the existing visibility metadata also blocks a sky claim.
    ctx = _r4_parse(metadata=dict(P1C_R4_VISIBILITY_0812, weather_code=95), structured=clear)
    assert ctx.thunderstorm and ctx.primary_weather == "unknown"
    # Fog, precipitation and thunder codes in the contract never become a sky class.
    for code in (45, 48, 51, 61, 71, 80, 95, 96, 99):
        structured = _r4_structured(coast=(("Limassol", code),) + _P1C_R4_COAST_CODES[1:])
        ctx = _r4_parse(structured=structured)
        assert ctx.primary_weather == "unknown", code
        assert ctx.structured_weather_status == "non_sky_condition", (code, ctx.structured_weather_status)


def cy_r4_geography_is_scene_consistent() -> None:
    coast_clear = tuple((c, 0) for c, _ in _P1C_R4_COAST_CODES)
    # Coastal scene: inland cloud does not leak into a clear coast.
    ctx = _r4_parse(structured=_r4_structured(coast=coast_clear, inland=(("Nicosia", 3), ("Troodos", 3))))
    assert ctx.scene_focus == "coastal" and ctx.primary_weather == "clear"
    # A missing coastal city cannot be replaced by complete inland data.
    structured = _r4_structured(coast=(("Limassol", None),) + coast_clear[1:],
                                inland=(("Nicosia", 0), ("Troodos", 0)))
    ctx = _r4_parse(structured=structured)
    assert ctx.primary_weather == "unknown"
    assert ctx.structured_weather_status == "insufficient_incomplete_or_stale"
    # Island-wide scene needs every city; the production fixture has unknown inland rows.
    island = "<b>🌅 Кипр сегодня (08.12.2026)</b>\nЭнергия дня ровная."
    ctx = _r4_parse(island, _r4_structured(), metadata=None)
    assert ctx.scene_focus == "island_wide" and ctx.primary_weather == "unknown"
    ctx = _r4_parse(island, _r4_structured(inland=(("Nicosia", 3), ("Troodos", 3))), metadata=None)
    assert ctx.primary_weather == "mixed"
    assert ctx.evidence["structured_weather"]["cities"] == [
        "larnaca", "limassol", "nicosia", "paphos", "paralimni", "troodos"]


def cy_r4_morning_evening_and_recovery_temporal_integrity() -> None:
    evening_text = (
        "<b>🌅 Кипр завтра (09.12.2026)</b>\n"
        "🌡 Теплее всего — Лимассол (13°).\n"
        + _P1C_R4_SEA_LINE + "\n"
        "#Кипр #погода"
    )
    evening = _r4_structured(post_type="evening", target="2026-12-09")
    ctx = _r4_parse(evening_text, evening, metadata=None, post_type="evening")
    assert ctx.primary_weather == "mixed" and ctx.visual_forecast_period == "representative_daytime"
    # Today's forecast never illustrates tomorrow's evening post, and vice versa.
    assert _r4_parse(evening_text, _r4_structured(), metadata=None, post_type="evening"
                     ).structured_weather_status == "post_type_mismatch"
    assert _r4_parse(structured=evening).structured_weather_status == "post_type_mismatch"
    assert _r4_parse(evening_text, dict(evening, target_date="2026-12-08"), metadata=None,
                     post_type="evening").structured_weather_status == "target_date_mismatch"
    assert _r4_parse(evening_text, _r4_structured(post_type="evening", target="2026-12-08"),
                     metadata=None, post_type="evening").primary_weather == "unknown"
    # An evening tomorrow-morning event keeps its timed period; no daytime sky override.
    timed = evening_text.replace("#Кипр", "Лимассол: завтра утром туман.\n#Кипр")
    ctx = _r4_parse(timed, evening, metadata=None, post_type="evening")
    assert ctx.visual_forecast_period == "tomorrow_morning"
    assert ctx.primary_weather != "clear" and ctx.sky_source == "text"
    # Recovery rebuild for the same target date: fresh cache is valid, stale is not.
    def fresh_cache(ev):
        for check in ev["city_checks"]:
            if check["wmo_code"] is not None:
                check.update(weather_source="cache_fresh", weather_age_sec=1200)

    def stale_cache(ev):
        for check in ev["city_checks"]:
            check.update(weather_source="cache_stale", weather_age_sec=27000, fresh=False)

    assert _r4_parse(structured=_r4_structured(mutate=fresh_cache)).primary_weather == "mixed"
    assert _r4_parse(structured=_r4_structured(mutate=stale_cache)).primary_weather == "unknown"


def cy_r4_contract_is_minimal_and_diagnostics_stay_out_of_cache_key() -> None:
    from visual_context_cy import build_structured_visual_weather

    evidence = {"city_checks": [dict(_r4_city("Limassol", 2), raw_line="RAW SENTINEL", tmax=12.0)],
                "city_expected_checks": 1, "raw_message": "RAW SENTINEL"}
    contract = build_structured_visual_weather(evidence, post_type="morning", target_date="2026-12-08")
    assert "RAW SENTINEL" not in repr(contract)
    assert set(contract["cities"][0]) == {"city", "date", "wmo_code", "complete", "fresh", "time_aligned",
                                          "thunder", "weather_source", "weather_age_sec"}
    assert build_structured_visual_weather(None, post_type="morning", target_date="2026-12-08") is None
    assert build_structured_visual_weather({"city_checks": "x"}, post_type="morning",
                                           target_date="2026-12-08") is None
    ctx = _r4_parse(structured=_r4_structured())
    decision = image_prompt_cy_scene.build_cyprus_visual_decision(
        P1C_R4_FORMAT_V2_0812, post_type="morning", visual_context=ctx)
    assert decision.metadata["sky_source"] == "structured_daily_forecast"
    assert decision.metadata["structured_weather_status"] == "valid"
    assert "sky_source" not in decision.metadata["cache_key"]
    assert "structured_weather_status" not in decision.metadata["cache_key"]
    assert "primary_weather=mixed" in decision.metadata["cache_key"]
    legacy = image_prompt_cy_scene.build_cyprus_visual_decision(
        P1C_R4_FORMAT_V2_0812, post_type="morning", visibility_metadata=P1C_R4_VISIBILITY_0812)
    assert legacy.metadata["sky_source"] == "text"
    assert legacy.metadata["structured_weather_status"] == "absent"
    assert "primary_weather=unknown" in legacy.metadata["cache_key"]


def cy_r4_production_derived_chain_from_city_evidence() -> None:
    """Real post_common city evidence -> contract -> context (production-derived payloads).

    The per-city payloads are synthetic Open-Meteo-shaped fixtures whose daily codes are
    reconstructed from the 2026-12-08 RAW MESSAGE; Nicosia/Troodos codes are unknown.
    """
    import pendulum
    import post_common
    from visual_context_cy import build_structured_visual_weather

    tz = pendulum.timezone("Asia/Nicosia")
    target = pendulum.date(2026, 12, 8)

    def payload(code):
        hours = [f"2026-12-08T{hour:02d}:00" for hour in range(24)]
        return {
            "daily": {"time": ["2026-12-08"], "temperature_2m_max": [12], "temperature_2m_min": [5],
                      "weathercode": [code], "precipitation_sum": [0.0],
                      "precipitation_probability_max": [5]},
            "hourly": {"time": hours, "windspeed_10m": [9.0] * 24, "windgusts_10m": [20.0] * 24,
                       "winddirection_10m": [250] * 24, "precipitation_probability": [5] * 24,
                       "weathercode": [0] * 24},
            "timezone": "Asia/Nicosia",
            "_vaybometer_weather_meta": {"source": "live", "age_sec": 0},
        }

    coast = [(city, payload(code)) for city, code in _P1C_R4_COAST_CODES]
    inland = [("Nicosia", payload(None)), ("Troodos", payload(None))]
    evidence = {"city_checks": [], "city_expected_checks": len(coast) * 2 + len(inland)}
    for city, wm in coast + inland + coast:  # build_message morning order
        evidence["city_checks"].append(post_common._cyprus_city_forecast_evidence(city, wm, tz, target))
    assert [c["wmo_code"] for c in evidence["city_checks"][:6]] == [2, 2, 1, 2, None, None]
    contract = build_structured_visual_weather(evidence, post_type="morning", target_date="2026-12-08")
    contract["expected_city_reads"] = _r4_expected_reads()
    ctx = _r4_parse(structured=contract)
    assert ctx.primary_weather == "mixed" and ctx.structured_weather_status == "valid", (
        ctx.evidence["structured_weather"])
    # Hourly code 0 everywhere is ignored: the daily target-day codes decide.
    assert all(c["thunder"] is False for c in evidence["city_checks"])
    # A stale provider cache makes the same chain fail closed.
    for city, wm in coast:
        wm["_vaybometer_weather_meta"] = {"source": "cache_stale", "age_sec": 9000}
    stale = {"city_checks": [post_common._cyprus_city_forecast_evidence(city, wm, tz, target)
                             for city, wm in coast + inland + coast],
             "city_expected_checks": evidence["city_expected_checks"]}
    stale_contract = build_structured_visual_weather(stale, post_type="morning", target_date="2026-12-08")
    stale_contract["expected_city_reads"] = _r4_expected_reads()
    ctx = _r4_parse(structured=stale_contract)
    assert ctx.primary_weather == "unknown"
    assert ctx.structured_weather_status == "insufficient_incomplete_or_stale"


# ---------------------------------------------------------------------------
# P1-C R4.1 targeted repair: WMO sky semantics, mandatory city set and read
# multiplicity, fail-closed conflicts. Each test exercises behaviour that the
# R4 candidate got wrong (not only an import/API difference).
# ---------------------------------------------------------------------------
def _r41_coast(code_by_city):
    return tuple((city, code_by_city.get(city, code)) for city, code in _P1C_R4_COAST_CODES)


def cy_r41_wmo2_on_every_coastal_city_is_partly_cloudy_not_overcast() -> None:
    from curated_fallback_cy import scenario_for_context

    structured = _r4_structured(coast=tuple((city, 2) for city, _ in _P1C_R4_COAST_CODES))
    ctx = _r4_parse(structured=structured)
    assert ctx.structured_weather_status == "valid"
    assert ctx.primary_weather == "mixed", ctx.primary_weather  # R4: "cloudy" (overcast)
    assert ctx.evidence["structured_weather"]["classes"] == ["partly_cloudy"]
    assert scenario_for_context(ctx) == "partly_cloudy"
    decision = image_prompt_cy_scene.build_cyprus_visual_decision(
        P1C_R4_FORMAT_V2_0812, post_type="morning", visual_context=ctx)
    assert decision.metadata["cloud_haze_category"] != "cloudy"
    assert "overcast" not in decision.prompt.lower()


def cy_r41_wmo_sky_classes_and_combinations_follow_visual_taxonomy() -> None:
    from curated_fallback_cy import scenario_for_context

    expected_scenario = {"clear": "clear", "mixed": "partly_cloudy", "cloudy": "overcast"}
    cases = (
        ((0, 0, 0, 0), "clear"), ((1, 1, 1, 1), "clear"), ((0, 1, 0, 1), "clear"),
        ((2, 2, 2, 2), "mixed"), ((3, 3, 3, 3), "cloudy"),
        ((2, 3, 2, 3), "mixed"), ((3, 3, 3, 2), "mixed"), ((2, 2, 2, 3), "mixed"),
        ((1, 2, 1, 2), "mixed"), ((0, 3, 0, 3), "mixed"), ((1, 3, 3, 3), "mixed"),
        ((0, 1, 2, 3), "mixed"), ((2, 2, 1, 2), "mixed"),  # production-derived replay codes
    )
    for codes, expected in cases:
        coast = tuple((city, code) for (city, _), code in zip(_P1C_R4_COAST_CODES, codes))
        ctx = _r4_parse(structured=_r4_structured(coast=coast))
        assert ctx.structured_weather_status == "valid", (codes, ctx.structured_weather_status)
        assert ctx.primary_weather == expected, (codes, ctx.primary_weather)
        assert scenario_for_context(ctx) == expected_scenario[expected], codes


def cy_r41_missing_mandatory_city_is_not_compensated_by_a_duplicate() -> None:
    # Morning: Larnaca's coastal-row read replaced by a third Limassol read; total count kept.
    def drop_larnaca(ev):
        index = max(i for i, check in enumerate(ev["city_checks"]) if check["city"] == "Larnaca")
        ev["city_checks"][index] = _r4_city("Limassol", 2)

    structured = _r4_structured(mutate=drop_larnaca)
    assert len(structured["cities"]) == structured["expected_city_checks"] == 10
    ctx = _r4_parse(structured=structured)
    assert ctx.primary_weather == "unknown", ctx.primary_weather  # R4: "mixed"
    assert ctx.structured_weather_status == "city_read_multiplicity_mismatch"

    # Evening: Paralimni missing entirely, Pafos read twice; total count kept.
    def drop_paralimni(ev):
        index = next(i for i, check in enumerate(ev["city_checks"]) if check["city"] == "Paralimni")
        ev["city_checks"][index] = _r4_city("Pafos", 2, "2026-12-09")

    evening_text = "<b>🌅 Кипр завтра (09.12.2026)</b>\n" + _P1C_R4_SEA_LINE + "\n#Кипр #погода"
    structured = _r4_structured(post_type="evening", target="2026-12-09", mutate=drop_paralimni)
    ctx = _r4_parse(evening_text, structured, metadata=None, post_type="evening")
    assert ctx.primary_weather == "unknown" and ctx.structured_weather_status == "city_read_multiplicity_mismatch"
    # The contract must carry the orchestrator's mandatory set.
    for reads, status in ((None, "missing_expected_city_reads"), ({}, "missing_expected_city_reads"),
                          (dict(_r4_expected_reads(), Atlantis=1), "invalid_expected_city_reads"),
                          (dict(_r4_expected_reads(), Limassol=0), "invalid_expected_city_reads")):
        ctx = _r4_parse(structured=dict(_r4_structured(), expected_city_reads=reads))
        assert ctx.primary_weather == "unknown" and ctx.structured_weather_status == status, (reads, status)


def cy_r41_wrong_read_multiplicity_fails_closed() -> None:
    # Ten records as expected, but Larnaca read once and Nicosia read twice.
    def shift_reads(ev):
        index = max(i for i, check in enumerate(ev["city_checks"]) if check["city"] == "Larnaca")
        ev["city_checks"][index] = _r4_unknown_city("Nicosia")

    structured = _r4_structured(mutate=shift_reads)
    assert len(structured["cities"]) == 10
    ctx = _r4_parse(structured=structured)
    assert ctx.primary_weather == "unknown", ctx.primary_weather  # R4: "mixed"
    assert ctx.structured_weather_status == "city_read_multiplicity_mismatch"
    # The evening contract read twice per coastal city is equally wrong.
    evening_text = "<b>🌅 Кипр завтра (09.12.2026)</b>\n" + _P1C_R4_SEA_LINE + "\n#Кипр #погода"
    doubled = _r4_structured(post_type="morning", target="2026-12-09")
    doubled = dict(doubled, post_type="evening", expected_city_reads=_r4_expected_reads("evening"),
                   expected_city_checks=len(doubled["cities"]))
    ctx = _r4_parse(evening_text, doubled, metadata=None, post_type="evening")
    assert ctx.primary_weather == "unknown" and ctx.structured_weather_status in {
        "invalid_expected_city_reads", "city_read_multiplicity_mismatch"}


def cy_r41_structured_text_contradiction_fails_closed() -> None:
    clear = _r4_structured(coast=tuple((city, 0) for city, _ in _P1C_R4_COAST_CODES))
    overcast = _r4_structured(coast=tuple((city, 3) for city, _ in _P1C_R4_COAST_CODES))
    rows = {
        "overcast": "Лимассол: 12/8 °C • ☁️ пасмурно • 💨 2.5 м/с",
        "clear": "Пафос: 12/8 °C • ☀️ ясно • 💨 2.3 м/с",
        "partly": "Ларнака: 11/4 °C • ⛅ переменная облачность • 💨 6.5 м/с",
    }

    def text_with(row):
        return P1C_R4_FORMAT_V2_0812.replace(_P1C_R4_SEA_LINE, _P1C_R4_SEA_LINE + "\n" + row)

    for structured, row, r4_wrong in ((clear, rows["overcast"], "clear"), (overcast, rows["clear"], "cloudy"),
                                      (clear, rows["partly"], "clear")):
        ctx = _r4_parse(text_with(row), structured)
        assert ctx.primary_weather == "unknown", (row, ctx.primary_weather, r4_wrong)
        assert ctx.structured_weather_status == "conflict_with_text", ctx.structured_weather_status
        assert ctx.sky_source == "none"
    # Consistent factual rows (the city rows are rendered from the same WMO codes) stay valid.
    ctx = _r4_parse(text_with(rows["partly"]), _r4_structured())
    assert ctx.structured_weather_status == "valid" and ctx.primary_weather == "mixed"
    ctx = _r4_parse(text_with("Лимассол: 12/3 °C • облачно • 💨 2.5 м/с"), _r4_structured())
    assert ctx.structured_weather_status == "valid"  # unspecified cloud fits WMO 2
    # Two contradictory rows for the same city are ambiguous: fail closed.
    both = text_with(rows["overcast"] + "\nЛимассол: 12/8 °C • ☀️ ясно")
    assert _r4_parse(both, clear).structured_weather_status == "conflict_with_text"
    # Editorial lines without a city never create a conflict.
    editorial = P1C_R4_FORMAT_V2_0812.replace("✅ План:", "💬 По ощущениям дня: пасмурно и солнечно.\n✅ План:")
    assert _r4_parse(editorial, clear).primary_weather == "clear"


def cy_r41_rejected_contract_never_keeps_a_positive_editorial_sky() -> None:
    sunny = P1C_R4_FORMAT_V2_0812.replace("✅ План:", "💬 По ощущениям дня: солнечно и ясно.\n✅ План:")
    legacy = _r4_parse(sunny)
    assert legacy.primary_weather == "clear"  # legacy text-only behaviour (no contract) is unchanged

    def first(**values):
        return lambda ev: ev["city_checks"][0].update(values)

    clear = _r4_structured(coast=tuple((city, 0) for city, _ in _P1C_R4_COAST_CODES))
    rejected = {
        "insufficient_incomplete_or_stale": _r4_structured(mutate=first(fresh=False)),
        "stale_cache": _r4_structured(mutate=first(weather_source="cache_stale")),
        "thunder_or_unknown_thunder": _r4_structured(mutate=first(thunder=True)),
        "non_sky_condition": _r4_structured(mutate=first(wmo_code=61)),
        "target_date_mismatch": _r4_structured(target="2026-12-09"),
        "contradictory_city_reads": _r4_structured(mutate=lambda ev: ev["city_checks"][6].update(wmo_code=0)),
    }
    for name, structured in rejected.items():
        ctx = _r4_parse(sunny, structured)
        assert ctx.primary_weather == "unknown", (name, ctx.primary_weather)  # R4: "clear"
        assert ctx.sky_source == "none" and ctx.evidence["structured_weather"]["text_sky_suppressed"] == "clear"
    # Unapplied (reduced visibility / timed haze) contracts do not leave editorial clarity either.
    hazy = dict(P1C_R4_VISIBILITY_0812, condition="reduced_visibility")
    ctx = _r4_parse(sunny, clear, metadata=hazy)
    assert ctx.primary_weather == "unknown" and ctx.structured_weather_status == "not_applied:reduced_visibility"
    timed = sunny.replace(_P1C_R4_SEA_LINE, _P1C_R4_SEA_LINE + "\n🌫 Лимассол: утром местами дымка.")
    ctx = _r4_parse(timed, clear)
    assert ctx.primary_weather == "unknown"
    # Higher-priority weather from the text is never suppressed.
    rain = sunny.replace(_P1C_R4_SEA_LINE, _P1C_R4_SEA_LINE + "\nЛимассол: 12/8 °C • 🌧 дождь")
    ctx = _r4_parse(rain, rejected["insufficient_incomplete_or_stale"])
    assert ctx.primary_weather == "rain" and ctx.actual_precipitation


def cy_temperature_production_0712_air_water_and_geography() -> None:
    # Exact temperature/wind/rain lines from FORMAT_V2 MESSAGE in run 47828393851.
    # image_result.json recorded primary_fact «ДО 20.2° НА КИПРЕ» for message 2150.
    text = """<b>🌅 Кипр сегодня (07.12.2026)</b>
🌡 Теплее всего — Лимассол (15°), прохладнее — Тродос (5°) (диапазон 5–15°).
💨 Ветер: 1.3 м/с (ЮЮЗ) • порывы до 8 м/с • 🔹 1014 гПа ↑
🌡 Ощущается: тепло в Лимассол; свежее на Тродосе.
🌦 Локально: Пафос — дождь
🌊 Море: средняя вода 20.2°C.
"""
    ctx = parse_visual_context_cy(text, post_type="morning")
    assert (ctx.temp_min, ctx.temp_max, ctx.sea_temp) == (5, 15, 20.2)
    assert ctx.hottest_city == "Лимассол"
    assert ctx.coastal_temp_min is None and ctx.coastal_temp_max is None
    assert ctx.actual_precipitation and ctx.primary_weather == "rain"
    prompt, _, _ = build_cyprus_scene_prompt_with_metadata(text, post_type="morning")
    assert "island maximum: 15 C" in prompt and "island maximum: 20.2 C" not in prompt
    from cyprus_image_recovery import _informative_cover_facts
    _, cover = _informative_cover_facts(text, post_type="morning", visual_context=ctx)
    assert cover["primary_fact"] == "🔥 ДО 15° · ЛИМАССОЛ"


def cy_temperature_sst_never_becomes_air_or_heat() -> None:
    for sea in ("🌊 Море: средняя вода 20.2°C.", "🌊 Море: вода 33–34°C.", "🌊 34°C"):
        ctx = parse_visual_context_cy("Кипр завтра (08.12.2026)\n" + sea, post_type="evening")
        assert ctx.temp_max is None and ctx.temp_min is None
        assert ctx.coastal_temp_min is None and ctx.coastal_temp_max is None
        assert ctx.sea_temp is not None and "heat" not in ctx.hazards
    mixed = "Кипр завтра (08.12.2026)\nЛимассол: 15/5 °C • облачно • 🌊 20.2°C"
    ctx = parse_visual_context_cy(mixed, post_type="evening")
    assert (ctx.temp_max, ctx.temp_min, ctx.sea_temp) == (15, 5, 20.2)
    assert ctx.coastal_temp_min == ctx.coastal_temp_max == 15
    unrelated = parse_visual_context_cy("Лимассол: море спокойное • воздух 15°C", post_type="morning")
    assert unrelated.temp_max == 15 and unrelated.sea_temp is None
    from cyprus_image_recovery import _informative_cover_facts
    _, cover = _informative_cover_facts("🌊 Море: средняя вода 20.2°C.", post_type="morning")
    assert cover["primary_fact"] == "🌊 МОРЕ 20.2°"


def cy_temperature_point_time_is_not_daily_max() -> None:
    text = """Кипр завтра (08.12.2026)
Лимассол: 15/5 °C • переменная облачность
Никосия: сейчас 30°C
🌡 Ощущается: 35°C
🌫 Видимость: температура 31°C, точка росы 28°C
Пафос: ночью 25°C
"""
    ctx = parse_visual_context_cy(text, post_type="evening")
    assert ctx.temp_max == 15 and ctx.temp_min == 5
    assert ctx.hottest_city == "Лимассол" and ctx.inland_max_temp is None
    assert "heat" not in ctx.hazards
    invalid = parse_visual_context_cy("Лимассол: 5/15 °C", post_type="evening")
    assert invalid.temp_max is None


def cy_temperature_r41_structured_sky_does_not_promote_water() -> None:
    ctx = _r4_parse(P1C_R4_FORMAT_V2_0812, _r4_structured())
    assert ctx.primary_weather == "mixed"
    assert ctx.temp_max == 12 and ctx.sea_temp == 19.5
    assert ctx.hottest_city == "Лимассол"



def cy_temperature_summary_troodos_spellings_and_strict_cities() -> None:
    import visual_context_cy

    def summary(warm, cool, low=None, high=None):
        line = f"🌡 Теплее всего — {warm}, прохладнее — {cool}"
        if low is not None:
            line += f" (диапазон {low}–{high}°)"
        return "<b>🌅 Кипр сегодня (07.12.2026)</b>\n" + line + ".\n🌊 Море: средняя вода 20.2°C."

    # Production spelling «Тродос» and the shared-table spellings are all accepted.
    for name in ("Тродос", "Троодос", "Troodos", "тродос"):
        ctx = parse_visual_context_cy(summary("Лимассол (15°)", f"{name} (5°)", 5, 15), post_type="morning")
        assert (ctx.temp_min, ctx.temp_max, ctx.sea_temp) == (5, 15, 20.2), (name, ctx.temp_min, ctx.temp_max)
        assert ctx.hottest_city == "Лимассол" and ctx.coastal_temp_max is None, name
    # Negative values keep the real day extrema.
    ctx = parse_visual_context_cy(summary("Лимассол (2°)", "Тродос (-5°)", -5, 2), post_type="morning")
    assert (ctx.temp_min, ctx.temp_max, ctx.hottest_city) == (-5, 2, "Лимассол")
    # Unknown cities, swapped extrema and an inconsistent range stay fail-closed.
    for bad in (
        summary("Лимассол (15°)", "Тродосс (5°)", 5, 15),
        summary("Атлантида (15°)", "Тродос (5°)", 5, 15),
        summary("Лимассол (5°)", "Тродос (15°)", 15, 5),
        summary("Лимассол (15°)", "Тродос (5°)", 4, 15),
        summary("Лимассол (15°)", "Тродос (5°)", 5, 16),
        summary("Тродос (15°)", "Тродос (5°)", 5, 15),
    ):
        ctx = parse_visual_context_cy(bad, post_type="morning")
        assert ctx.temp_max is None and ctx.temp_min is None and ctx.hottest_city is None, bad
        assert ctx.sea_temp == 20.2
    # The repair is local: shared aliases and geography are unchanged.
    assert visual_context_cy._CITY_ALIASES["troodos"] == ("troodos", "троодос")
    assert visual_context_cy._structured_city_key("Тродос") is None
    assert visual_context_cy._cities_in_line("тродос: 5/0 °c") == []
    # Current/night observations next to the summary never replace the day maximum.
    text = summary("Лимассол (15°)", "Тродос (5°)", 5, 15) + "\nНикосия: сейчас 30°C\nПафос: ночью 25°C"
    ctx = parse_visual_context_cy(text, post_type="morning")
    assert (ctx.temp_min, ctx.temp_max) == (5, 15) and "heat" not in ctx.hazards

TESTS = [
    cy_morning_clear_high_uv,
    cy_morning_dust_haze,
    cy_evening_hot_coast,
    cy_evening_rain,
    cy_inland_heat_nicosia,
    cy_coastal_wind,
    cy_visual_negated_storm_phrase_is_not_storm,
    cy_visual_gust_17_without_storm_word_is_severe_wind_only,
    cy_visual_gust_17_with_rain_is_wet_and_severe,
    cy_visual_problem_scenario_keeps_heat_wind_and_coast_inland_truth,
    cy_visual_explicit_dry_storm_keeps_rain_false,
    cy_visual_precipitation_uncertainty_is_not_rain,
    cy_visual_drizzle_is_wet_but_not_rain,
    cy_visual_thunderstorm_is_independent_from_storm_wind,
    cy_visual_ordinary_haze_is_not_dust,
    cy_inland_only_haze_does_not_bleed_into_clear_coastal_scene,
    cy_coastal_haze_remains_scene_relevant_when_structured_visibility_is_clear,
    cy_visual_dust_haze_is_dust,
    cy_no_baltic_leak,
    cy_prompt_morning_sanitized,
    cy_prompt_evening_dust_heat,
    cy_prompt_rain_not_leisure,
    cy_prompt_generic_warning_gust_10_is_windy_not_storm,
    cy_prompt_gust_13_has_whitecaps_without_flat_water,
    cy_prompt_dry_gust_17_does_not_create_rain,
    cy_prompt_evening_high_uv_has_no_direct_sun_cue,
    cy_prompt_morning_high_uv_keeps_direct_sun_cue,
    cy_prompt_real_evening_wind_moon_haze_has_no_rain_or_dust_contradictions,
    cy_prompt_format_v2_dry_severe_wind_advice_does_not_create_rain,
    cy_prompt_local_mountain_thunder_keeps_coast_dry_and_windy,
    cy_prompt_small_harbour_scene_has_harbour_logic,
    cy_prompt_format_v2_wet_severe_wind_keeps_rain_visual,
    cy_prompt_no_raw_source_hints,
    cy_prompt_coastal_priority_over_nicosia,
    cy_prompt_inland_only_when_no_coast,
    cy_prompt_controlled_variety_is_stable,
    cy_prompt_morning_evening_same_date_differ,
    cy_prompt_adjacent_dates_change_macro_viewpoint,
    cy_prompt_controlled_variety_changes_by_date,
    cy_prompt_full_moon_block_does_not_override_tomorrow_daytime,
    cy_prompt_waning_92_does_not_override_tomorrow_daytime,
    cy_visual_cache_key_contains_identity_fields,
    cy_scene_rotation_week_has_no_obvious_repeats,
    cy_scene_retry_rotates_scene_family,
    cy_prompt_cloudy_uses_cloud_cover_without_blazing_sun,
    cy_scene_strong_gusts_use_exposed_coast_family,
    cy_scene_plain_haze_prefers_visibility_friendly_coast,
    cy_scene_strong_wind_pool_avoids_three_scene_deadlock,
    cy_composition_selection_uses_eligible_before_backend,
    cy_composition_selection_uses_lru_when_everything_recent,
    cy_disable_bay_visuals_excludes_bays_and_adds_negative_constraints,
    cy_prompt_compact_contract_covers_weather_and_inland_matrix,
    cy_prompt_semantic_dedupe_collapses_equivalent_cues,
    cy_prompt_scene_foundations_are_specific_and_compatible,
    cy_prompt_no_bay_mode_keeps_small_harbour_basin,
    cy_prompt_evening_moon_context_is_not_forced_or_duplicated,
    cy_morning_dense_fog_overrides_hot_clear_visuals,
    cy_morning_mixed_haze_does_not_become_dry_dust_scene,
    cy_morning_visibility_states_have_distinct_prompt_cues_and_metadata,
    cy_evening_tomorrow_morning_fog_overrides_moon_twilight,
    cy_evening_tomorrow_morning_mist_is_not_dense_fog,
    cy_evening_tomorrow_morning_reduced_visibility_has_no_fog_claim,
    cy_evening_tomorrow_morning_dust_haze_is_dry,
    cy_evening_tomorrow_morning_mixed_visibility_stays_mixed,
    cy_canonical_decision_reuses_precomputed_context_without_reparse,
    cy_canonical_decision_matches_legacy_wrapper_output,
    cy_canonical_decision_exposes_routing_and_cooldown_inputs,
    cy_canonical_diagnostics_fields_do_not_change_cache_key,
    cy_macro_taxonomy_covers_every_scene_family,
    cy_macro_local_cover_and_unknown_are_deterministic,
    cy_empty_macro_policy_keeps_prompt_style_and_cache_identical,
    cy_blocked_sandy_macro_excludes_both_sandy_scenes,
    cy_macro_blocking_preserves_weather_constraints,
    cy_metadata_macro_matches_selected_scene,
    cy_cooldown_inputs_include_blocked_macro_families,
    cy_macro_fields_are_absent_from_the_ordered_cache_key,
    cy_r4_production_replay_cloudiness_survives_format_v2,
    cy_r4_structured_sky_is_independent_of_editorial_text,
    cy_r4_incomplete_contradictory_stale_or_misdated_stays_unknown,
    cy_r4_haze_and_reduced_visibility_never_become_false_clear,
    cy_r4_precipitation_thunder_and_heat_keep_priority,
    cy_r4_geography_is_scene_consistent,
    cy_r4_morning_evening_and_recovery_temporal_integrity,
    cy_r4_contract_is_minimal_and_diagnostics_stay_out_of_cache_key,
    cy_r4_production_derived_chain_from_city_evidence,
    cy_r41_wmo2_on_every_coastal_city_is_partly_cloudy_not_overcast,
    cy_r41_wmo_sky_classes_and_combinations_follow_visual_taxonomy,
    cy_r41_missing_mandatory_city_is_not_compensated_by_a_duplicate,
    cy_r41_wrong_read_multiplicity_fails_closed,
    cy_r41_structured_text_contradiction_fails_closed,
    cy_r41_rejected_contract_never_keeps_a_positive_editorial_sky,
    cy_temperature_production_0712_air_water_and_geography,
    cy_temperature_sst_never_becomes_air_or_heat,
    cy_temperature_point_time_is_not_daily_max,
    cy_temperature_r41_structured_sky_does_not_promote_water,
    cy_temperature_summary_troodos_spellings_and_strict_cities,
]


def main() -> None:
    for test in TESTS:
        test()
        print(f"PASS: {test.__name__}")
    print(f"OK: {len(TESTS)} Cyprus synthetic visual checks passed")


if __name__ == "__main__":
    main()
