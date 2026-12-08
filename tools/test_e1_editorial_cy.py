#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E1-R1 editorial regressions for Cyprus (offline, presentation-only).

Covers: unknown/missing signal is not published as calm; no wellbeing promises in
the voice banks; voice/plan/footer wording keeps the visual parser's facts; daily,
weekly, FX and quiz hashtag taxonomy; no unconditional time-of-day advice; no
Kp/VoC scheduling advice. Run directly or through tools/test_format_v2_cy.py.
"""
from __future__ import annotations

import json
import sys
import types
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

imghdr_stub = types.ModuleType("imghdr")
imghdr_stub.what = lambda file, h=None: None
sys.modules.setdefault("imghdr", imghdr_stub)
pendulum_stub = types.ModuleType("pendulum")
pendulum_stub.DateTime = object
sys.modules.setdefault("pendulum", pendulum_stub)
telegram_stub = types.ModuleType("telegram")
telegram_stub.Bot = object
telegram_stub.constants = types.SimpleNamespace(ParseMode=types.SimpleNamespace(HTML="HTML"))
sys.modules.setdefault("telegram", telegram_stub)

import cyprus_culture_quiz as quiz  # noqa: E402
import editorial_voice as ev  # noqa: E402
import format_v2  # noqa: E402
import send_weekly_forecast as weekly  # noqa: E402
import visual_context_cy  # noqa: E402
from image_prompt_cy_scene import build_cyprus_visual_decision  # noqa: E402
from safe_test_post import _apply_editorial_voice, _cy_daily_hashtags  # noqa: E402

# Wellbeing/favourable promises and "calm" claims that missing data cannot support.
PROMISES = (
    "предсказуем", "сюрприз", "не спорит", "свободно", "комфортн", "спокойн", "тяжелее",
    "утомительн", "выносливост", "лёгк", "благоприятн", "идеальн", "хороший день",
)

MORNING_POOR_AIR = """<b>🌅 Кипр сегодня (27.06.2026)</b>
✨ VayboMeter: 7.0/10 — с оговорками.
🌡 Теплее всего — Никосия (30°), прохладнее — Тродос (22°).
💨 Ветер: 3.0 м/с • порывы до 5 м/с.
☀️ УФ 5 — умеренный.
🏭 Воздух: AQI 125 (высокий) • PM₂.₅ 18 / PM₁₀ 69
🌊 Море: вода 27°C; волна спокойная.
✅ План: перед выходом сверить прогноз по своему району.
#Кипр #погода #здоровье
"""

NO_SIGNAL_EVENING = """<b>🌅 Кипр: погода на завтра (27.06.2026)</b>
✨ VayboMeter завтра: 7.4/10 — хорошо.
🏭 Воздух: AQI 40 • PM₂.₅ 8 / PM₁₀ 14
#Кипр #погода #здоровье #Никосия #Тродос
"""

LEGACY_MORNING = """<b>🌅 Кипр: погода на сегодня (27.06.2026)</b>
Доброе утро. Теплее всего — Никосия (31°), прохладнее — Тродос (22°).
💨 Ветер: 3.0 м/с • порывы до 5 м/с • 🔹 1012 гПа.
🏭 Воздух: AQI 40 (низкий) • PM₂.₅ 8 / PM₁₀ 14
✅ Сегодня: вода и завтрак, 20-мин прогулка до полудня, короткая растяжка вечером.
#Кипр #погода #здоровье
"""


def _visual(text: str, mode: str) -> str:
    d = build_cyprus_visual_decision(text, post_type=mode, visibility_metadata=None)
    return json.dumps({"m": d.metadata, "p": d.prompt}, sort_keys=True, ensure_ascii=False, default=str)


def test_unknown_signal_is_not_calm() -> None:
    assert ev.CYPRUS_MORNING_VARIANTS["CALM"] == [] and ev.CYPRUS_EVENING_VARIANTS["CALM"] == []
    assert ev.build_morning_human_line("Кипр", "2026-06-27", {}) == ""
    assert ev.build_evening_human_line("Кипр", "2026-06-27", {}) == ""
    out = _apply_editorial_voice(NO_SIGNAL_EVENING, "evening")
    assert "💬" not in out
    assert [l for l in out.splitlines() if l.strip()] == [l for l in NO_SIGNAL_EVENING.splitlines() if l.strip()]


# E1-R1 repair: no reference to other lines and no comparison without comparative data.
FORBIDDEN_REFERENCES = ("выше", "ниже", "строк", "обычн", "чем ")

HOT_MORNING = MORNING_POOR_AIR.replace("🌡 Теплее всего — Никосия (30°)", "🌡 Теплее всего — Никосия (34°)").replace(
    "☀️ УФ 5 — умеренный.", "☀️ УФ 8 — очень высокий.").replace("🏭 Воздух: AQI 125 (высокий) • PM₂.₅ 18 / PM₁₀ 69\n", "")


def _all_filled(bank: dict, scenario: str) -> list[str]:
    drivers = {
        "HOT_UV": [ev._hot_uv_driver(c) for c in ({"max_temp": 33}, {"uv": 7}, {"max_temp": 33, "uv": 7})],
        "POOR_AIR": [ev._poor_air_driver(c) for c in ({"aqi": 150}, {"pm25": 30}, {"pm10": 80},
                                                       {"aqi": 150, "pm25": 30, "pm10": 80}, {"poor_air": True})],
    }[scenario]
    return [t.replace("{d}", d) for t in bank[scenario] for d in drivers]


def test_voice_banks_make_no_wellbeing_promises() -> None:
    for bank in (ev.CYPRUS_MORNING_VARIANTS, ev.CYPRUS_EVENING_VARIANTS):
        for scenario, phrases in bank.items():
            filled = _all_filled(bank, scenario) if scenario in ("HOT_UV", "POOR_AIR") else phrases
            for phrase in filled:
                low = phrase.lower()
                # negative categories ("неблагоприятн", "неидеальн") are not promises
                promise_text = low.replace("неблагоприятн", "").replace("неидеальн", "")
                for word in PROMISES:
                    if scenario == "WINDY_COAST" and word == "комфорт":
                        continue  # unchanged wind wording: "меняет ощущение комфорта"
                    assert word not in promise_text, (scenario, phrase, word)
                if scenario in ("HOT_UV", "POOR_AIR"):
                    for ref in FORBIDDEN_REFERENCES:
                        assert ref not in low, (scenario, phrase, ref)
    # Heat is named only by the evidence-bound driver, never by the template itself.
    for phrase in ev.CYPRUS_MORNING_VARIANTS["HOT_UV"] + ev.CYPRUS_EVENING_VARIANTS["HOT_UV"]:
        assert "{d}" in phrase and "жар" not in phrase.lower() and "зно" not in phrase.lower(), phrase
    for variant in ev.CYPRUS_WEEKLY_VARIANTS + [ev.CYPRUS_WEEKLY_INCOMPLETE]:
        assert not any(word in variant.lower() for word in PROMISES), variant
    assert ev.build_weekly_meaning("Кипр", date(2026, 7, 1), {}) == ev.CYPRUS_WEEKLY_INCOMPLETE


def test_voice_drivers_name_only_present_evidence() -> None:
    """All HOT_UV/POOR_AIR variants, including partial data."""
    assert ev._hot_uv_driver({"max_temp": 32}) == "дневная жара"            # heat, UV absent
    assert ev._hot_uv_driver({"max_temp": 32, "uv": None}) == "дневная жара"
    assert ev._hot_uv_driver({"uv": 6}) == "высокий УФ"                       # UV, temperature absent
    assert ev._hot_uv_driver({"uv": 7, "max_temp": 25}) == "высокий УФ"      # cool day: no heat claim
    assert ev._hot_uv_driver({"uv": 9, "max_temp": 35}) == "жара и высокий УФ"
    assert ev._hot_uv_driver({"uv": 5, "max_temp": 31}) == ""
    assert ev._poor_air_driver({"aqi": 125}) == "общий индекс — в неблагоприятной зоне"
    assert ev._poor_air_driver({"aqi": None, "pm10": 69}) == "PM₁₀ — в неблагоприятной зоне"   # AQI absent
    assert ev._poor_air_driver({"aqi": 60, "pm25": 22}) == "PM₂.₅ — в неблагоприятной зоне"   # AQI present, low
    assert ev._poor_air_driver({"aqi": 125, "pm25": 20, "pm10": 69}) == "общий индекс, PM₂.₅ и PM₁₀ — в неблагоприятной зоне"
    assert ev._poor_air_driver({"poor_air": True}) == "отмечено как неидеальное"   # explicit wording, no values
    assert ev._poor_air_driver({"aqi": 40, "pm25": 8}) == ""
    # A scenario without its driver evidence publishes no voice line at all.
    assert ev.build_morning_human_line("Кипр", "2026-06-27", {"heat": False, "uv_high": False}) == ""
    for day in range(1, 15):
        line = ev.build_morning_human_line("Кипр", f"2026-06-{day:02d}", {"uv": 7, "max_temp": 25})
        assert line and "жар" not in line and "УФ" in line, line
        line = ev.build_evening_human_line("Кипр", f"2026-06-{day:02d}", {"pm10": 69})
        assert line and "индекс" not in line and "PM₂.₅" not in line and "PM₁₀" in line, line


def test_voice_banks_keep_visual_index_contract() -> None:
    # deterministic_variant picks by index modulo bank size; sizes are part of the contract.
    assert [len(ev.CYPRUS_MORNING_VARIANTS[k]) for k in ("LOCAL_WEATHER", "HOT_UV", "WINDY_COAST", "POOR_AIR")] == [2, 4, 3, 3]
    assert [len(ev.CYPRUS_EVENING_VARIANTS[k]) for k in ("LOCAL_WEATHER", "HOT_UV", "WINDY_COAST", "POOR_AIR")] == [2, 3, 3, 3]
    # The dust wording read by the visual parser stays at the same index.
    assert [i for i, p in enumerate(ev.CYPRUS_MORNING_VARIANTS["POOR_AIR"]) if "пыл" in p] == [2]
    assert [i for i, p in enumerate(ev.CYPRUS_EVENING_VARIANTS["POOR_AIR"]) if "пыл" in p] == [1]
    # Drivers never contain the parser's weather token "aqi" (next to "пыл" it would add dust).
    for c in ({"aqi": 150}, {"aqi": 150, "pm25": 30, "pm10": 80}):
        assert "aqi" not in ev._poor_air_driver(c).lower()
    # With consistent evidence, every non-dust phrase is invisible to the visual parser.
    for fixture, scenario in ((MORNING_POOR_AIR, "POOR_AIR"), (HOT_MORNING, "HOT_UV")):
        lines = fixture.splitlines()
        cond = __import__("safe_test_post")._cyprus_voice_conditions(fixture, "morning")
        assert ev._scenario(cond) == scenario
        driver = ev._hot_uv_driver(cond) if scenario == "HOT_UV" else ev._poor_air_driver(cond)
        reference = _visual(fixture, "morning")
        for template in ev.CYPRUS_MORNING_VARIANTS[scenario]:
            if "пыл" in template:
                continue
            text = "\n".join(lines[:1] + ["💬 По ощущениям дня: " + template.replace("{d}", driver)] + lines[1:])
            assert _visual(text, "morning") == reference, (scenario, template)


def test_morning_full_moon_and_no_sea_reproduction() -> None:
    """E1-R1 repair regression: heat-only mornings (no UV line) from the morning fixtures."""
    import test_format_v2_morning_cy as M

    for name in ("MORNING_FULL_MOON", "MORNING_NO_SEA"):
        v2 = format_v2.build_morning_format_v2("Кипр", getattr(M, name))
        out = _apply_editorial_voice(v2, "morning")
        voice = [l for l in out.splitlines() if l.startswith("💬")]
        plan = [l for l in out.splitlines() if l.startswith("✅ План:")]
        has_uv_line = any(l.startswith("☀️") and "УФ" in l for l in out.splitlines())
        assert not has_uv_line, name
        assert voice == ["💬 По ощущениям дня: " + voice[0].split(": ", 1)[1]] and "дневная жара" in voice[0], (name, voice)
        assert "УФ" not in voice[0] and not any(r in voice[0].lower() for r in FORBIDDEN_REFERENCES), (name, voice)
        # heat evidence is published -> sun-safety recommendation is kept in the plan
        assert len(plan) == 1 and "SPF, тень и питьё" in plan[0], (name, plan)


def test_fallback_plan_sun_safety_is_evidence_gated() -> None:
    lines_hot = ["🌡 Теплее всего — Никосия (32°), прохладнее — Тродос (24°)."]
    lines_uv = ["🌡 Теплее всего — Никосия (28°), прохладнее — Тродос (20°).", "☀️ УФ 6 — высокий."]
    lines_mild = ["🌡 Теплее всего — Никосия (28°), прохладнее — Тродос (20°).", "☀️ УФ 5 — умеренный."]
    for lines in (lines_hot, lines_uv):
        assert "SPF, тень и питьё" in format_v2._e1_morning_fallback_plan("", lines)
    assert format_v2._e1_morning_fallback_plan("", lines_mild) == "перед выходом сверить прогноз по своему району"
    assert format_v2._e1_morning_fallback_plan("", []) == "перед выходом сверить прогноз по своему району"


def test_daily_hashtag_taxonomy() -> None:
    morning = _cy_daily_hashtags(MORNING_POOR_AIR, "morning")
    assert morning == "#Кипр #Погода #Сегодня #КачествоВоздуха #Море", morning
    evening = _cy_daily_hashtags(NO_SIGNAL_EVENING, "evening")
    assert evening == "#Кипр #Погода #Завтра", evening
    # Hashtag lines are never evidence for event tags.
    assert _cy_daily_hashtags("#Море #КачествоВоздуха\nтекст", "morning") == "#Кипр #Погода #Сегодня"
    for tags in (morning, evening):
        parts = tags.split()
        assert 3 <= len(parts) <= 6 and len(parts) == len(set(parts))
        # Parser-read words are deferred: they would change visual facts.
        assert not {"#Гроза", "#Туман", "#Пыль"} & set(parts)
    # The footer itself does not change visual facts.
    base_footer = MORNING_POOR_AIR.replace("#Кипр #погода #здоровье", "#Кипр #погода #здоровье #Никосия #Тродос")
    e1_footer = MORNING_POOR_AIR.replace("#Кипр #погода #здоровье", morning)
    assert _visual(base_footer, "morning") == _visual(e1_footer, "morning")


def test_morning_plan_has_no_unconditional_time_of_day_advice() -> None:
    assert tuple(format_v2._E1_VISUAL_COASTAL_WORDS) == tuple(visual_context_cy._COASTAL_WORDS)
    text = format_v2.build_morning_format_v2("Кипр", LEGACY_MORNING)
    plans = [l for l in text.splitlines() if l.startswith("✅ План:")]
    assert plans == ["✅ План: перед выходом сверить прогноз по своему району; у воды — по ситуации на месте."], plans
    assert "до полудня" not in text and "растяжка" not in text
    no_water = LEGACY_MORNING.replace("вода и завтрак, ", "")
    text = format_v2.build_morning_format_v2("Кипр", no_water)
    assert [l for l in text.splitlines() if l.startswith("✅ План:")] == ["✅ План: перед выходом сверить прогноз по своему району."]


def test_weekly_plan_sea_and_tags() -> None:
    voc = ["⚫️ VoC: 01.07 19:13–21:33 — не перегружать расписание."]
    incomplete = weekly._plan_lines({}, False, True, voc)
    assert incomplete[0].startswith("• ориентироваться на ежедневные прогнозы")
    full = weekly._plan_lines({"uv_max": 8.0}, True, True, voc)
    for lines in (incomplete, full):
        joined = " ".join(lines).lower()
        assert "утр" not in joined and "закат" not in joined, lines
        assert "перегруж" not in joined and "kp" not in joined and "voc" not in joined, lines
        assert lines[-1] == "• выход на воду — только по фактическому ветру и волне на месте."
    assert "• в дневные часы учитывать высокий UV: вода, SPF и тень;" in full
    assert "• в дневные часы учитывать высокий UV: вода, SPF и тень;" not in weekly._plan_lines({"uv_max": 5.0}, False, False, [])
    assert weekly._sea_line([27.2, 28.1]) == "Средняя вода 27–28°C — снимок на момент составления."
    assert weekly._sea_line([]) == "Данные по воде обновятся ближе к неделе."
    assert weekly._weekly_hashtags([], False, None, []) == "#Кипр #Погода #ВайбНедели"
    assert weekly._weekly_hashtags([27.0], True, (5.3,), voc) == "#Кипр #Погода #ВайбНедели #Море #КачествоВоздуха #Космопогода"
    assert weekly._weekly_hashtags([], False, (2.0,), voc) == "#Кипр #Погода #ВайбНедели #Космопогода #АстроРитм"
    # The no-lunar-data fallback line and a missing Kp value are not evidence for section tags.
    assert weekly._weekly_hashtags([], False, (None,), [weekly._LUNAR_NO_DATA_LINE]) == "#Кипр #Погода #ВайбНедели"


def test_quiz_tag_on_every_eligible_question() -> None:
    banks = sorted((ROOT / "data/cyprus_culture").glob("*/questions.jsonl"))
    assert banks
    seen = 0
    for bank in banks:
        for q in quiz.load_verified_questions(bank):
            payload = quiz.assemble_payload(q)
            if payload is None:
                continue
            seen += 1
            assert payload.question.endswith("\n#КвизКипр"), q.question_id
            assert payload.question.count("#КвизКипр") == 1
            assert len(payload.question) <= quiz.MAX_QUESTION_CHARS, q.question_id
    assert seen > 0
    # Documented limit (cyprus_culture_quiz.assemble_payload): the tag needs 10 characters, so a
    # future question longer than 290 would be published untagged. No current eligible question is.
    assert len("\n" + quiz.QUIZ_HASHTAG) == 10


def main() -> None:
    checks = (
        test_unknown_signal_is_not_calm,
        test_voice_banks_make_no_wellbeing_promises,
        test_voice_drivers_name_only_present_evidence,
        test_voice_banks_keep_visual_index_contract,
        test_morning_full_moon_and_no_sea_reproduction,
        test_fallback_plan_sun_safety_is_evidence_gated,
        test_daily_hashtag_taxonomy,
        test_morning_plan_has_no_unconditional_time_of_day_advice,
        test_weekly_plan_sea_and_tags,
        test_quiz_tag_on_every_eligible_question,
    )
    for check in checks:
        check()
        print(f"PASS {check.__name__}")
    print(f"OK: {len(checks)} Cyprus E1-R1 editorial checks passed")


if __name__ == "__main__":
    main()
