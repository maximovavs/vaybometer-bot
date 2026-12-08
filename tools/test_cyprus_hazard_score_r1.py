"""Offline Cyprus evening hazard/score regression; no provider imports or calls."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sys
import unittest
from copy import deepcopy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from visibility_context import visibility_air_penalty, visibility_condition_from_text, visibility_penalty
from post_safety import sanitize_post_text, split_telegram_text

# Forecast rows and published verdict from Telegram export 2026-12-02,
# message 2114, forecast 2026-11-30; not a reconstructed raw provider payload.
HISTORICAL = '''<b>🌅 Кипр завтра (30.11.2026)</b>
✨ VayboMeter завтра: 8.8/10 — отлично; порывы у моря и локальная погода.
🧭 Главное завтра: день неоднородный по острову.
⚠️ Главный нюанс: осадки возможны локально, особенно в горах; у моря жарко и порывисто.
🎯 Уверенность: температура надёжна; по горам и порывам возможны уточнения утром.
🌊 <b>Побережье</b>
🥶 <b>Лимассол</b>: 18/13 °C • ⛈ гроза • риск осадков до 73% • 💨 2.2 м/с (ЮВ) • порывы 6 • 1011 гПа ↓ • 🌊 21
🥶 <b>Ларнака</b>: 18/13 °C • ⛈ гроза • риск осадков до 68% • 💨 1.8 м/с (СВ) • порывы 7 • 1011 гПа ↓ • 🌊 21
🥶 <b>Пафос</b>: 18/15 °C • ⛈ гроза • риск осадков до 83% • 💨 3.4 м/с (ЮВ) • порывы 9 • 1012 гПа → • 🌊 21
🥶 <b>Паралимни</b>: 18/15 °C • ⛈ гроза • риск осадков до 75% • 💨 1.4 м/с (ВЮВ) • порывы 8 • 1011 гПа ↓ • 🌊 22
🏄 <b>Вода и спорт</b>
🧜‍♂️ <b>SUP</b>
• Лимассол — 🧜‍♂️ SUP лучше отложить: гроза • ветер 2.2 м/с • порывы до 6 м/с • волна 0.38 м.
• Ларнака — 🧜‍♂️ SUP лучше отложить: гроза • ветер 1.8 м/с • порывы до 5.9 м/с • волна 0.32 м.
• Пафос — 🧜‍♂️ SUP лучше отложить: гроза • ветер 3.4 м/с • порывы до 8.2 м/с • волна 0.4 м.
• Паралимни — 🧜‍♂️ SUP лучше отложить: гроза • ветер 1.4 м/с • порывы до 4.9 м/с • волна 0.38 м.
🏙 <b>Центр и горы</b>
<b>Никосия</b>: 17/13 °C • ⛈ гроза • риск осадков до 88% • 💨 1.8 м/с (ВСВ) • порывы 7 • 1012 гПа ↓
<b>Тродос</b>: 12/6 °C • 🌧 дождь • риск осадков до 73% • 💨 1.1 м/с (ЮЮЗ) • порывы 10 • 1012 гПа ↓
🏭 Воздух сейчас: AQI 51 (умеренный) • PM₂.₅ 5 / PM₁₀ 9 • 🛰 OM • данные на 23:00
⚠️ Астроритм: напряжённый (общий фон по лунному календарю).
✅ План завтра: запасной indoor-вариант; радар — перед выездом.
#Кипр #погода #здоровье #Никосия #Тродос'''
CALM = '''<b>🌅 Кипр завтра (30.11.2026)</b>
✨ VayboMeter завтра: 9.0/10 — отлично.
🧭 Главное завтра: спокойный день.
🎯 Уверенность: высокая.
💬 Настрой на завтра: день предсказуем.
<b>Тродос</b>: 12/6 °C • ☀️ ясно • 💨 2 м/с • порывы 5
✅ План завтра: обычные дела и прогулки.
#Кипр'''


def load_functions(path, names, constants=()):
    """Run actual selected pure production functions without import side effects."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    body = [node for node in tree.body if (
        isinstance(node, ast.FunctionDef) and node.name in names
        or isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in constants for target in node.targets))]
    namespace = dict(re=re, visibility_air_penalty=visibility_air_penalty,
                     visibility_penalty=visibility_penalty, visibility_condition_from_text=visibility_condition_from_text)
    exec(compile(ast.Module(body=body, type_ignores=[]), path, "exec"), namespace)
    return namespace


def score(text):
    names = {"_plain", "_has_actual_cyprus_storm_signal", "_num", "_numbers", "_score_label",
             "_cyprus_visibility_condition", "_cyprus_local_precipitation_kind", "_has_cyprus_precip_risk",
             "_cyprus_evening_score_line", "_cyprus_evening_forecast_aqi", "_format_reason_list", "_dedupe_score_reasons"}
    return load_functions("safe_test_post.py", names, {"_CY_STORM_NEGATION_RE", "_CY_STORM_POSITIVE_RE"})["_cyprus_evening_score_line"](text)


def complete_evidence():
    names = ("Limassol", "Larnaca", "Pafos", "Paralimni", "Nicosia", "Troodos")
    checks = [dict(city=city, date="2026-11-30", complete=True, fresh=True, wmo_known=True, thunder=False,
                   wind_known=True, gust_known=True, precipitation_known=True) for city in names]
    return dict(forecast_date="2026-11-30", city_checks=checks, city_expected_checks=6,
                region_weather_check=deepcopy(checks[0]), official_warnings_checked=True,
                official_warnings_source="cyprus_meteorology_official_verified",
                official_warnings_checked_at=datetime.now(timezone.utc))


class HistoricalRegression(unittest.TestCase):
    def test_published_2114_score(self):
        value = score(HISTORICAL)
        self.assertIn("5.4/10 — бережный режим", value)
        self.assertIn("Лимассол, Ларнака, Пафос, Паралимни, Никосия", value)
        self.assertNotIn("Тродос", value)

    def test_local_thunder_not_island_wide(self):
        source = CALM.replace("☀️ ясно", "⛈ гроза")
        value = score(source)
        self.assertIn("5.4/10", value)
        self.assertIn("Тродос", value)
        self.assertNotIn("Лимассол", value)

    def test_cold_rain_does_not_invent_coastal_heat(self):
        nuance = load_functions("format_v2.py", {"_evening_nuance"})["_evening_nuance"]
        result = nuance(dict(storm=False, rain=True, troodos=True, troodos_rain=True, coastal_rain=False), True, True)
        self.assertNotIn("жарко", result)
        self.assertIn("горах", result)


class SafetyContract(unittest.TestCase):
    def test_historical_preserves_facts_and_marine_veto(self):
        from cyprus_hazard_score import enforce_evening_hazard_score
        # Historical text alone is not evidence of fresh provider data. Use
        # explicit synthetic provenance for this cap/preservation contract.
        ev = complete_evidence()
        for item in ev["city_checks"]:
            item["thunder"] = item["city"] != "Troodos"
        out = enforce_evening_hazard_score(HISTORICAL, HISTORICAL, ev)
        self.assertIn("5.4/10", out)
        self.assertNotIn("жарко", out)
        self.assertNotIn("8.8/10", out)
        self.assertIn("в районах грозы", out)
        for row in HISTORICAL.splitlines():
            if " °C • " in row or "SUP лучше отложить" in row or row.startswith(("🏭", "#", "⚠️ Астроритм")):
                self.assertIn(row, out.splitlines())
        self.assertEqual(out, enforce_evening_hazard_score(out, HISTORICAL, ev))
        final = sanitize_post_text(out).text
        self.assertIn("5.4/10", final)
        self.assertEqual(4, final.count("SUP лучше отложить"))
        self.assertIn("гроза", final)
        self.assertTrue(split_telegram_text(final))
        self.assertTrue(all(len(x) <= 4096 for x in split_telegram_text(final)))

    def test_missing_stale_incomplete_and_duplicate_evidence(self):
        from cyprus_hazard_score import enforce_evening_hazard_score
        variants = [None, {}, dict(complete_evidence(), forecast_date="2026-12-01"),
                    dict(complete_evidence(), city_expected_checks=True)]
        for key in ("complete", "fresh", "date"):
            ev = complete_evidence(); ev["city_checks"][0][key] = False
            variants.append(ev)
        ev = complete_evidence(); ev["city_checks"][1] = ev["city_checks"][0]; variants.append(ev)
        ev = complete_evidence(); del ev["region_weather_check"]; variants.append(ev)
        for ev in variants:
            with self.subTest(ev=ev):
                out = enforce_evening_hazard_score(CALM, CALM, ev)
                self.assertIn("н/д — погодные данные неполные или устарели", out)
                self.assertNotIn("9.0/10", out)
                self.assertNotIn("спокойный день", out)
                self.assertNotIn("день предсказуем", out)

    def test_official_verification_is_not_a_bare_boolean(self):
        from cyprus_hazard_score import evening_evidence_issue
        now = datetime.now(timezone.utc)
        for updates in (dict(official_warnings_checked=False), dict(official_warnings_source=None),
                        dict(official_warnings_checked_at=None), dict(official_warnings_checked_at=now.replace(tzinfo=None)),
                        dict(official_warnings_checked_at=now + timedelta(seconds=1)),
                        dict(official_warnings_checked_at=now - timedelta(seconds=1801))):
            ev = dict(complete_evidence(), **updates)
            self.assertEqual("официальные предупреждения не проверены", evening_evidence_issue(CALM, ev, now=now))

    def test_complete_verified_synthetic_calm_noop(self):
        from cyprus_hazard_score import enforce_evening_hazard_score
        self.assertEqual(CALM, enforce_evening_hazard_score(CALM, CALM, complete_evidence()))

    def test_precipitation_probability_and_astro_are_not_thunder(self):
        from cyprus_hazard_score import evening_hazard_facts
        for extra in ("🌧 дождь • риск осадков до 99%", "🌦 осадки • риск осадков до 99%", "без грозы"):
            text = CALM.replace("☀️ ясно", extra) + "\n💬 Настрой: гроза и шторм — метафора."
            self.assertEqual(("", ()), evening_hazard_facts(text))
        self.assertEqual(("", ()), evening_hazard_facts(CALM + "\n⚠️ По прогнозу: гроза, вероятно, не ожидается"))

    def test_preserve_source_warning_lost_by_formatter(self):
        from cyprus_hazard_score import enforce_evening_hazard_score
        raw = "⚠️ <b>По прогнозу</b>: сильный дождь, ветер до 13 м/с"
        ev = complete_evidence()
        out = enforce_evening_hazard_score(CALM, CALM + "\n" + raw, ev)
        self.assertIn(raw, out)
        self.assertIn("5.4/10", out)
        self.assertIn("сильный дождь", out)
        self.assertEqual(out, enforce_evening_hazard_score(out, CALM + "\n" + raw, ev))

    def test_thresholds_and_mountain_scope(self):
        from cyprus_hazard_score import evening_hazard_facts
        for wind, gust, hazardous in ((12.9,14.9,False),(13,14.9,True),(2,15,True)):
            source = CALM.replace("2 м/с • порывы 5", f"{wind} м/с • порывы {gust}")
            reason, _ = evening_hazard_facts(source)
            self.assertEqual(bool(reason), hazardous)
            if hazardous:
                self.assertIn("Тродос", reason); self.assertNotIn("Лимассол", reason)

    def test_structured_thunder_requires_date_and_freshness(self):
        from cyprus_hazard_score import evening_hazard_facts
        ev = complete_evidence(); ev["city_checks"][-1]["thunder"] = True
        self.assertEqual("гроза по прогнозу: Тродос", evening_hazard_facts(CALM, ev)[0])
        for key, value in (("fresh", False), ("date", "2026-11-29"), ("wmo_known", False)):
            bad = deepcopy(ev); bad["city_checks"][-1][key] = value
            self.assertEqual("", evening_hazard_facts(CALM, bad)[0])

    def test_cap_never_raises_low_score_or_upgrades_unknown(self):
        from cyprus_hazard_score import constrain_evening_score
        self.assertIn("3.2/10", constrain_evening_score("✨ VayboMeter завтра: 3.2/10", "гроза"))
        self.assertIn("3.2/10", constrain_evening_score("✨ VayboMeter завтра: 3.29/10", "гроза"))
        self.assertIn("н/д", constrain_evening_score("✨ VayboMeter завтра: н/д", "гроза"))

    def test_malformed_conclusion_does_not_consume_city_or_warning(self):
        from cyprus_hazard_score import enforce_evening_hazard_score
        text = CALM.replace("<b>Тродос", "📌 Вывод:\n<b>Тродос").replace("☀️ ясно", "⛈ гроза")
        out = enforce_evening_hazard_score(text, text, None)
        self.assertIn("<b>Тродос</b>: 12/6 °C • ⛈ гроза • 💨 2 м/с • порывы 5", out)


class FreshnessRepair(unittest.TestCase):
    def final(self, source, ev, text=None):
        from cyprus_hazard_score import enforce_evening_hazard_score
        out = enforce_evening_hazard_score(source if text is None else text, source, ev)
        self.assertEqual(out, enforce_evening_hazard_score(out, source, ev))
        return out

    def score_line(self, text):
        return next(line for line in text.splitlines() if line.startswith("✨ VayboMeter"))

    def test_stale_thunder_not_confirmed_by_other_fresh_cities(self):
        source = CALM.replace("☀️ ясно", "⛈ гроза")
        ev = complete_evidence()
        ev["city_checks"][-1].update(fresh=False, thunder=True)
        out = self.final(source, ev)
        self.assertIn("н/д", self.score_line(out))
        self.assertIn("опасность не подтверждена актуальными данными", out)
        self.assertIn("гроза по прогнозу: Тродос", out)
        self.assertIn("в районах возможной грозы отложите выход на воду", out)
        self.assertNotIn("5.4/10", out)
        self.assertIn(next(line for line in source.splitlines() if "°C" in line), out)

    def test_fresh_thunder_keeps_cap_despite_unrelated_stale_calm(self):
        source = CALM.replace("☀️ ясно", "⛈ гроза")
        ev = complete_evidence()
        ev["city_checks"][-1]["thunder"] = True
        ev["city_checks"][0]["fresh"] = False
        out = self.final(source, ev)
        self.assertIn("5.4/10", self.score_line(out))
        self.assertIn("Тродос", self.score_line(out))
        self.assertNotIn("Лимассол", self.score_line(out))
        self.assertNotIn("опасность не подтверждена актуальными данными", out)

    def test_mixed_fresh_and_stale_thunder_distinct_scopes(self):
        source = CALM.replace("☀️ ясно", "⛈ гроза")
        source += "\n<b>Ларнака</b>: 18/12 °C • ⛈ гроза • 💨 2 м/с • порывы 5"
        ev = complete_evidence()
        ev["city_checks"][-1].update(fresh=False, thunder=True)
        ev["city_checks"][1]["thunder"] = True
        out = self.final(source, ev)
        self.assertIn("5.4/10", self.score_line(out))
        self.assertIn("Ларнака", self.score_line(out))
        self.assertNotIn("Тродос", self.score_line(out))
        self.assertIn("⚠️ опасность не подтверждена актуальными данными: гроза по прогнозу: Тродос", out)

    def test_fresh_and_stale_wind_keep_existing_thresholds(self):
        for wind, gust in ((13, 5), (2, 15)):
            source = CALM.replace("2 м/с • порывы 5", f"{wind} м/с • порывы {gust}")
            ev = complete_evidence()
            self.assertIn("5.4/10", self.score_line(self.final(source, ev)))
            for change in (dict(fresh=False), dict(wind_known=False), dict(gust_known=False)):
                with self.subTest(wind=wind, gust=gust, change=change):
                    bad = deepcopy(ev); bad["city_checks"][-1].update(change)
                    out = self.final(source, bad)
                    self.assertIn("н/д", self.score_line(out))
                    self.assertIn("опасный ветер по прогнозу: Тродос", out)
                    self.assertIn("опасность не подтверждена актуальными данными", out)

    def test_stale_region_warning_preserved_and_qualified(self):
        raw = "⚠️ <b>По прогнозу</b>: сильный дождь, ветер до 13 м/с"
        source = CALM + "\n" + raw
        ev = complete_evidence(); ev["region_weather_check"]["fresh"] = False
        for text in (source, CALM):
            out = self.final(source, ev, text=text)
            self.assertIn("н/д", self.score_line(out))
            self.assertEqual(1, out.count(raw + " (актуальность не подтверждена)"))
            self.assertIn("опасность не подтверждена актуальными данными", out)
            self.assertNotIn("5.4/10", out)

    def test_fresh_region_warning_not_confirmed_by_stale_city_or_vice_versa(self):
        raw = "⚠️ <b>По прогнозу</b>: сильный дождь"
        source = CALM.replace("☀️ ясно", "⛈ гроза") + "\n" + raw
        ev = complete_evidence(); ev["city_checks"][-1].update(fresh=False, thunder=True)
        out = self.final(source, ev)
        self.assertIn("5.4/10", self.score_line(out))
        self.assertIn("сильный дождь", self.score_line(out))
        self.assertNotIn("Тродос", self.score_line(out))
        self.assertIn("гроза по прогнозу: Тродос", out)
        ev["city_checks"][-1]["fresh"] = True; ev["region_weather_check"]["fresh"] = False
        out = self.final(source, ev)
        self.assertIn("5.4/10", self.score_line(out))
        self.assertIn("Тродос", self.score_line(out))
        self.assertNotIn("сильный дождь", self.score_line(out))
        self.assertIn(raw + " (актуальность не подтверждена)", out)

    def test_hourly_only_stale_signal_still_warns(self):
        ev = complete_evidence(); ev["city_checks"][-1].update(thunder=True, fresh=False)
        out = self.final(CALM, ev)
        self.assertIn("н/д", self.score_line(out))
        self.assertIn("гроза по прогнозу: Тродос", out)
        ev["city_checks"][-1]["fresh"] = True
        self.assertIn("5.4/10", self.score_line(self.final(CALM, ev)))

    def test_unmatched_wrong_date_duplicate_or_contradictory_evidence(self):
        source = CALM.replace("☀️ ясно", "⛈ гроза")
        valid = complete_evidence(); valid["city_checks"][-1]["thunder"] = True
        variants = [None, dict(valid, forecast_date="2026-11-29")]
        for change in (dict(date="2026-11-29"), dict(wmo_known=False), dict(thunder=False)):
            ev = deepcopy(valid); ev["city_checks"][-1].update(change); variants.append(ev)
        ev = deepcopy(valid); ev["city_checks"].append(deepcopy(ev["city_checks"][-1])); variants.append(ev)
        ev = deepcopy(valid); ev["city_checks"].pop(); variants.append(ev)
        for ev in variants:
            with self.subTest(ev=ev):
                out = self.final(source, ev)
                self.assertIn("н/д", self.score_line(out))
                self.assertIn("опасность не подтверждена актуальными данными", out)

    def test_historical_without_provenance_preserves_marine_veto(self):
        out = self.final(HISTORICAL, None)
        self.assertIn("н/д", self.score_line(out))
        self.assertNotIn("8.8/10", out)
        self.assertIn("опасность не подтверждена актуальными данными", out)
        self.assertIn("Лимассол, Ларнака, Пафос, Паралимни, Никосия", out)
        self.assertEqual(4, out.count("SUP лучше отложить"))
        for line in HISTORICAL.splitlines():
            if " °C • " in line or "SUP лучше отложить" in line or line.startswith(("🏭", "#", "⚠️ Астроритм")):
                self.assertIn(line, out.splitlines())

    def test_unverified_official_warning_not_authenticated_by_forecast(self):
        raw = "⚠️ Официальное предупреждение: гроза"
        ev = complete_evidence(); ev["official_warnings_checked"] = False
        out = self.final(CALM + "\n" + raw, ev)
        self.assertIn("н/д", self.score_line(out))
        self.assertIn("официальные предупреждения не проверены", out)
        self.assertIn(raw + " (актуальность не подтверждена)", out)

    def test_fresh_hazard_never_raises_low_or_unknown_score(self):
        source = CALM.replace("☀️ ясно", "⛈ гроза")
        ev = complete_evidence(); ev["city_checks"][-1]["thunder"] = True
        for before, after in (("3.2/10", "3.2/10"), ("н/д", "н/д")):
            text = source.replace("9.0/10", before)
            self.assertIn(after, self.score_line(self.final(source, ev, text=text)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
