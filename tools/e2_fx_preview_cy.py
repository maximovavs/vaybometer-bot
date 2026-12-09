#!/usr/bin/env python3
"""Local Cyprus FX preview. Reads only explicitly supplied offline fixture files.

This CLI never imports the existing FX publisher or provider modules, never
writes a cache/receipt, and never sends. Its output is NOT a production post.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from decimal import Decimal, localcontext
from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from event_first import (EditionCoverage, Event, EvidenceError, Presentation, WATCHLIST,
                         canon, html_line, rank, require, select_state, stamp)
from market_evidence import (CTX, CY_ZONE, FRESH, Comparison, LegacySnapshot,
                             MarketSnapshot, Quote, SlotResult, build_legacy_snapshot,
                             build_snapshot, decstr, inverse_pct, return_pct, seconds)

TITLE = "💱 Курсы валют | 1 EUR"
FOOTER = "#Кипр #КурсыВалют #Рынки"
DISCLAIMER = "Инфо-ориентир, не инвестрекомендация."
SYNTHETIC_NOTE = "OFFLINE PREVIEW · синтетические данные и тестовая политика, не текущие котировки."
LEGACY_NOTE = "OFFLINE PREVIEW · архивный/инъецированный legacy fixture, не текущие котировки."
LABEL = {"BTC/USD":"BTC", "ETH/USD":"ETH", "GOLD":"Золото", **{s:s for s in WATCHLIST[3:]}}


@dataclass(frozen=True)
class Preview:
    presentation: Presentation
    canonical_body: str
    delivery_text: str
    html: str


def _time(t: datetime) -> str:
    local = t.astimezone(CY_ZONE)
    offset = local.strftime("%z")
    hm = local.strftime("%H:%M:%S") if local.second or local.microsecond else local.strftime("%H:%M")
    if local.microsecond:
        hm += "." + f"{local.microsecond:06d}".rstrip("0")
    return f"{local:%d.%m.%Y} {hm} UTC{offset[:3]}:{offset[3:]}"


def _pct(value: Decimal, digits: int = 2) -> str:
    """Never render a nonzero movement as exact zero; use explicit sign."""
    with localcontext(CTX):
        q = Decimal(1).scaleb(-digits)
        rounded = value.copy_abs().quantize(q)
        sign = "−" if value < 0 else "+" if value > 0 else ""
        if rounded == 0 and value != 0:
            return f"{sign}< {q:f}%"
        return f"{sign}{rounded:.{digits}f}%"


def _recovered_pct(value: Decimal) -> str:
    rendered = _pct(value).lstrip("+")
    return rendered[:-4] + "%" if rendered.endswith(".00%") else rendered


def _amount(value: Decimal) -> str:
    text = decstr(value)
    a, dot, b = text.partition(".")
    sign = ""
    if a.startswith("-"):
        sign, a = "−", a[1:]
    return sign + f"{int(a):,}".replace(",", " ") + (dot + b if dot else "")


def _instrument(q: Quote) -> str:
    if q.slot != "GOLD":
        return q.slot + (" (справочный курс)" if q.instrument.kind == "reference" else "")
    if q.instrument.kind == "future":
        return "XAU/USD future " + str(q.instrument.contract)
    return "XAU/USD spot"


def _quoted(q: Quote, amount: Decimal | None = None) -> str:
    v = q.amount if amount is None else amount
    unit = " USD/тройская унция" if q.slot == "GOLD" else " " + q.instrument.quote
    return _amount(v) + unit


def _per_unit(q: Quote, p: Decimal) -> str:
    # The denominator is explicit even for reference rates with nominal >1.
    return _quoted(q,p) + (" за 1 " + q.instrument.base if q.slot != "GOLD" else "")


def _interval(kind: str, start: datetime, end: datetime, *, reference_date: str | None = None,
              previous_delivery: datetime | None = None) -> str:
    if kind == "ROLLING_24H":
        return "за 24 ч к " + _time(end)
    if kind == "REFERENCE_CHANGE":
        return "к предыдущему действовавшему курсу от " + str(reference_date)
    if kind == "SESSION_CLOSE":
        return "к закрытию " + _time(start) + "; котировка " + _time(end)
    if kind == "SESSION_TO_NOW":
        return "с начала сессии " + _time(start) + " к " + _time(end)
    if kind == "LOCAL_DAY_TO_NOW":
        return "с начала локального дня " + _time(start) + " к " + _time(end)
    if kind == "PREVIOUS_ISSUE":
        duration = seconds(start,end)
        # Display elapsed quote time separately from the publication timestamp.
        with localcontext(CTX):
            hours,rem = divmod(duration,Decimal(3600))
            minutes,sec = divmod(rem,Decimal(60))
        parts = ([decstr(hours)+" ч"] if hours else []) + ([decstr(minutes)+" мин"] if minutes else []) + ([decstr(sec)+" с"] if sec else [])
        return "к выпуску " + _time(previous_delivery) + "; интервал котировок " + " ".join(parts) + ", " + _time(start) + " → " + _time(end)
    raise EvidenceError("unregistered presentation interval")


def _comparison_interval(c: Comparison) -> str:
    return _interval(c.kind,c.start,c.end,reference_date=c.baseline.effective.date.isoformat() if c.baseline and c.baseline.effective else None,previous_delivery=c.previous_delivery)


def _freshness(r: SlotResult) -> str:
    f, q = r.freshness,r.quote
    if q is None:
        return "н/д" if f.status != "INVALID" else "н/д (evidence отклонён)"
    if f.reason == "future-effective":
        return "будущий курс; ещё не действует"
    if f.status == "LAST_EFFECTIVE":
        return "действующий по календарю fixture"
    if f.reason == "last-verified-close":
        return "последнее закрытие; сессия закрыта"
    if f.status == "FRESH":
        return "свежее по тестовому правилу"
    if f.status == "STALE":
        return "устарело; не используется для текущего события"
    return "актуальность не подтверждена"


def _body(snapshot: MarketSnapshot) -> str:
    lines = ["Подробные данные · источники: синтетические fixtures."]
    for r in snapshot.slots:
        q = r.quote
        if q is None:
            lines.append(f"{LABEL[r.slot]}: {_freshness(r)}.")
            continue
        label = _instrument(q)
        suffix = ""
        if q.instrument.kind == "reference":
            suffix = " за " + _amount(q.instrument.nominal) + " " + q.instrument.base
        stamp_label = ("дата действия " + (q.effective.date.isoformat() if q.effective else "н/д")) if q.instrument.kind == "reference" else "котировка " + (_time(q.observed) if q.observed else "время н/д")
        if q.effective and q.effective.start and q.effective.end:
            stamp_label += " (" + _time(q.effective.start) + " — " + _time(q.effective.end) + ", конец не включён)"
        retrieved = "тогда же" if q.retrieved is not None and q.retrieved == q.observed else _time(q.retrieved) if q.retrieved else "н/д"
        lines.append(f"{label}: {_quoted(q)}{suffix}; {_freshness(r)}; {stamp_label}; получено {retrieved}; {q.source.methodology}.")
        if not r.comparisons:
            lines.append("  Динамика: н/д (сопоставимость не подтверждена).")
        for c, k in zip(r.comparisons, r.classifications):
            interval = _comparison_interval(c)
            if c.baseline:
                if q.instrument.kind == "reference":
                    denom = _amount(q.instrument.nominal) + " " + q.instrument.base
                    with localcontext(CTX):
                        raw_delta = q.amount-c.baseline.amount
                    comparison = f"база {_quoted(q,c.baseline.amount)} за {denom}; Δ за {denom} {_amount(raw_delta)} {q.instrument.quote}"
                else:
                    base = _per_unit(q,c.baseline.per_unit)
                    comparison = f"база {base}; Δ за единицу {_amount(c.delta)} {q.instrument.quote}"
            else:
                comparison = "изменение сообщено тестовым источником; исходная цена не передана"
            qualification = " · значимость не откалибрована" if k.significance == "UNCLASSIFIED" else " · тест: " + ("существенное" if k.significance == "MATERIAL" else "обычное")
            lines.append(f"  {_pct(c.pct)} {interval}: {comparison}{qualification}.")
            if q.slot.startswith("EUR/") and not q.slot.endswith("/RUB") and c.baseline:
                lines.append(f"  Обратная котировка {q.instrument.quote}/EUR: {_pct(inverse_pct(c.baseline.per_unit,q.per_unit))} (тот же интервал).")
        for s in r.series:
            label = "Максимум/минимум в проверенном интервале" if s.complete else "Максимум/минимум среди доступных баров (не всего интервала)"
            lines.append(f"  {label} {_time(s.start)} — {_time(s.end)}: {_quoted(q,s.high)} / {_quoted(q,s.low)}; бары {len(s.bars)}/{s.expected}.")
            if s.extreme_classes:
                c = next(c for c in r.comparisons if c.kind == s.kind)
                for name, val, k in zip(("максимум","минимум"),(s.high,s.low),s.extreme_classes):
                    state = "значимость не откалибрована" if k.significance == "UNCLASSIFIED" else "тест: " + ("существенное" if k.significance == "MATERIAL" else "обычное")
                    lines.append(f"  {name} к исходной цене: {_pct(return_pct(c.baseline.per_unit,val))}; {state}.")
            if s.recovery:
                rec = s.recovery
                lines.append(f"  Исходная {_quoted(q,rec.anchor)}; минимум {_quoted(q,rec.low)} ({_time(rec.trough_at)}), последняя {_quoted(q,rec.current)} ({_time(s.end)}).")
                lines.append(f"  До минимума {_pct(rec.decline_pct)}; от минимума {_pct(rec.from_low_pct)}; к исходной {_pct(rec.to_anchor_pct)}; отыграно {_recovered_pct(rec.recovered_pct)} исходного снижения.")
        if r.issues:
            lines.append("  Ограничение: часть данных/сравнений отклонена или не подтверждена.")
    lines.append(f"Сопоставимое покрытие: {len(snapshot.coverage.comparable)}/{len(WATCHLIST)}; классифицировано: {len(snapshot.coverage.classified)}/{len(WATCHLIST)}.")
    lines.append("Расчёт выпуска: " + _time(snapshot.as_of) + ".")
    return "\n".join(lines)


def _market_lead(e: Event, snapshot: MarketSnapshot) -> tuple[str,str]:
    d = e.data; c = d["comparison"]
    r = next(r for r in snapshot.slots if r.slot == d["subject"])
    require(r.quote is not None, "no quote for lead")
    q = r.quote
    name = _instrument(q) if q.slot == "GOLD" else LABEL[q.slot]
    start,end = stamp(c["start_utc"]),stamp(c["end_utc"])
    if d["type"] == "MARKET_RECOVERY":
        state = c["recovery_state"]
        words = {"PARTIAL":"частично восстановился после снижения", "FULL":"вернулся к исходному уровню после снижения", "ABOVE":"выше исходного уровня после снижения"}[state]
        if q.slot not in ("BTC/USD","ETH/USD"):
            # Avoid grammatical claims about a currency as a person; use quote label.
            words = {"PARTIAL":"частичное восстановление после снижения", "FULL":"возврат к исходному уровню после снижения", "ABOVE":"выше исходного уровня после снижения"}[state]
        interval = _interval(d["window"]["kind"],start,end)
        lead = f"↘️ {name}: {words}; {_pct(Decimal(c['return_pct']),1)} от исходного уровня, {interval}."
        practical = (f"Минимум {_quoted(q,Decimal(c['trough_amount']))} в {_time(stamp(c['trough_at_utc']))}; затем {_quoted(q,Decimal(c['current_amount']))}. "
                     f"Отыграно {_recovered_pct(Decimal(c['recovered_pct']))} снижения, рост от минимума {_pct(Decimal(c['from_low_pct']))}.")
    elif d["type"] == "MARKET_EXTREME":
        series = next(s for s in r.series if s.kind == d["window"]["kind"])
        which = "максимум" if c["extreme_type"] == "high" else "минимум"
        interval = _interval(d["window"]["kind"],start,end)
        lead = f"📊 {name}: {which} {_quoted(q,Decimal(c['extreme_amount']))} ({_pct(Decimal(c['return_pct']),1)} к исходной цене), {interval}."
        practical = f"Диапазон проверенного интервала: {_quoted(q,series.low)} — {_quoted(q,series.high)}; последняя цена {_quoted(q)}. Это не утверждение о порядке экстремумов."
    else:
        val = Decimal(c["return_pct"])
        arrow = "📉" if val < 0 else "📈" if val > 0 else "📊"
        interval = _interval(c["kind"],start,end,reference_date=c["baseline_effective_date"],previous_delivery=stamp(c["previous_delivery_utc"]) if c["previous_delivery_utc"] else None)
        if q.effective:
            interval += "; курс от " + q.effective.date.isoformat()
        elif q.market_state == "CLOSED":
            interval += "; последнее закрытие"
        lead = f"{arrow} {name}: {_pct(val,1)} {interval}."
        if c["baseline_amount"] is None:
            practical = "Изменение сообщено тестовым источником; исходная цена не передана."
        else:
            baseline, now = Decimal(c["baseline_amount"]),Decimal(c["current_amount"])
            if q.instrument.kind == "reference":
                practical = f"Справочный курс за {_amount(q.instrument.nominal)} {q.instrument.base}: {_quoted(q,Decimal(c['baseline_raw_amount']))} → {_quoted(q,Decimal(c['current_raw_amount']))}; не фактическая цена обмена."
            elif q.slot.startswith("EUR/"):
                practical = f"За 1 EUR: {_quoted(q,baseline)} → {_quoted(q,now)}; обратная котировка {_pct(inverse_pct(baseline,now))}."
            else:
                practical = f"Цена: {_quoted(q,baseline)} → {_quoted(q,now)}."
    return lead, practical


def _finish(p: Presentation, body: str, note: str) -> Preview:
    # Canonical body is separate; delivery-only ordering does not feed a visual parser.
    parts = [TITLE,p.lead,p.practical,*p.warnings,*p.coverage_notes,"",body,"",DISCLAIMER,FOOTER]
    # Stable dedup within coverage/warning lines is performed upstream, never on facts.
    text = "\n".join(parts)
    html = "<b>" + html_line(TITLE) + "</b>\n" + "<b>" + html_line(p.lead) + "</b>\n" + html_line("\n".join(parts[2:]))
    # Current pure stage cannot authorize Telegram chunking. Return an explicit
    # failure if fixture presentation exceeds the allowed message size instead
    # of dropping facts. Note is placed outside the publication mock body.
    require(len((note+"\n\n"+text).encode("utf-16-le")) // 2 <= 4096, "preview exceeds single-message budget; no truncation")
    return Preview(p,body,note+"\n\n"+text,html_line(note)+"\n\n"+html)


def render(snapshot: MarketSnapshot) -> Preview:
    ordered = rank(snapshot.events)
    state = select_state(ordered,snapshot.coverage)
    material = [e for e in ordered if e.data["significance"] == "MATERIAL"]
    # Safety ordering is covered with independent typed fixtures; this adapter
    # intentionally cannot ingest or render weather/road/marine events.
    require(all(e.data["type"] in {"MARKET_MOVE","MARKET_EXTREME","MARKET_RECOVERY","DATA_LIMITATION"} for e in ordered), "non-FX event in FX adapter")
    if material:
        lead,practical = _market_lead(material[0],snapshot)
    elif state == "ROUTINE":
        lead = "📊 По отслеживаемым активам существенных движений за указанные интервалы не выявлено."
        practical = "Вывод только по полному сопоставимому набору и тестовым профилям; интервалы указаны ниже."
    elif state == "NO_PROFILE":
        lead = "📊 Курсы и изменения; значимость движений не откалибрована."
        practical = "Ни рост, ни падение не классифицируются без подходящего профиля."
    else:
        lead = "⚠️ Актуальная динамика по полному набору активов не подтверждена."
        practical = "Доступные значения и сопоставимые изменения приведены отдельно; пропуски не означают стабильность."
    notes = ()
    if not snapshot.coverage.complete:
        notes = ("Ограниченное покрытие: " + ", ".join(LABEL[s] for s in snapshot.coverage.limited) + "; вывод по рынку в целом невозможен.",)
    if set(snapshot.coverage.classified) != set(snapshot.coverage.comparable):
        notes += ("Для части сравнений отсутствует подходящий тестовый профиль.",)
    p = Presentation(state,lead,practical,tuple(e.event_id for e in ordered),(),notes,snapshot.canonical_body_id)
    return _finish(p,_body(snapshot),SYNTHETIC_NOTE)


def render_legacy(snapshot: LegacySnapshot) -> Preview:
    lines = ["Подробные данные (legacy fixture; значения источников, не проверенные текущие котировки):"]
    for f in snapshot.facts:
        name = LABEL[f.slot]
        if f.amount is None:
            lines.append(f"{name}: н/д; динамика н/д.")
            continue
        if f.slot == "GOLD":
            lines.append(f"Золото: {_amount(f.amount)} (legacy значение{'; symbol '+f.symbol if f.symbol else ''}); инструмент/единица и время не подтверждены; динамика н/д.")
        elif f.slot.endswith("/RUB"):
            label = f"{name}: {_amount(f.amount)} RUB"
            label += " за " + _amount(f.nominal) + " единиц" if f.nominal else " (номинал не подтверждён)"
            d = f.date_label.isoformat() if f.date_label else "н/д"
            reason = "будущий курс по дате источника; не текущий" if f.reason == "future-effective" else "дата/интервал действия и актуальность не подтверждены" if f.reason == "legacy-normalized-date-unverified" else "актуальность не подтверждена"
            date_name = "дата legacy поля" if f.reason == "legacy-normalized-date-unverified" else "дата источника"
            lines.append(f"{label}; {date_name} {d}; {reason}.")
        else:
            d = " · дата источника " + f.date_label.isoformat() if f.date_label else ""
            reason = "будущий справочный курс; не текущий" if f.reason == "future-effective" else "время/актуальность котировки не подтверждены"
            unit = " USD" if f.slot in ("BTC/USD", "ETH/USD") else " " + f.slot.split("/")[1] + " за 1 EUR"
            lines.append(f"{name}: {_amount(f.amount)}{unit}{d}; {reason}.")
        if f.reported_pct is not None:
            lines.append(f"  Источник сообщает {_pct(f.reported_pct)} за 24 ч; время котировки не подтверждено.")
        else:
            lines.append("  Динамика: н/д для подтверждённого сравнения.")
        if f.previous_amount is not None:
            date_conflict = "; порядок дат противоречив" if f.date_label and f.previous_date and f.previous_date >= f.date_label else ""
            lines.append(f"  Значение из поля Previous/кэша: {_amount(f.previous_amount)}; дата {f.previous_date.isoformat() if f.previous_date else 'н/д'}{date_conflict}; сопоставимость не доказана.")
        if f.reported_delta is not None:
            lines.append(f"  Сообщённая абсолютная дельта: {_amount(f.reported_delta)}; период не подтверждён.")
        lines.append("  Источник: " + f.source + ".")
    p = Presentation("LIMITED","⚠️ Доступны только неподтверждённые или отсутствующие текущие котировки.","Актуальная сопоставимая динамика недоступна; старые значения не считаются сегодняшними.",(),(),("Подтверждённое сопоставимое покрытие: 0/9; вывод о стабильности рынка невозможен.",),snapshot.canonical_body_id)
    return _finish(p,"\n".join(lines),LEGACY_NOTE)


def preview(raw: Any) -> Preview:
    require(isinstance(raw,dict), "invalid snapshot")
    if raw.get("schema_version") == "legacy-market-v1":
        return render_legacy(build_legacy_snapshot(raw))
    return render(build_snapshot(raw))


def read_json(path: Path) -> Any:
    def pairs(items):
        out = {}
        for k,v in items:
            require(k not in out, "duplicate JSON key")
            out[k] = v
        return out
    def bad_constant(_):
        raise EvidenceError("nonfinite JSON value")
    return json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal, parse_constant=bad_constant, object_pairs_hook=pairs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline fixture preview only")
    parser.add_argument("--fixture", type=Path, default=ROOT/"tools/fixtures/e2_fx_synthetic_cy.json")
    parser.add_argument("--case", required=True)
    parser.add_argument("--html", action="store_true")
    args = parser.parse_args(argv)
    try:
        fixture = read_json(args.fixture)
        require(isinstance(fixture,dict) and fixture.get("schema_version") == "e2-fixtures-v1" and isinstance(fixture.get("cases"),list), "unsupported fixture suite")
        cases = [c for c in fixture["cases"] if isinstance(c,dict) and c.get("id") == args.case]
        require(len(cases) == 1, "case unavailable/ambiguous")
        result = preview(cases[0]["input"])
        print(result.html if args.html else result.delivery_text)
        return 0
    except (EvidenceError, ValueError, TypeError, KeyError, OSError, ArithmeticError, OverflowError):
        # Do not echo raw provider/fixture content or exception details to stdout.
        print("STOP: fixture/evidence rejected; no market claim or publication.",file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
