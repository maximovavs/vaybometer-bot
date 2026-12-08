"""Final Cyprus evening forecast safety constraint; no I/O or provider calls.

This is a forecast comfort score, not official warning authentication or a
water-sport permission. The established Cyprus morning 5.4 ceiling is reused
for confirmed hazardous forecasts, including locally scoped WMO thunder.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
import math
import re


_CITY_NAMES = {"Limassol": "Лимассол", "Larnaca": "Ларнака", "Pafos": "Пафос",
               "Paralimni": "Паралимни", "Nicosia": "Никосия", "Troodos": "Тродос"}
_CITY_NAMES_RU = tuple(_CITY_NAMES.values())
_CITY_ROW = re.compile(r"^(?:🥵|😎|😌|🥶|•)?\s*(" + "|".join(_CITY_NAMES_RU)
                       + r"):.*?°C\s*•\s*(.*)$")
_WARNING = re.compile(r"^⚠️?\s*(По прогнозу|Официальное предупреждение|Штормовое предупреждение):\s*(.+)$", re.I)
_SCORE = re.compile(r"^✨\s*VayboMeter(?:\s+завтра)?:\s*(\d+(?:[.,]\d+)?)\s*/\s*10\b", re.I)


def _plain(text: str) -> str:
    return re.sub(r"</?b>", "", text).strip()


def _number_at_least(pattern: str, text: str, threshold: float) -> bool:
    return any(float(m.group(1).replace(",", ".")) >= threshold
               for m in re.finditer(pattern, text, flags=re.I))


def _wind_hazard(text: str) -> bool:
    # Existing Cyprus morning score thresholds, not a new marine rule.
    return (_number_at_least(r"порывы\s*(?:до\s*)?(\d+(?:[.,]\d+)?)", text, 15)
            or _number_at_least(r"(?:💨\s*|ветер\s+до\s+)(\d+(?:[.,]\d+)?)\s*м/с", text, 13))


def _target_date(text: str) -> str:
    title = next((line for line in text.splitlines() if line.strip()), "")
    m = re.search(r"\((\d{2}\.\d{2}\.\d{4})\)", title)
    try:
        return datetime.strptime(m.group(1), "%d.%m.%Y").date().isoformat() if m else ""
    except ValueError:
        return ""


def _fresh_city_check(item: object, target: str) -> bool:
    return (isinstance(item, dict) and bool(target) and item.get("date") == target
            and item.get("fresh") is True)


def _warning_reasons(body: str) -> list[str]:
    # The builder emits atomic reasons, not free-form narrative. Reject
    # ambiguous / negated prose instead of manufacturing a warning.
    found = []
    for part in re.split(r",\s+|;\s*", body.rstrip(".")):
        part = part.strip().lower()
        if part in {"гроза", "гроза (wmo)", "гроза с градом", "сильный дождь"}:
            found.append(part)
        elif re.fullmatch(r"(?:ветер|порывы) до \d+(?:[.,]\d+)? м/с", part):
            if _wind_hazard(part):
                found.append(part)
        else:
            return []
    return found


def _hazard_reason(thunder: set[str], wind: set[str], unspecified: list[str]) -> str:
    reasons = []
    if thunder:
        reasons.append("гроза по прогнозу: " + ", ".join(x for x in _CITY_NAMES_RU if x in thunder))
    if wind:
        reasons.append("опасный ветер по прогнозу: " + ", ".join(x for x in _CITY_NAMES_RU if x in wind))
    if unspecified:
        reasons.append("опасные явления по предупреждению: " + ", ".join(dict.fromkeys(unspecified)))
    return "; ".join(reasons)


def _evening_hazard_status(
    source: str, evidence: dict | None, *, require_fresh: bool,
) -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
    """Partition hazards by the provenance of their own city/region observation.

    Text-only mode is a preliminary conservative ceiling, not a publication
    claim. Final mode requires the matching target-date observation; a fresh
    neighbouring city or a fresh regional point cannot authenticate a city row.
    """
    target = _target_date(source)
    aligned = isinstance(evidence, dict) and bool(target) and evidence.get("forecast_date") == target
    checks = evidence.get("city_checks") if aligned else None
    region = evidence.get("region_weather_check") if aligned else None
    city_checks: dict[str, list[dict]] = {}
    if isinstance(checks, list):
        for item in checks:
            if isinstance(item, dict) and isinstance(item.get("city"), str) and item["city"] in _CITY_NAMES:
                city_checks.setdefault(_CITY_NAMES[item["city"]], []).append(item)
    fresh_thunder: set[str] = set()
    stale_thunder: set[str] = set()
    fresh_wind: set[str] = set()
    stale_wind: set[str] = set()
    fresh_warnings: list[str] = []
    stale_warnings: list[str] = []
    warnings: list[str] = []
    unconfirmed_warning_lines: list[str] = []

    def thunder_confirmed(item):
        return (_fresh_city_check(item, target) and item.get("wmo_known") is True
                and item.get("thunder") is True)

    def wind_confirmed(item):
        return (_fresh_city_check(item, target) and item.get("wind_known") is True
                and item.get("gust_known") is True)

    for raw in source.splitlines():
        line = _plain(raw)
        city = _CITY_ROW.fullmatch(line)
        if city:
            name, fields = city.groups()
            matches = city_checks.get(name, [])
            item = matches[0] if len(matches) == 1 else None
            if any(re.fullmatch(r"(?:⛈(?:️)?\s*)?гроза(?:\s*\(WMO\))?", field.strip(), re.I)
                   for field in fields.split("•")):
                (fresh_thunder if not require_fresh or thunder_confirmed(item) else stale_thunder).add(name)
            if _wind_hazard(fields):
                (fresh_wind if not require_fresh or wind_confirmed(item) else stale_wind).add(name)
            continue
        alert = _WARNING.fullmatch(line)
        if not alert:
            continue
        heading, body = alert.groups()
        found = _warning_reasons(body)
        if not found:
            continue
        warnings.append(raw.strip())
        for reason in found:
            # The regional forecast warning comes from the same regional weather
            # fetch. A bare official-warning heading is not authenticated by it.
            confirmed = not require_fresh
            if require_fresh and heading.lower() == "по прогнозу" and _fresh_city_check(region, target):
                if reason.startswith("гроза"):
                    confirmed = thunder_confirmed(region)
                elif reason == "сильный дождь":
                    confirmed = region.get("precipitation_known") is True
                else:
                    confirmed = wind_confirmed(region)
            (fresh_warnings if confirmed else stale_warnings).append(reason)
            if not confirmed:
                unconfirmed_warning_lines.append(raw.strip())

    # Hourly-only thunder may not be visible in the daily city row. Preserve
    # the signal even when the target-date payload is stale or incomplete.
    for name, items in city_checks.items():
        if any(item.get("date") == target and item.get("thunder") is True for item in items):
            if len(items) == 1 and thunder_confirmed(items[0]):
                fresh_thunder.add(name)
            elif require_fresh:
                stale_thunder.add(name)
    if isinstance(region, dict) and region.get("date") == target and region.get("thunder") is True:
        # The existing regional collector point is near Limassol, not an
        # authenticated island-wide warning inventory.
        if thunder_confirmed(region):
            fresh_thunder.add("Лимассол")
        elif require_fresh:
            stale_thunder.add("Лимассол")
    return (_hazard_reason(fresh_thunder, fresh_wind, fresh_warnings),
            _hazard_reason(stale_thunder, stale_wind, stale_warnings),
            tuple(dict.fromkeys(warnings)), tuple(dict.fromkeys(unconfirmed_warning_lines)))


def evening_hazard_facts(source: str, evidence: dict | None = None) -> tuple[str, tuple[str, ...]]:
    """Preliminary text-based ceiling; final publication uses matched provenance."""
    hazard, _, warnings, _ = _evening_hazard_status(source, evidence, require_fresh=False)
    return hazard, warnings


def evening_evidence_issue(source: str, evidence: dict | None, *, now: datetime | None = None) -> str:
    """Do not reuse current AQI or upgrade model warnings to official clearance."""
    target = _target_date(source)
    if not isinstance(evidence, dict) or not target or evidence.get("forecast_date") != target:
        return "погодные данные неполные или устарели"
    checks = evidence.get("city_checks")
    expected = evidence.get("city_expected_checks")
    region = evidence.get("region_weather_check")
    if (type(expected) is not int or expected != len(_CITY_NAMES)
            or not isinstance(checks, list) or len(checks) != expected
            or not all(_fresh_city_check(c, target) and c.get("complete") is True for c in checks)
            or {str(c.get("city")) for c in checks} != set(_CITY_NAMES)
            or not _fresh_city_check(region, target) or region.get("complete") is not True):
        return "погодные данные неполные или устарели"
    checked = evidence.get("official_warnings_checked_at")
    verified = (evidence.get("official_warnings_checked") is True
                and evidence.get("official_warnings_source") == "cyprus_meteorology_official_verified"
                and isinstance(checked, datetime) and checked.utcoffset() is not None)
    if verified:
        age = ((now or datetime.now(timezone.utc)) - checked).total_seconds()
        verified = math.isfinite(age) and 0 <= age <= 1800
    return "" if verified else "официальные предупреждения не проверены"


def constrain_evening_score(line: str, hazard: str, issue: str = "") -> str:
    """Never raise a score. A confirmed hazard retains the morning ceiling."""
    match = _SCORE.match(_plain(line))
    if hazard and match:
        value = min(Decimal(match.group(1).replace(",", ".")), Decimal("5.4"))
        value = value.quantize(Decimal("0.1"), rounding=ROUND_DOWN)
        return f"✨ VayboMeter завтра: {value:.1f}/10 — бережный режим; {hazard}."
    if hazard or issue:
        reason = "; ".join(x for x in (hazard, issue) if x)
        return f"✨ VayboMeter завтра: н/д — {reason}."
    return line


def enforce_evening_hazard_score(text: str, source: str, evidence: dict | None) -> str:
    """Final safety guard after ordinary editorial passes, before sanitization.

    Keep forecast city rows, marine decisions, numerical weather facts, other
    alerts, astro, and hashtags verbatim. Rewrite generated verdict/plan lines,
    restore dropped source severe warnings and qualify unconfirmed hazards.
    Do not add a positive activity recommendation or authenticate an official warning.
    """
    hazard, unconfirmed, warnings, unconfirmed_warnings = _evening_hazard_status(
        source, evidence, require_fresh=True)
    issue = evening_evidence_issue(source, evidence)
    limitation = "опасность не подтверждена актуальными данными: " + unconfirmed if unconfirmed else ""
    if limitation:
        issue = "; ".join(x for x in (issue, limitation) if x)
    caution = "; ".join(x for x in (hazard, unconfirmed) if x)
    if not caution and not issue:
        return text
    lines = text.splitlines()
    out: list[str] = []
    conclusion_next = False
    for raw in lines:
        line = _plain(raw)
        if conclusion_next and line:
            # Never consume a city/warning/data line after a malformed heading.
            conclusion_next = False
            if line.startswith(("День комфортный", "День в целом хороший", "День рабочий",
                                "День лучше", "Главная нагрузка", "Для прогулок у моря",
                                "Утром возможна дымка", "Достоверная оценка")):
                out.append("День планируйте с учётом прогноза и предупреждений по району; при опасных условиях отложите активность.")
                continue
        if line.startswith("📌 Вывод"):
            out.append(raw)
            conclusion_next = True
        elif line.startswith(("✨ VayboMeter завтра:", "✨ VayboMeter:")):
            out.append(constrain_evening_score(raw, hazard, issue))
        elif line.startswith("🧭 Главное завтра:") and caution:
            out.append(f"🧭 Главное завтра: {hazard or limitation}.")
        elif line.startswith("🧭 Главное завтра: спокойный день") and issue:
            out.append("🧭 Главное завтра: общая оценка недоступна; ориентируйтесь на прогноз по районам.")
        elif line.startswith(("⚠️ Главный нюанс:", "⚠️ Нюанс:")) and caution:
            out.append("⚠️ Главный нюанс: условия различаются по районам; сверяйте прогноз перед поездкой.")
        elif line.startswith("🎯 Уверенность:") and issue:
            out.append(f"🎯 Уверенность: {issue}; проверьте обновления.")
        elif line.startswith("💬 Настрой на завтра:") and any(x in line.lower() for x in ("предсказуем", "без сюрпризов", "держится ровно")):
            out.append("💬 Настрой на завтра: держите планы гибкими и сверяйте прогноз по районам.")
        elif line.startswith("✅ План завтра:"):
            if "гроза" in caution:
                area = "в районах возможной грозы" if "гроза" in unconfirmed else "в районах грозы"
                out.append(f"✅ План завтра: {area} отложите выход на воду и открытые участки; при грозе укройтесь в здании. Перед поездкой — радар и местные предупреждения; учитывайте остальные ограничения по погоде и морю.")
            elif caution:
                out.append("✅ План завтра: уточните предупреждения по маршруту; в затронутых районах отложите рискованную активность.")
            else:
                if line.startswith("✅ План завтра: обычные дела и прогулки"):
                    out.append("✅ План завтра: перед выходом сверить местный прогноз и официальные предупреждения; учитывать ограничения по погоде и морю.")
                elif "сверить местный прогноз и официальные предупреждения" in line:
                    out.append(raw)
                else:
                    out.append(raw.rstrip(".") + "; перед выходом сверить местный прогноз и официальные предупреждения.")
        else:
            out.append(raw)
    # A compact formatter can omit a forecast warning not containing 'шторм'.
    # Preserve the original wording, not a synthetic all-island warning.
    def warning_key(value: str) -> str:
        return re.sub(r"^⚠️?\s*", "", _plain(value))
    suffix = " (актуальность не подтверждена)"
    def source_warning_key(value: str) -> str:
        return warning_key(value).removesuffix(suffix)
    uncertain_keys = {warning_key(line) for line in unconfirmed_warnings}
    out = [line + suffix if source_warning_key(line) in uncertain_keys and not line.endswith(suffix)
           else line for line in out]
    present = {source_warning_key(line) for line in out}
    missing = [line + suffix if warning_key(line) in uncertain_keys else line
               for line in warnings if warning_key(line) not in present]
    if limitation:
        note = "⚠️ " + limitation + ". Проверьте обновления; до уточнения отложите рискованную активность."
        if note not in out:
            missing.append(note)
    if missing:
        pos = next((i + 1 for i, line in enumerate(out) if _plain(line).startswith("✨ VayboMeter")), 1)
        out[pos:pos] = missing
    return "\n".join(out)
