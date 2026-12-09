"""E2-R1 pure event/presentation contract. Offline fixture preview only.

No collector, clock, publication, or production policy loader. Caller supplies
trusted fixture context; this module validates structure, not provider authenticity.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Context, Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
from hashlib import sha256
from html import escape
import json
import re
from typing import Any, Iterable

TYPES = frozenset("WEATHER_WARNING FORECAST_HAZARD MARINE_RESTRICTION FROST_RISK ROAD_ICE_RISK AIR_QUALITY DUST TEMPERATURE_CHANGE GEOMAG_CURRENT GEOMAG_PEAK GEOMAG_INCIDENT MARKET_MOVE MARKET_EXTREME MARKET_RECOVERY WEEKLY_DAY DATA_LIMITATION ROUTINE_FACT REGIONAL_ANOMALY".split())
SIGNIFICANCE = frozenset("SAFETY MATERIAL CONTEXT ROUTINE UNCLASSIFIED".split())
FACT_STATUS = frozenset("CONFIRMED QUALIFIED UNVERIFIED CONFLICT MISSING".split())
KINDS = frozenset("OFFICIAL_WARNING MODEL_FORECAST OBSERVATION REFERENCE_RATE MARKET_QUOTE MARKET_SERIES DERIVED_COMPARISON AVAILABILITY".split())
FRESHNESS = frozenset("FRESH LAST_EFFECTIVE STALE UNKNOWN INVALID".split())
COVERAGE = frozenset("COMPLETE PARTIAL UNKNOWN CONFLICT".split())
SAFETY_TYPES = frozenset("WEATHER_WARNING FORECAST_HAZARD MARINE_RESTRICTION FROST_RISK ROAD_ICE_RISK".split())
MARKET_TYPES = frozenset("MARKET_MOVE MARKET_EXTREME MARKET_RECOVERY".split())
PRACTICAL = frozenset("PRICE_DIFFERENCE RECOVERY_ARITHMETIC EXTREMA_RANGE LIMITATION EXISTING_SAFETY_WARNING NONE".split())
WATCHLIST = ("BTC/USD", "ETH/USD", "GOLD", "EUR/USD", "EUR/GBP", "EUR/TRY", "EUR/ILS", "EUR/RUB", "USD/RUB")
TYPE_ORDER = ("WEATHER_WARNING", "FORECAST_HAZARD", "ROAD_ICE_RISK", "FROST_RISK", "MARINE_RESTRICTION", "AIR_QUALITY", "DUST", "TEMPERATURE_CHANGE", "GEOMAG_CURRENT", "GEOMAG_PEAK", "GEOMAG_INCIDENT", "MARKET_RECOVERY", "MARKET_MOVE", "MARKET_EXTREME", "WEEKLY_DAY", "REGIONAL_ANOMALY", "DATA_LIMITATION", "ROUTINE_FACT")
# Registered fixture sources only; labels deliberately do not authenticate live providers.
FIXTURE_PRODUCTS = frozenset({"synthetic-market-v1", "synthetic-weather-v1", "legacy-crypto", "legacy-gold", "legacy-eur", "legacy-cbr", "legacy-ecb", "edition-coverage"})
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+\-]{0,159}\Z")
UTC = timezone.utc
DECIMAL_CONTEXT = Context(prec=50, rounding=ROUND_HALF_EVEN)


class EvidenceError(ValueError):
    """Malformed or insufficient typed evidence."""


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise EvidenceError(reason)


def token(x: Any, reason: str = "invalid identifier") -> str:
    require(isinstance(x, str) and TOKEN.fullmatch(x) is not None, reason)
    return x


def number(x: Any, *, positive: bool = False) -> Decimal:
    # Floats are intentionally excluded in the typed interface: JSON fixture
    # loader uses parse_float=Decimal. Never infer numeric meaning from bool.
    require(isinstance(x, (str, int, Decimal)) and not isinstance(x, bool), "invalid decimal")
    require(len(str(x)) <= 100, "decimal resource bound")
    try:
        d = Decimal(x)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise EvidenceError("invalid decimal") from exc
    require(d.is_finite() and len(d.as_tuple().digits) <= 64 and -64 <= d.as_tuple().exponent <= 64, "nonfinite or excessive precision")
    require(not positive or d > 0, "nonpositive amount")
    return d


def stamp(x: Any) -> datetime:
    require(isinstance(x, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", x) is not None, "invalid timestamp")
    if not x.endswith("Z"):
        off = x[-6:]
        require(off != "-00:00" and int(off[1:3]) < 24 and int(off[4:6]) < 60, "invalid/unknown UTC offset")
    try:
        dt = datetime.fromisoformat(x.replace("Z", "+00:00"))
        require(dt.utcoffset() is not None, "timestamp lacks offset")
        return dt.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise EvidenceError("invalid timestamp") from exc


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def canon(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False, default=lambda v: str(v) if isinstance(v, Decimal) else _unsupported(v))


def _unsupported(x: Any) -> Any:
    raise TypeError(type(x).__name__)


def digest(x: Any) -> str:
    return sha256(canon(x).encode("utf-8")).hexdigest()


def fields(x: Any, mandatory: set[str], optional: set[str] = frozenset()) -> None:
    require(isinstance(x, dict) and mandatory <= x.keys() <= mandatory | optional, "invalid field set")


def enum(x: Any, choices: Iterable[str], reason: str) -> str:
    require(isinstance(x, str) and x in choices, reason)
    return x


@dataclass(frozen=True, init=False)
class Event:
    """Immutable canonical representation. ``data`` returns a detached copy."""
    _json: str

    def __init__(self, value: dict[str, Any]):
        fields(value, {"schema_version", "rule_id", "policy_version", "type", "subject", "significance", "fact_status", "evidence_kind", "value", "scope", "window", "source", "freshness", "coverage", "practical_code"}, {"comparison", "event_id", "percentile", "severity"})
        d = json.loads(canon(value))
        require(d["schema_version"] == "event-v1", "unsupported event schema")
        for k in ("rule_id", "policy_version", "subject"):
            token(d[k])
        t = enum(d["type"], TYPES, "unknown event type")
        sig = enum(d["significance"], SIGNIFICANCE, "unknown significance")
        fs = enum(d["fact_status"], FACT_STATUS, "unknown fact status")
        kind = enum(d["evidence_kind"], KINDS, "unknown evidence kind")
        v, scope, w, src, fr, cov = (d[k] for k in ("value", "scope", "window", "source", "freshness", "coverage"))
        fields(v, {"metric_id", "amount", "unit"}, {"direction", "fact_refs"})
        token(v["metric_id"]); token(v["unit"])
        if v["amount"] is not None:
            v["amount"] = str(number(v["amount"]))
        if "direction" in v:
            enum(v["direction"], ("UP", "DOWN", "UNCHANGED"), "unknown direction")
        if "fact_refs" in v:
            require(isinstance(v["fact_refs"], list), "invalid fact refs")
            v["fact_refs"] = sorted(set(token(x) for x in v["fact_refs"]))
        fields(scope, {"region", "location_ids"})
        require(scope["region"] == "cy" and isinstance(scope["location_ids"], list) and bool(scope["location_ids"]), "wrong scope")
        scope["location_ids"] = sorted(set(token(x) for x in scope["location_ids"]))
        if t in MARKET_TYPES:
            require(d["subject"] in WATCHLIST and scope["location_ids"] == ["global"], "invalid market scope")
        fields(w, {"kind", "start_utc", "end_utc", "target_date_local"})
        token(w["kind"])
        if w["target_date_local"] is not None:
            from datetime import date
            require(isinstance(w["target_date_local"], str), "invalid target date")
            try:
                require(date.fromisoformat(w["target_date_local"]).isoformat() == w["target_date_local"], "invalid target date")
            except ValueError as exc:
                raise EvidenceError("invalid target date") from exc
        if w["start_utc"] is not None:
            w["start_utc"] = iso(stamp(w["start_utc"]))
        if w["end_utc"] is not None:
            w["end_utc"] = iso(stamp(w["end_utc"]))
        if w["start_utc"] and w["end_utc"]:
            require(stamp(w["start_utc"]) <= stamp(w["end_utc"]), "reversed window")
        fields(src, {"provider", "product", "instrument", "observed_at", "effective_date", "retrieved_at", "evidence_refs"}, {"official_warning_status", "methodology"})
        require(src["provider"] == "fixture" and src["product"] in FIXTURE_PRODUCTS, "unregistered fixture source")
        token(src["instrument"])
        if "methodology" in src:
            token(src["methodology"])
        require(isinstance(src["evidence_refs"], list) and bool(src["evidence_refs"]), "missing source refs")
        src["evidence_refs"] = sorted(set(token(x) for x in src["evidence_refs"]))
        for k in ("observed_at", "retrieved_at"):
            if src[k] is not None:
                src[k] = iso(stamp(src[k]))
        if src["observed_at"] and src["retrieved_at"]:
            require(stamp(src["observed_at"]) <= stamp(src["retrieved_at"]), "observation after fetch")
        if src["effective_date"] is not None:
            from datetime import date
            try:
                require(isinstance(src["effective_date"], str) and date.fromisoformat(src["effective_date"]).isoformat() == src["effective_date"], "invalid effective date")
            except ValueError as exc:
                raise EvidenceError("invalid effective date") from exc
        fields(fr, {"status", "rule_id", "age_seconds", "reason"})
        fresh = enum(fr["status"], FRESHNESS, "invalid freshness")
        token(fr["rule_id"])
        if fr["age_seconds"] is not None:
            require(number(fr["age_seconds"]) >= 0, "negative age")
        if fr["reason"] is not None:
            token(fr["reason"])
        fields(cov, {"status", "valid_count", "expected_count", "scope", "missing_refs", "conflicting_refs"})
        coverage = enum(cov["status"], COVERAGE, "invalid coverage")
        token(cov["scope"])
        n, m = cov["valid_count"], cov["expected_count"]
        require(type(n) is int and type(m) is int and 0 <= n <= m and m > 0, "invalid coverage counts")
        for k in ("missing_refs", "conflicting_refs"):
            require(isinstance(cov[k], list), "invalid coverage refs")
            cov[k] = sorted(set(token(x) for x in cov[k]))
        require(coverage != "COMPLETE" or (n == m and not cov["missing_refs"] and not cov["conflicting_refs"]), "false complete coverage")
        enum(d["practical_code"], PRACTICAL, "unknown practical code")
        if sig == "SAFETY":
            require(t in SAFETY_TYPES and src["product"] == "synthetic-weather-v1" and kind in ("OFFICIAL_WARNING", "MODEL_FORECAST", "OBSERVATION") and d["practical_code"] == "EXISTING_SAFETY_WARNING", "unregistered safety event")
            require(kind != "OFFICIAL_WARNING" or src.get("official_warning_status") in {"ACTIVE", "QUALIFIED"}, "unverified official warning")
            require(fs in {"CONFIRMED", "QUALIFIED"}, "unbound safety warning")
            require(fresh in {"FRESH", "LAST_EFFECTIVE"} or fs == "QUALIFIED", "unqualified stale safety warning")
        if sig == "MATERIAL":
            require(t in MARKET_TYPES and src["product"] == "synthetic-market-v1" and fs == "CONFIRMED" and fresh in ("FRESH", "LAST_EFFECTIVE") and coverage == "COMPLETE" and v["amount"] is not None and w["start_utc"] and w["end_utc"] and (src["observed_at"] or src["effective_date"]) and src["retrieved_at"], "material claim lacks evidence")
            require(d["policy_version"].startswith("fixture-") and "percentile" in d, "nonfixture or uncalibrated policy forbidden")
        if t in MARKET_TYPES:
            require(src["product"] == "synthetic-market-v1" and "methodology" in src, "unsupported market event source")
            require(v["amount"] is not None and w["start_utc"] is not None and w["end_utc"] is not None and stamp(w["start_utc"]) < stamp(w["end_utc"]), "market event lacks interval/value")
        if t in ("MARKET_MOVE", "MARKET_RECOVERY"):
            c = d.get("comparison")
            common = {"kind", "status", "instrument_id", "methodology", "start_utc", "end_utc", "baseline_amount", "current_amount", "return_pct"}
            if t == "MARKET_MOVE":
                fields(c, common | {"delta", "baseline_ref", "baseline_effective_date", "previous_delivery_utc", "calendar_id", "nominal", "current_raw_amount", "baseline_raw_amount"})
                require(c["kind"] == w["kind"] and v["metric_id"] == "return_pct" and v["unit"] == "pct" and number(v["amount"]) == number(c["return_pct"]), "move value/window mismatch")
                require(c["baseline_amount"] is not None or (c["kind"] == "ROLLING_24H" and c["delta"] is None and c["baseline_ref"] is None and c["baseline_raw_amount"] is None), "unbound comparison baseline")
                nominal = number(c["nominal"],positive=True)
                current_raw = number(c["current_raw_amount"],positive=True)
                require(nominal == nominal.to_integral_value(), "invalid comparison nominal")
                with localcontext(DECIMAL_CONTEXT):
                    require(number(c["current_amount"],positive=True) == current_raw/nominal, "incorrect normalized amount")
                require(c["kind"] in {"ROLLING_24H","SESSION_CLOSE","REFERENCE_CHANGE","PREVIOUS_ISSUE","SESSION_TO_NOW","LOCAL_DAY_TO_NOW"}, "unknown comparison kind")
                change = number(c["return_pct"])
                require(v.get("direction") == ("UP" if change > 0 else "DOWN" if change < 0 else "UNCHANGED"), "incorrect quote direction")
                if c["baseline_amount"] is not None:
                    with localcontext(DECIMAL_CONTEXT):
                        b = number(c["baseline_raw_amount"],positive=True)
                        require(number(c["baseline_amount"],positive=True) == b/nominal and number(c["delta"]) == (current_raw-b)/nominal and change == ((current_raw-b)/b)*100, "inconsistent comparison arithmetic")
                    require(token(c["baseline_ref"]) in src["evidence_refs"], "baseline ref missing")
                if c["previous_delivery_utc"] is not None:
                    stamp(c["previous_delivery_utc"])
            else:
                fields(c, common | {"trough_amount", "trough_at_utc", "decline_pct", "from_low_pct", "recovered_pct", "recovery_state"})
                a,l,p = (number(c[k], positive=True) for k in ("baseline_amount","trough_amount","current_amount"))
                require(c["kind"] == "RECOVERY" and a > l and p > l and stamp(w["start_utc"]) < stamp(c["trough_at_utc"]) < stamp(w["end_utc"]), "invalid recovery chronology")
                require(c["recovery_state"] == ("PARTIAL" if p < a else "FULL" if p == a else "ABOVE"), "invalid recovery label")
                require(number(c["decline_pct"]) < 0 and number(c["from_low_pct"]) > 0 and number(c["recovered_pct"]) > 0 and number(v["amount"]) == number(c["recovered_pct"]), "invalid recovery measures")
                with localcontext(DECIMAL_CONTEXT):
                    require(number(c["decline_pct"]) == ((l-a)/a)*100 and number(c["from_low_pct"]) == ((p-l)/l)*100 and number(c["return_pct"]) == ((p-a)/a)*100 and number(c["recovered_pct"]) == (p-l)/(a-l)*100, "inconsistent recovery arithmetic")
            require(c["status"] == "COMPARABLE" and c["instrument_id"] == src["instrument"] and c["methodology"] == src["methodology"] and iso(stamp(c["start_utc"])) == w["start_utc"] and iso(stamp(c["end_utc"])) == w["end_utc"], "comparison provenance mismatch")
            number(c["current_amount"], positive=True)
            require(number(c["return_pct"]) > -100, "impossible market return")
        if t == "MARKET_EXTREME":
            c = d.get("comparison")
            if c is not None:
                fields(c, {"kind","status","instrument_id","methodology","start_utc","end_utc","anchor_amount","extreme_amount","return_pct","extreme_type","extreme_at_utc"})
                require(c["kind"] == "INTRADAY_HIGH_LOW" and c["status"] == "COMPARABLE" and c["instrument_id"] == src["instrument"] and c["methodology"] == src["methodology"], "extrema identity mismatch")
                require(iso(stamp(c["start_utc"])) == w["start_utc"] and iso(stamp(c["end_utc"])) == w["end_utc"] and cov["status"] == "COMPLETE", "extrema window/coverage mismatch")
                require(c["extreme_type"] in {"high","low"} and c["extreme_type"] == v["metric_id"] and number(c["extreme_amount"],positive=True) == number(v["amount"],positive=True), "extrema value mismatch")
                with localcontext(DECIMAL_CONTEXT):
                    require(number(c["return_pct"]) == ((number(c["extreme_amount"],positive=True)-number(c["anchor_amount"],positive=True))/number(c["anchor_amount"],positive=True))*100, "extrema arithmetic mismatch")
                if c["extreme_at_utc"] is not None:
                    require(stamp(w["start_utc"]) <= stamp(c["extreme_at_utc"]) <= stamp(w["end_utc"]), "extremum outside interval")
            elif sig == "MATERIAL":
                raise EvidenceError("unclassified extreme cannot be material")
        if "percentile" in d:
            require(Decimal(0) <= number(d["percentile"]) <= 100, "invalid percentile")
            require(t in MARKET_TYPES and sig in ("MATERIAL", "ROUTINE"), "ineligible percentile")
        if "severity" in d:
            # Severity is upstream context, not a shared weather/finance scale.
            token(d["severity"])
        eid = d.pop("event_id", None)
        actual = "ev:" + digest(d)
        require(eid is None or eid == actual, "incorrect event id")
        d["event_id"] = actual
        object.__setattr__(self, "_json", canon(d))

    @property
    def data(self) -> dict[str, Any]:
        return json.loads(self._json)

    @property
    def event_id(self) -> str:
        return self.data["event_id"]


@dataclass(frozen=True)
class EditionCoverage:
    expected: tuple[str, ...]
    comparable: tuple[str, ...]
    classified: tuple[str, ...]
    limited: tuple[str, ...]

    def __post_init__(self) -> None:
        require(self.expected == WATCHLIST, "wrong watchlist")
        for group in (self.comparable, self.classified, self.limited):
            require(len(set(group)) == len(group) and set(group) <= set(self.expected), "invalid edition coverage")
        require(set(self.classified) <= set(self.comparable), "classification without comparison")
        require(set(self.limited) == set(self.expected) - set(self.comparable), "inconsistent coverage")

    @property
    def complete(self) -> bool:
        return set(self.comparable) == set(self.expected)

    @property
    def fully_classified(self) -> bool:
        return self.complete and set(self.classified) == set(self.expected)


def rank(events: Iterable[Event]) -> tuple[Event, ...]:
    """Exact-ID dedup only. No comparing safety severity across domains."""
    unique = {e.event_id: e for e in events}
    def key(e: Event) -> tuple:
        d = e.data; sig = d["significance"]; typ = d["type"]
        if sig == "SAFETY":
            priority = 0
        elif typ == "DATA_LIMITATION" and d["source"]["product"] == "synthetic-weather-v1":
            priority = 1
        elif sig == "MATERIAL":
            priority = 2
        elif typ == "DATA_LIMITATION":
            priority = 3
        else:
            priority = 4
        pct = number(d["percentile"]).copy_negate() if "percentile" in d and sig == "MATERIAL" else Decimal(0)
        # Financial tie break uses fixed watchlist, then event type. Safety uses
        # nearest interval, not a fabricated common severity score.
        time = stamp(d["window"]["start_utc"]) if d["window"]["start_utc"] else datetime.max.replace(tzinfo=UTC)
        slot = WATCHLIST.index(d["subject"]) if d["subject"] in WATCHLIST else len(WATCHLIST)
        subkey = (slot, TYPE_ORDER.index(typ), time) if priority == 2 else (time, TYPE_ORDER.index(typ), slot)
        return (priority, pct, subkey, d["scope"]["region"], tuple(d["scope"]["location_ids"]), d["subject"], e.event_id)
    return tuple(sorted(unique.values(), key=key))


@dataclass(frozen=True)
class Presentation:
    state: str
    lead: str
    practical: str
    ordered_fact_refs: tuple[str, ...]
    warnings: tuple[str, ...]
    coverage_notes: tuple[str, ...]
    canonical_body_id: str


def select_state(events: Iterable[Event], coverage: EditionCoverage) -> str:
    ordered = rank(events)
    if any(e.data["significance"] in ("SAFETY", "MATERIAL") for e in ordered):
        return "EVENT"
    if not coverage.complete:
        return "LIMITED"
    if not coverage.fully_classified:
        return "NO_PROFILE"
    # Even full coverage is not permission if an adapter explicitly reports a limitation.
    return "LIMITED" if any(e.data["type"] == "DATA_LIMITATION" for e in ordered) else "ROUTINE"


def html_line(text: str) -> str:
    return escape(text, quote=False)
