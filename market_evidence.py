"""Pure Cyprus market evidence and fixture-only comparison engine for E2-R1.

No network, clock, persistence or runtime provider authentication. Synthetic input
is explicitly trusted only as a test vector; legacy fixture input stays qualified.
The comparison engine is intentionally not wired to the production publisher.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from event_first import (
    DECIMAL_CONTEXT, EditionCoverage, EvidenceError, Event, WATCHLIST, canon, digest, enum,
    fields, iso, number, rank, require, stamp, token,
)

CY_ZONE = ZoneInfo("Asia/Nicosia")
D0, D100 = Decimal(0), Decimal(100)
CTX = DECIMAL_CONTEXT
WINDOWS = frozenset({"ROLLING_24H", "SESSION_CLOSE", "REFERENCE_CHANGE", "PREVIOUS_ISSUE", "SESSION_TO_NOW", "LOCAL_DAY_TO_NOW"})
SERIES_WINDOWS = frozenset({"ROLLING_24H", "SESSION_TO_NOW", "LOCAL_DAY_TO_NOW"})
FRESH = frozenset({"FRESH", "LAST_EFFECTIVE"})
SLOT_KINDS = {slot: ({"aggregate"} if slot in ("BTC/USD", "ETH/USD") else {"spot", "future"} if slot == "GOLD" else {"reference"} if slot.endswith("/RUB") else {"spot", "reference"}) for slot in WATCHLIST}


# Registered *synthetic* methods. Alternate methods exist only as negative
# comparison controls, not new providers. Reference and market prices differ.
METHODS = {
    "aggregate": {"fixture-crypto", "fixture-crypto-alt"},
    "spot": {"fixture-gold-spot", "fixture-fx-spot", "fixture-fx-alt"},
    "future": {"fixture-gold-future"},
    "reference": {"fixture-cbr", "fixture-ecb"},
}


def decstr(value: Decimal) -> str:
    if value == 0:
        return "0"
    s = format(value, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def day(x: Any) -> date:
    require(isinstance(x, str), "invalid date")
    try:
        d = date.fromisoformat(x)
    except ValueError as exc:
        raise EvidenceError("invalid date") from exc
    require(d.isoformat() == x, "invalid date")
    return d


def zone(x: Any) -> ZoneInfo:
    require(isinstance(x, str) and x in {"Asia/Nicosia", "UTC", "Europe/Moscow", "Europe/Frankfurt", "America/New_York", "Europe/London"}, "unsupported fixture timezone")
    try:
        return ZoneInfo(x)
    except ZoneInfoNotFoundError as exc:
        raise EvidenceError("timezone unavailable") from exc


def seconds(start: datetime, end: datetime) -> Decimal:
    td = end - start
    with localcontext(CTX):
        return Decimal(td.days * 86400 + td.seconds) + Decimal(td.microseconds) / Decimal(1000000)


def return_pct(p0: Any, p1: Any) -> Decimal:
    with localcontext(CTX):
        a, b = number(p0, positive=True), number(p1, positive=True)
        return ((b - a) / a) * D100


def inverse_pct(p0: Any, p1: Any) -> Decimal:
    """Change in the inverse quote, NOT minus the direct return."""
    return return_pct(p1, p0)


@dataclass(frozen=True)
class Instrument:
    slot: str
    base: str
    quote: str
    kind: str
    unit: str
    nominal: Decimal
    contract: str | None

    @property
    def identity(self) -> str:
        return f"{self.base}/{self.quote}:{self.kind}:{self.unit}:{decstr(self.nominal)}" + (f":{self.contract}" if self.contract else "")

    @classmethod
    def parse(cls, raw: Any) -> Instrument:
        fields(raw, {"slot", "base", "quote", "kind", "unit", "nominal", "contract"})
        slot = enum(raw["slot"], WATCHLIST, "unknown watchlist slot")
        kind = enum(raw["kind"], SLOT_KINDS[slot], "wrong instrument kind")
        base, quote = ("XAU", "USD") if slot == "GOLD" else slot.split("/")
        require(raw["base"] == base and raw["quote"] == quote, "wrong quote orientation")
        unit = "troy_oz" if slot == "GOLD" else "base_unit"
        require(raw["unit"] == unit, "wrong instrument unit")
        nominal = number(raw["nominal"], positive=True)
        require(nominal == nominal.to_integral_value(), "invalid nominal")
        require(kind == "reference" or nominal == 1, "unexpected nominal")
        contract = raw["contract"]
        if kind == "future":
            token(contract, "missing future contract")
            require(contract.startswith("GC-") and len(contract) > 3, "unknown gold contract")
        else:
            require(contract is None, "unexpected contract")
        return cls(slot, base, quote, kind, unit, nominal, contract)


@dataclass(frozen=True)
class Source:
    methodology: str
    ref: str

    @classmethod
    def parse(cls, raw: Any) -> Source:
        fields(raw, {"provider", "product", "methodology", "ref"})
        require(raw["provider"] == "fixture" and raw["product"] == "synthetic-market-v1", "untrusted/unsupported source")
        return cls(token(raw["methodology"]), token(raw["ref"]))


@dataclass(frozen=True)
class Effective:
    date: date
    timezone: str
    start: datetime | None
    end: datetime | None
    calendar_id: str | None
    ref: str | None

    @classmethod
    def parse(cls, raw: Any) -> Effective:
        fields(raw, {"date", "timezone", "start_utc", "end_utc", "calendar_id", "ref"})
        d, z = day(raw["date"]), zone(raw["timezone"])
        if raw["start_utc"] is None and raw["end_utc"] is None:
            require(raw["calendar_id"] is None and raw["ref"] is None, "unverified calendar")
            return cls(d, raw["timezone"], None, None, None, None)
        start, end = stamp(raw["start_utc"]), stamp(raw["end_utc"])
        require(start < end and start.astimezone(z).date() == d, "wrong effective interval")
        return cls(d, raw["timezone"], start, end, token(raw["calendar_id"]), token(raw["ref"]))


@dataclass(frozen=True)
class Session:
    calendar_id: str
    timezone: str
    prior_close: datetime
    open: datetime
    close: datetime
    next_open: datetime
    ref: str

    @classmethod
    def parse(cls, raw: Any) -> Session:
        fields(raw, {"calendar_id", "timezone", "prior_close_utc", "open_utc", "close_utc", "next_open_utc", "ref"})
        zone(raw["timezone"])
        p, o, c, n = (stamp(raw[k]) for k in ("prior_close_utc", "open_utc", "close_utc", "next_open_utc"))
        require(p <= o < c <= n, "invalid session calendar")
        return cls(token(raw["calendar_id"]), raw["timezone"], p, o, c, n, token(raw["ref"]))


@dataclass(frozen=True)
class Quote:
    instrument: Instrument
    source: Source
    amount: Decimal
    observed: datetime | None
    retrieved: datetime | None
    market_state: str
    effective: Effective | None
    session: Session | None

    @property
    def slot(self) -> str:
        return self.instrument.slot

    @property
    def per_unit(self) -> Decimal:
        with localcontext(CTX):
            return self.amount / self.instrument.nominal

    @property
    def point_time(self) -> datetime | None:
        return (self.effective.start if self.effective else None) if self.instrument.kind == "reference" else self.observed

    @property
    def identity(self) -> tuple:
        return (self.instrument.identity, self.source.methodology)

    @property
    def refs(self) -> tuple[str, ...]:
        return tuple(sorted({self.source.ref} | ({self.effective.ref} if self.effective and self.effective.ref else set()) | ({self.session.ref} if self.session else set())))

    @classmethod
    def parse(cls, raw: Any, *, as_of: datetime) -> Quote:
        fields(raw, {"instrument", "source", "amount", "observed_at_utc", "retrieved_at_utc", "market_state", "effective", "session"})
        i = Instrument.parse(raw["instrument"]); s = Source.parse(raw["source"])
        require(s.methodology in METHODS[i.kind], "unregistered fixture methodology")
        if i.slot == "GOLD" and i.kind == "spot":
            require(s.methodology == "fixture-gold-spot", "wrong gold methodology")
        if i.kind == "spot" and i.slot != "GOLD":
            require(s.methodology in {"fixture-fx-spot", "fixture-fx-alt"}, "wrong FX methodology")
        if i.kind == "reference":
            require(s.methodology == ("fixture-cbr" if i.slot.endswith("/RUB") else "fixture-ecb"), "wrong reference methodology")
        p = number(raw["amount"], positive=True)
        obs = stamp(raw["observed_at_utc"]) if raw["observed_at_utc"] is not None else None
        ret = stamp(raw["retrieved_at_utc"]) if raw["retrieved_at_utc"] is not None else None
        require(ret is None or ret <= as_of, "future retrieval")
        require(obs is None or (obs <= as_of and (ret is None or obs <= ret)), "future or post-fetch observation")
        state = enum(raw["market_state"], {"OPEN", "CLOSED", "UNKNOWN"}, "invalid market state")
        effective = Effective.parse(raw["effective"]) if raw["effective"] is not None else None
        session = Session.parse(raw["session"]) if raw["session"] is not None else None
        if i.kind == "reference":
            require(session is None and state == "UNKNOWN", "reference/market mismatch")
        else:
            require(effective is None, "market/reference mismatch")
            if i.kind == "aggregate":
                require(session is None and state != "CLOSED", "invalid crypto session")
            elif session and obs:
                require(session.open <= obs <= session.close, "observation outside session")
        return cls(i, s, p, obs, ret, state, effective, session)


@dataclass(frozen=True)
class FreshnessRule:
    rule_id: str
    instrument_id: str
    methodology: str
    max_age_seconds: Decimal

    @classmethod
    def parse(cls, raw: Any) -> FreshnessRule:
        fields(raw, {"rule_id", "instrument_id", "methodology", "max_age_seconds", "mode"})
        require(raw["mode"] == "TEST_ONLY" and isinstance(raw["rule_id"], str) and raw["rule_id"].startswith("fixture-"), "not fixture freshness policy")
        age = number(raw["max_age_seconds"], positive=True)
        return cls(token(raw["rule_id"]), token(raw["instrument_id"]), token(raw["methodology"]), age)


@dataclass(frozen=True)
class FreshnessResult:
    status: str
    rule_id: str
    age_seconds: Decimal | None
    reason: str | None


def freshness(q: Quote, as_of: datetime, rules: tuple[FreshnessRule, ...]) -> FreshnessResult:
    matches = [r for r in rules if (r.instrument_id, r.methodology) == q.identity]
    r = matches[0] if len(matches) == 1 else None
    rid = r.rule_id if r else "fixture-no-rule"
    age = seconds(q.observed, as_of) if q.observed else None
    def result(status: str, reason: str | None = None) -> FreshnessResult:
        return FreshnessResult(status, rid, age, reason)
    if q.instrument.kind == "reference" and q.effective is None:
        return result("UNKNOWN", "reference-date-unverified")
    if q.effective:
        e = q.effective
        # A future reference rate can be shown only as future, never current.
        if e.date > as_of.astimezone(zone(e.timezone)).date() or (e.start and e.start > as_of):
            return result("UNKNOWN", "future-effective")
        if e.end and e.end <= as_of:
            return result("STALE", "effective-interval-ended")
        if not e.start or not e.end or q.retrieved is None or r is None:
            return result("UNKNOWN", "effective-interval-unverified")
        return result("LAST_EFFECTIVE")
    if q.observed is None or q.retrieved is None:
        return result("UNKNOWN", "quote-time-unverified")
    if r is None:
        return result("UNKNOWN", "freshness-policy-unavailable")
    if q.market_state == "UNKNOWN":
        return result("UNKNOWN", "market-state-unverified")
    if q.instrument.kind != "aggregate":
        if not q.session:
            return result("UNKNOWN", "session-unverified")
        s = q.session
        if q.market_state == "CLOSED":
            if s.close <= as_of < s.next_open and q.observed == s.close:
                return result("FRESH", "last-verified-close")
            return result("STALE" if as_of >= s.next_open else "UNKNOWN", "closed-session-mismatch")
        if not s.open <= as_of < s.close:
            return result("UNKNOWN", "open-session-mismatch")
    if age is None or age > r.max_age_seconds:
        return result("STALE", "quote-age-exceeded")
    return result("FRESH")


@dataclass(frozen=True)
class Comparison:
    kind: str
    start: datetime
    end: datetime
    baseline: Quote | None
    pct: Decimal
    delta: Decimal | None
    refs: tuple[str, ...]
    calendar_id: str | None
    previous_delivery: datetime | None = None

    @property
    def duration(self) -> Decimal:
        return seconds(self.start, self.end)


def _previous_issue(raw: Any, baseline_raw: Any, baseline: Quote, current: Quote, as_of: datetime, rules: tuple[FreshnessRule, ...]) -> tuple[datetime, str]:
    fields(raw, {"region", "environment", "message_id", "snapshot_as_of_utc", "delivered_at_utc", "quote_sha256", "ref"})
    require(raw["region"] == "cy" and raw["environment"] == "SYNTHETIC_PRODUCTION_RECEIPT" and type(raw["message_id"]) is int and raw["message_id"] > 0, "previous issue authority unavailable")
    require(raw["quote_sha256"] == digest(baseline_raw), "previous snapshot identity mismatch")
    snap, sent = stamp(raw["snapshot_as_of_utc"]), stamp(raw["delivered_at_utc"])
    require(baseline.retrieved is not None and baseline.retrieved <= snap <= sent < as_of, "previous snapshot timing invalid")
    require(baseline.point_time is not None and baseline.point_time <= snap, "future previous quote")
    require(freshness(baseline, snap, rules).status in FRESH, "previous issue quote not eligible")
    require(current.retrieved is not None and current.retrieved > sent and current.point_time is not None and current.point_time > sent, "no new observation since issue")
    return sent, token(raw["ref"])


def compare(q: Quote, f: FreshnessResult, raw: Any, *, as_of: datetime, rules: tuple[FreshnessRule, ...]) -> Comparison:
    fields(raw, {"slot", "kind", "start_utc", "end_utc", "baseline"}, {"provider_return", "previous_issue"})
    require(raw["slot"] == q.slot and f.status in FRESH, "current quote not fresh/comparable")
    kind = enum(raw["kind"], WINDOWS, "unsupported comparison window")
    start, end = stamp(raw["start_utc"]), stamp(raw["end_utc"])
    require(start < end <= as_of and end == q.point_time, "comparison endpoint mismatch")
    prior = Quote.parse(raw["baseline"], as_of=as_of) if raw["baseline"] is not None else None
    refs = set(q.refs)
    calendar_id = None
    delivery = None
    if prior:
        require(prior.identity == q.identity and prior.point_time == start and prior.retrieved is not None and prior.source.ref != q.source.ref, "baseline identity/time mismatch")
        refs.update(prior.refs)
    if kind == "ROLLING_24H":
        require(q.instrument.kind != "reference" and end - start == timedelta(hours=24), "not rolling 24h")
    elif kind == "REFERENCE_CHANGE":
        require(prior is not None and q.effective is not None and prior.effective is not None, "reference baseline missing")
        e, p = q.effective, prior.effective
        require(p.start is not None and p.end == e.start and p.date < e.date and p.calendar_id == e.calendar_id and p.timezone == e.timezone and e.calendar_id is not None, "reference dates/nominal/calendar not comparable")
        calendar_id = e.calendar_id
    elif kind in ("SESSION_CLOSE", "SESSION_TO_NOW"):
        require(prior is not None and q.session is not None and q.instrument.kind != "reference", "session baseline missing")
        s = q.session
        require(s.open <= end <= s.close and prior.session is not None and prior.session.calendar_id == s.calendar_id and prior.session.timezone == s.timezone, "session endpoint/calendar mismatch")
        if kind == "SESSION_CLOSE":
            require(start == s.prior_close and prior.session.close == start and prior.session.next_open == s.open, "prior close not verified")
        else:
            require(start == s.open and prior.session == s, "session open not verified")
        calendar_id = s.calendar_id
    elif kind == "LOCAL_DAY_TO_NOW":
        local = end.astimezone(CY_ZONE)
        require(prior is not None and q.instrument.kind != "reference" and start == local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(start.tzinfo), "not local-day anchor")
        calendar_id = "Asia/Nicosia"
    elif kind == "PREVIOUS_ISSUE":
        require(prior is not None and "previous_issue" in raw, "previous issue unavailable")
        delivery, ref = _previous_issue(raw["previous_issue"], raw["baseline"], prior, q, as_of, rules)
        refs.add(ref)
        if q.effective:
            require(prior.effective is not None and prior.effective.calendar_id == q.effective.calendar_id and prior.effective.timezone == q.effective.timezone and prior.effective.start is not None and prior.effective.end is not None, "previous reference calendar unverified")
            calendar_id = q.effective.calendar_id
    require(kind == "PREVIOUS_ISSUE" or "previous_issue" not in raw, "wrong previous-issue context")
    if prior is not None:
        require("provider_return" not in raw, "ambiguous comparison sources")
        with localcontext(CTX):
            pct = return_pct(prior.amount, q.amount)
            delta = (q.amount - prior.amount) / q.instrument.nominal
    else:
        require(kind == "ROLLING_24H" and q.instrument.kind == "aggregate" and "provider_return" in raw, "comparison anchor unavailable")
        r = raw["provider_return"]
        fields(r, {"pct", "start_utc", "end_utc", "methodology", "ref"})
        require(stamp(r["start_utc"]) == start and stamp(r["end_utc"]) == end and r["methodology"] == q.source.methodology, "provider return window/source mismatch")
        pct = number(r["pct"]); require(pct > -100, "impossible return")
        refs.add(token(r["ref"])); delta = None
    return Comparison(kind, start, end, prior, pct, delta, tuple(sorted(refs)), calendar_id, delivery)


@dataclass(frozen=True)
class Profile:
    profile_id: str
    status: str
    instrument_id: str
    methodology: str
    window_kind: str
    duration_seconds: Decimal
    calendar_id: str | None
    freshness_rule_id: str
    calibration_start: datetime
    calibration_end: datetime
    n_valid: int
    min_samples: int
    coverage_min: Decimal
    sample_coverage: Decimal
    samples_abs: tuple[Decimal, ...]
    abs_floor: Decimal
    percentile_cutoff: Decimal
    revision: str

    @classmethod
    def parse(cls, raw: Any) -> Profile:
        fields(raw, {"schema_version", "mode", "profile_id", "status", "instrument_id", "methodology", "window_kind", "duration_seconds", "calendar_id", "freshness_rule_id", "calibration_start_utc", "calibration_end_utc", "n_valid", "min_samples", "coverage_min", "sample_coverage", "samples_abs", "abs_floor", "percentile_cutoff", "revision"})
        require(raw["schema_version"] == "fixture-profile-v1" and raw["mode"] == "TEST_ONLY" and isinstance(raw["profile_id"], str) and raw["profile_id"].startswith("fixture-"), "production profile forbidden")
        status = enum(raw["status"], {"RESEARCH", "APPROVED", "DISABLED"}, "unknown profile status")
        w = enum(raw["window_kind"], WINDOWS | {"RECOVERY", "INTRADAY_HIGH_LOW"}, "invalid profile window")
        duration = number(raw["duration_seconds"], positive=True)
        cal = token(raw["calendar_id"]) if raw["calendar_id"] is not None else None
        start, end = stamp(raw["calibration_start_utc"]), stamp(raw["calibration_end_utc"])
        require(start < end, "invalid calibration interval")
        n, m = raw["n_valid"], raw["min_samples"]
        require(type(n) is int and type(m) is int and n >= 0 and m > 0 and isinstance(raw["samples_abs"], list) and n == len(raw["samples_abs"]) <= 10000, "invalid sample size")
        samples = tuple(sorted(number(x) for x in raw["samples_abs"]))
        require(all(x >= 0 for x in samples), "negative calibration magnitude")
        cov, actual_cov = number(raw["coverage_min"]), number(raw["sample_coverage"])
        floor, cutoff = number(raw["abs_floor"]), number(raw["percentile_cutoff"])
        require(0 < cov <= 1 and 0 <= actual_cov <= 1 and floor > 0 and 0 < cutoff <= 100, "invalid profile parameters")
        return cls(token(raw["profile_id"]), status, token(raw["instrument_id"]), token(raw["methodology"]), w, duration, cal, token(raw["freshness_rule_id"]), start, end, n, m, cov, actual_cov, samples, floor, cutoff, token(raw["revision"]))


@dataclass(frozen=True)
class Classification:
    significance: str
    percentile: Decimal | None
    policy_version: str


def classify(q: Quote, f: FreshnessResult, *, kind: str, start: datetime, end: datetime, calendar_id: str | None, pct: Decimal, profiles: tuple[Profile, ...]) -> Classification:
    matches = [p for p in profiles if (p.instrument_id, p.methodology, p.window_kind, p.duration_seconds, p.calendar_id, p.freshness_rule_id) == (q.instrument.identity, q.source.methodology, kind, seconds(start, end), calendar_id, f.rule_id)]
    unknown = Classification("UNCLASSIFIED", None, "fixture-no-profile")
    if f.status not in FRESH or len(matches) != 1:
        return unknown
    p = matches[0]
    if p.status != "APPROVED" or p.n_valid < p.min_samples or p.sample_coverage < p.coverage_min or p.calibration_end > start:
        return unknown
    with localcontext(CTX):
        mag = abs(pct)
        percentile = Decimal(sum(x <= mag for x in p.samples_abs)) * D100 / p.n_valid
        material = mag >= p.abs_floor and percentile >= p.percentile_cutoff
    return Classification("MATERIAL" if material else "ROUTINE", percentile, p.profile_id + ":" + p.revision)


@dataclass(frozen=True)
class Bar:
    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    low_at: datetime | None
    high_at: datetime | None
    ref: str

    @classmethod
    def parse(cls, raw: Any) -> Bar:
        fields(raw, {"start_utc", "end_utc", "open", "high", "low", "close", "low_at_utc", "high_at_utc", "ref"})
        start, end = stamp(raw["start_utc"]), stamp(raw["end_utc"])
        o, h, l, c = (number(raw[k], positive=True) for k in ("open", "high", "low", "close"))
        la = stamp(raw["low_at_utc"]) if raw["low_at_utc"] is not None else None
        ha = stamp(raw["high_at_utc"]) if raw["high_at_utc"] is not None else None
        require(start < end and l <= min(o, c) <= max(o, c) <= h, "invalid OHLC bar")
        require(all(start <= t <= end for t in (la, ha) if t is not None), "extremum outside bar")
        # If both extrema are timed at one instant they cannot be different prices.
        require(la is None or ha is None or la != ha or h == l, "conflicting extremum times")
        require(la != start or l == o, "low conflicts with open")
        require(la != end or l == c, "low conflicts with close")
        require(ha != start or h == o, "high conflicts with open")
        require(ha != end or h == c, "high conflicts with close")
        return cls(start, end, o, h, l, c, la, ha, token(raw["ref"]))


@dataclass(frozen=True)
class SeriesResult:
    kind: str
    start: datetime
    end: datetime
    bars: tuple[Bar, ...]
    expected: int
    complete: bool
    refs: tuple[str, ...]
    high: Decimal
    low: Decimal
    low_at: datetime | None
    recovery: Recovery | None
    recovery_unclassified: bool
    extreme_classes: tuple[Classification, Classification] | None
    extrema_unclassified: bool


@dataclass(frozen=True)
class Recovery:
    anchor: Decimal
    low: Decimal
    current: Decimal
    trough_at: datetime
    decline_pct: Decimal
    from_low_pct: Decimal
    to_anchor_pct: Decimal
    recovered_pct: Decimal
    state: str
    classification: Classification


def analyze_series(q: Quote, f: FreshnessResult, raw: Any, c: Comparison, profiles: tuple[Profile, ...]) -> SeriesResult:
    fields(raw, {"slot", "kind", "instrument_id", "methodology", "start_utc", "end_utc", "granularity_seconds", "ref", "bars"})
    require(f.status in FRESH and q.instrument.kind != "reference" and c.baseline is not None and q.slot == raw["slot"] and (raw["instrument_id"], raw["methodology"]) == q.identity, "series identity unavailable")
    kind = enum(raw["kind"], SERIES_WINDOWS, "unsupported series interval")
    start, end = stamp(raw["start_utc"]), stamp(raw["end_utc"])
    require(kind == c.kind and start == c.start and end == c.end, "series window mismatch")
    step = raw["granularity_seconds"]
    require(type(step) is int and step > 0, "invalid bar cadence")
    with localcontext(CTX):
        require(seconds(start, end) % step == 0, "invalid bar cadence")
        expected = int(seconds(start, end) / step)
    require(0 < expected <= 10000 and isinstance(raw["bars"], list) and 0 < len(raw["bars"]) <= expected, "invalid series count")
    bars = tuple(Bar.parse(b) for b in raw["bars"])
    require(len({b.ref for b in bars}) == len(bars), "conflicting bar refs")
    require(all(start <= b.start < b.end <= end and seconds(b.start, b.end) == step and (b.start - start) % timedelta(seconds=step) == timedelta(0) for b in bars), "bar outside aligned window")
    require(all(a.end <= b.start and a.start < b.start for a, b in zip(bars, bars[1:])), "unordered or conflicting bars")
    # Adjacent bar endpoints must agree, not silently resolve contradictory samples.
    require(all(a.end != b.start or a.close == b.open for a, b in zip(bars, bars[1:])), "conflicting bar boundary")
    require(bars[0].start != start or bars[0].open == c.baseline.per_unit, "series anchor mismatch")
    require(bars[-1].end != end or bars[-1].close == q.per_unit, "series current mismatch")
    complete = len(bars) == expected and bars[0].start == start and bars[-1].end == end and all(a.end == b.start for a, b in zip(bars, bars[1:]))
    high, low = max(b.high for b in bars), min(b.low for b in bars)
    # Choose the latest *timed* occurrence only if all tied minimum bars carry a timestamp.
    low_times = [b.low_at for b in bars if b.low == low]
    low_at = max(low_times) if low_times and all(t is not None for t in low_times) else None
    refs = tuple(sorted(set(c.refs) | {token(raw["ref"])} | {b.ref for b in bars}))
    recovery = None
    anchor, current = c.baseline.per_unit, q.per_unit
    recovery_unclassified = complete and low_at is None and anchor > low and current > low
    if complete and low_at is not None and start < low_at < end and anchor > low and current > low:
        with localcontext(CTX):
            decline = return_pct(anchor, low)
            rec = (current - low) / (anchor - low) * D100
            state = "PARTIAL" if current < anchor else "FULL" if current == anchor else "ABOVE"
        classification = classify(q, f, kind="RECOVERY", start=start, end=end, calendar_id=c.calendar_id, pct=decline, profiles=profiles)
        # No recovery *claim* without calibrated material decline, even if the arithmetic is possible.
        recovery_unclassified = classification.significance == "UNCLASSIFIED"
        if classification.significance == "MATERIAL":
            recovery = Recovery(anchor, low, current, low_at, decline, return_pct(low, current), return_pct(anchor, current), rec, state, classification)
    extreme_classes = None
    extrema_unclassified = False
    if complete:
        extreme_classes = tuple(classify(q, f, kind="INTRADAY_HIGH_LOW", start=start, end=end,
                                         calendar_id=c.calendar_id, pct=return_pct(anchor, value), profiles=profiles)
                                for value in (high, low))
        extrema_unclassified = any(k.significance == "UNCLASSIFIED" and value != anchor
                                   for value,k in zip((high,low),extreme_classes))
    return SeriesResult(kind, start, end, bars, expected, complete, refs, high, low, low_at, recovery, recovery_unclassified, extreme_classes, extrema_unclassified)


@dataclass(frozen=True)
class SlotResult:
    slot: str
    quote: Quote | None
    freshness: FreshnessResult
    comparisons: tuple[Comparison, ...]
    classifications: tuple[Classification, ...]
    series: tuple[SeriesResult, ...]
    issues: tuple[str, ...]


@dataclass(frozen=True)
class MarketSnapshot:
    schema_version: str
    region: str
    origin: str
    as_of: datetime
    edition_target: date
    slots: tuple[SlotResult, ...]
    events: tuple[Event, ...]
    coverage: EditionCoverage
    issues: tuple[str, ...]
    canonical_body_id: str


def _coverage(status: str, valid: int, expected: int, scope: str, missing: list[str] | None = None, conflicts: list[str] | None = None) -> dict:
    return {"status": status, "valid_count": valid, "expected_count": expected, "scope": scope, "missing_refs": missing or [], "conflicting_refs": conflicts or []}


def _event(q: Quote | None, f: FreshnessResult, *, slot: str, target: date, typ: str, sig: str, fact_status: str, metric: str, amount: Decimal | None, unit: str, kind: str, window_kind: str, start: datetime | None, end: datetime | None, refs: tuple[str, ...], cov: dict, policy: str, practical: str, comparison: dict | None = None, percentile: Decimal | None = None) -> Event:
    d = {"schema_version": "event-v1", "rule_id": "fixture-" + metric, "policy_version": policy,
         "type": typ, "subject": slot, "significance": sig, "fact_status": fact_status, "evidence_kind": kind,
         "value": {"metric_id": metric, "amount": decstr(amount) if amount is not None else None, "unit": unit, "fact_refs": list(refs)},
         "scope": {"region": "cy", "location_ids": ["global"]},
         "window": {"kind": window_kind, "start_utc": iso(start) if start else None, "end_utc": iso(end) if end else None, "target_date_local": target.isoformat()},
         "source": {"provider": "fixture", "product": "synthetic-market-v1" if q else "edition-coverage", "instrument": q.instrument.identity if q else slot,
                    "methodology": q.source.methodology if q else "fixture-coverage", "observed_at": iso(q.observed) if q and q.observed else None,
                    "effective_date": q.effective.date.isoformat() if q and q.effective else None, "retrieved_at": iso(q.retrieved) if q and q.retrieved else None, "evidence_refs": list(refs)},
         "freshness": {"status": f.status, "rule_id": f.rule_id, "age_seconds": decstr(f.age_seconds) if f.age_seconds is not None else None, "reason": f.reason},
         "coverage": cov, "practical_code": practical}
    if comparison is not None:
        d["comparison"] = comparison
    if percentile is not None:
        d["percentile"] = decstr(percentile)
    if metric == "return_pct" and amount is not None:
        d["value"]["direction"] = "UP" if amount > 0 else "DOWN" if amount < 0 else "UNCHANGED"
    return Event(d)


def _comparison_data(q: Quote, c: Comparison) -> dict:
    return {"kind": c.kind, "status": "COMPARABLE", "instrument_id": q.instrument.identity, "methodology": q.source.methodology,
            "start_utc": iso(c.start), "end_utc": iso(c.end), "baseline_amount": decstr(c.baseline.per_unit) if c.baseline else None,
            "current_amount": decstr(q.per_unit), "return_pct": decstr(c.pct), "delta": decstr(c.delta) if c.delta is not None else None,
            "nominal":decstr(q.instrument.nominal),"current_raw_amount":decstr(q.amount),"baseline_raw_amount":decstr(c.baseline.amount) if c.baseline else None,
            "baseline_ref": c.baseline.source.ref if c.baseline else None, "baseline_effective_date": c.baseline.effective.date.isoformat() if c.baseline and c.baseline.effective else None,
            "previous_delivery_utc": iso(c.previous_delivery) if c.previous_delivery else None, "calendar_id": c.calendar_id}


def _events_for(result: SlotResult, target: date) -> list[Event]:
    q, f, slot = result.quote, result.freshness, result.slot
    out = []
    if q:
        for c, k in zip(result.comparisons, result.classifications):
            out.append(_event(q, f, slot=slot, target=target, typ="MARKET_MOVE", sig=k.significance, fact_status="CONFIRMED", metric="return_pct", amount=c.pct, unit="pct", kind="DERIVED_COMPARISON", window_kind=c.kind, start=c.start, end=c.end, refs=c.refs, cov=_coverage("COMPLETE", 1, 1, slot), policy=k.policy_version, practical="PRICE_DIFFERENCE", comparison=_comparison_data(q,c), percentile=k.percentile))
        for s in result.series:
            missing = []
            if not s.complete:
                existing = {b.start for b in s.bars}
                step = (s.end - s.start) / s.expected
                missing = ["missing-bar:"+iso(s.start+step*i) for i in range(s.expected) if s.start+step*i not in existing]
            cov = _coverage("COMPLETE" if s.complete else "PARTIAL", len(s.bars), s.expected, slot, missing)
            c = next(c for c in result.comparisons if c.kind == s.kind)
            for i,(metric, amount) in enumerate((("high",s.high),("low",s.low))):
                k = s.extreme_classes[i] if s.extreme_classes else None
                data = None
                if s.complete:
                    data = {"kind":"INTRADAY_HIGH_LOW","status":"COMPARABLE","instrument_id":q.instrument.identity,
                            "methodology":q.source.methodology,"start_utc":iso(s.start),"end_utc":iso(s.end),
                            "anchor_amount":decstr(c.baseline.per_unit),"extreme_amount":decstr(amount),
                            "return_pct":decstr(return_pct(c.baseline.per_unit,amount)),"extreme_type":metric,
                            "extreme_at_utc":iso(s.low_at) if metric == "low" and s.low_at else None}
                sig = k.significance if k else "CONTEXT"
                out.append(_event(q,f,slot=slot,target=target,typ="MARKET_EXTREME",sig=sig,fact_status="CONFIRMED" if s.complete else "QUALIFIED",metric=metric,amount=amount,unit=q.instrument.quote,kind="MARKET_SERIES",window_kind=s.kind,start=s.start,end=s.end,refs=s.refs,cov=cov,policy=k.policy_version if k else "fixture-series-v1",practical="EXTREMA_RANGE",comparison=data,percentile=k.percentile if k else None))
            r = s.recovery
            if r:
                data = {"kind":"RECOVERY","status":"COMPARABLE","instrument_id":q.instrument.identity,"methodology":q.source.methodology,"start_utc":iso(s.start),"end_utc":iso(s.end),"baseline_amount":decstr(r.anchor),"current_amount":decstr(r.current),"trough_amount":decstr(r.low),"trough_at_utc":iso(r.trough_at),"decline_pct":decstr(r.decline_pct),"from_low_pct":decstr(r.from_low_pct),"return_pct":decstr(r.to_anchor_pct),"recovered_pct":decstr(r.recovered_pct),"recovery_state":r.state}
                out.append(_event(q,f,slot=slot,target=target,typ="MARKET_RECOVERY",sig="MATERIAL",fact_status="CONFIRMED",metric="recovered_pct",amount=r.recovered_pct,unit="pct",kind="MARKET_SERIES",window_kind=s.kind,start=s.start,end=s.end,refs=s.refs,cov=cov,policy=r.classification.policy_version,practical="RECOVERY_ARITHMETIC",comparison=data,percentile=r.classification.percentile))
    if result.issues or not result.comparisons:
        ref = "fixture-coverage:" + slot
        is_conflict = "conflicting-current-quotes" in result.issues or any("conflicting" in issue for issue in result.issues)
        cov = _coverage("CONFLICT" if is_conflict else "UNKNOWN", 0, 1, slot, [] if is_conflict else [ref], [ref] if is_conflict else [])
        out.append(_event(q,f,slot=slot,target=target,typ="DATA_LIMITATION",sig="CONTEXT",fact_status="CONFLICT" if is_conflict else "MISSING" if q is None else "QUALIFIED",metric="availability",amount=None,unit="state",kind="AVAILABILITY",window_kind="edition",start=None,end=None,refs=tuple(sorted({ref} | (set(q.refs) if q else set()))),cov=cov,policy="fixture-availability-v1",practical="LIMITATION"))
    return out


def _raw_slot(raw: Any, *, instrument: bool = False) -> str:
    if not isinstance(raw, dict):
        raise EvidenceError("unattributed input")
    source = raw.get("instrument") if instrument else raw
    require(isinstance(source, dict), "unattributed input")
    return enum(source.get("slot"), WATCHLIST, "unregistered slot")


def _group(rows: Any, *, instrument: bool = False) -> dict[str, list[Any]]:
    require(isinstance(rows, list) and len(rows) <= 1000, "invalid input collection")
    g = {s: [] for s in WATCHLIST}
    for r in rows:
        g[_raw_slot(r, instrument=instrument)].append(r)
    return g


def _unique(rows: list[Any]) -> list[Any]:
    # Remove byte-equivalent duplicate input records, never choose between conflicts.
    return [v for _, v in sorted({canon(r): r for r in rows}.items())]


def build_snapshot(raw: Any) -> MarketSnapshot:
    """Validate explicitly injected SYNTHETIC snapshot; fail closed per known slot.

    Unknown slot/region/schema or unattributable input rejects the edition.
    Missing/malformed known slots remain explicit limitations. No live mode.
    """
    fields(raw, {"schema_version", "origin", "region", "as_of_utc", "edition_target", "quotes", "comparisons", "series", "freshness_rules", "profiles"})
    require(raw["schema_version"] == "market-v1" and raw["origin"] == "SYNTHETIC" and raw["region"] == "cy", "unsupported snapshot identity")
    as_of, target = stamp(raw["as_of_utc"]), day(raw["edition_target"])
    require(target == as_of.astimezone(CY_ZONE).date(), "wrong edition target")
    require(isinstance(raw["freshness_rules"], list) and isinstance(raw["profiles"], list) and len(raw["freshness_rules"]) <= 100 and len(raw["profiles"]) <= 100, "invalid policy collection")
    rules = tuple(FreshnessRule.parse(x) for x in _unique(raw["freshness_rules"]))
    profiles = tuple(Profile.parse(x) for x in _unique(raw["profiles"]))
    require(len({x.rule_id for x in rules}) == len(rules) and len({(p.profile_id,p.revision) for p in profiles}) == len(profiles), "duplicate policy identity")
    qg, cg, sg = _group(raw["quotes"], instrument=True), _group(raw["comparisons"]), _group(raw["series"])
    results = []; events = []; comparable = []; classified = []; edition_issues = []
    for slot in WATCHLIST:
        q = None; f = FreshnessResult("UNKNOWN", "fixture-no-rule", None, "missing-quote"); issues = []; cs = []; ks = []; ss = []
        try:
            candidates = _unique(qg[slot])
            if len(candidates) > 1:
                raise EvidenceError("conflicting-current-quotes")
            if candidates:
                q = Quote.parse(candidates[0], as_of=as_of)
                f = freshness(q, as_of, rules)
            else:
                issues.append("missing-quote")
        except (EvidenceError, TypeError, ValueError, OverflowError) as e:
            q = None; f = FreshnessResult("INVALID", "fixture-no-rule", None, "invalid-quote")
            issues.append(str(e) if isinstance(e,EvidenceError) else "invalid-quote")
        if q is not None:
            if f.status not in FRESH:
                issues.append(f.reason or "not-fresh")
            # One comparison per named window. Multiple distinct records with the same kind are conflicts.
            by_kind: dict[str, list[Any]] = {}
            for cr in _unique(cg[slot]):
                kind = cr.get("kind")
                if not isinstance(kind, str) or kind not in WINDOWS:
                    issues.append("invalid-comparison-kind"); continue
                by_kind.setdefault(kind, []).append(cr)
            for kind, group in sorted(by_kind.items()):
                if len(group) != 1:
                    issues.append("conflicting-comparisons:"+kind); continue
                try:
                    c = compare(q,f,group[0],as_of=as_of,rules=rules)
                    k = classify(q,f,kind=c.kind,start=c.start,end=c.end,calendar_id=c.calendar_id,pct=c.pct,profiles=profiles)
                    cs.append(c); ks.append(k)
                except (EvidenceError, TypeError, ValueError, OverflowError) as e:
                    issues.append(str(e) if isinstance(e,EvidenceError) else "invalid-comparison")
            if not cs:
                issues.append("comparison-unavailable")
            by_series: dict[str, list[Any]] = {}
            for s in _unique(sg[slot]):
                kind = s.get("kind")
                if not isinstance(kind, str) or kind not in SERIES_WINDOWS:
                    issues.append("invalid-series-kind"); continue
                by_series.setdefault(kind, []).append(s)
            for kind, group in sorted(by_series.items()):
                try:
                    require(len(group) == 1, "conflicting-series")
                    matched = [c for c in cs if c.kind == kind]
                    require(len(matched) == 1, "series comparison unavailable")
                    s = analyze_series(q,f,group[0],matched[0],profiles); ss.append(s)
                    if not s.complete:
                        issues.append("partial-series")
                    if s.recovery_unclassified:
                        issues.append("recovery-profile-unavailable")
                    if s.extrema_unclassified:
                        issues.append("extrema-profile-unavailable")
                except (EvidenceError, TypeError, ValueError, OverflowError) as e:
                    issues.append(str(e) if isinstance(e,EvidenceError) else "invalid-series")
        elif cg[slot] or sg[slot]:
            issues.append("dependent-evidence-unavailable")
        result = SlotResult(slot,q,f,tuple(cs),tuple(ks),tuple(ss),tuple(sorted(set(issues))))
        results.append(result); events.extend(_events_for(result,target))
        if cs and not result.issues:
            comparable.append(slot)
            if all(k.significance in ("MATERIAL", "ROUTINE") for k in ks):
                classified.append(slot)
        edition_issues.extend(f"{slot}: {i}" for i in result.issues)
    cov = EditionCoverage(WATCHLIST, tuple(comparable), tuple(classified), tuple(s for s in WATCHLIST if s not in comparable))
    # Order-independent canonical body identity; preserve ordering inside the actual bar series.
    stable_raw = {**raw, **{key: _unique(raw[key]) for key in ("quotes", "comparisons", "series", "freshness_rules", "profiles")}}
    return MarketSnapshot("market-v1","cy","SYNTHETIC",as_of,target,tuple(results),rank(events),cov,tuple(edition_issues),digest(stable_raw))


@dataclass(frozen=True)
class LegacyFact:
    slot: str
    amount: Decimal | None
    reported_delta: Decimal | None
    reported_pct: Decimal | None
    previous_amount: Decimal | None
    date_label: date | None
    previous_date: date | None
    nominal: Decimal | None
    source: str
    symbol: str | None
    reason: str


@dataclass(frozen=True)
class LegacySnapshot:
    """Legacy raw/injected shapes never acquire typed freshness by formatting."""
    as_of: datetime
    edition_target: date
    facts: tuple[LegacyFact, ...]
    coverage: EditionCoverage
    canonical_body_id: str


def _legacy_num(raw: Any, *, positive: bool = False) -> Decimal | None:
    try:
        # Legacy Python helpers emitted floats; accept their represented value
        # only as a qualified source field, never as a calibrated comparison.
        return number(str(raw) if type(raw) is float else raw, positive=positive)
    except (EvidenceError, ValueError, TypeError):
        return None


def _legacy_date(raw: Any, timezone_name: str) -> date | None:
    try:
        if isinstance(raw, str) and len(raw) == 10:
            return day(raw)
        return stamp(raw).astimezone(zone(timezone_name)).date()
    except (EvidenceError, ValueError, TypeError):
        return None


def _row(x: Any, key: str) -> dict:
    result = x.get(key) if isinstance(x, dict) else None
    return result if isinstance(result, dict) else {}


def build_legacy_snapshot(raw: Any) -> LegacySnapshot:
    """Read raw E1 shapes without invoking old publishers or parsing their text.

    All facts are source-reported; no timestamp substitution or production
    authenticity inference. `cbr` is raw mirror response, `cbr_rates` is the
    existing normalized shape, and `eur`/`eur_previous` are old value maps.
    A bare gold value or symbol is not enough to prove a contract or unit.
    """
    fields(raw, {"schema_version", "origin", "region", "as_of_utc", "edition_target", "cbr", "cbr_rates", "crypto", "gold", "eur", "eur_previous", "eur_previous_date", "ecb"})
    require(raw["schema_version"] == "legacy-market-v1" and raw["origin"] == "LEGACY_FIXTURE" and raw["region"] == "cy", "unsupported legacy context")
    as_of, target = stamp(raw["as_of_utc"]), day(raw["edition_target"])
    require(target == as_of.astimezone(CY_ZONE).date(), "wrong edition target")
    require(not (raw["cbr"] is not None and raw["cbr_rates"] is not None), "ambiguous legacy CBR source")
    facts = []
    for slot in WATCHLIST:
        amount = delta = pct = previous = nominal = None
        effective = previous_date = None
        symbol = None
        reason = "missing"
        if slot in ("BTC/USD", "ETH/USD"):
            source = "CoinGecko (legacy fixture)"
            item = _row(raw["crypto"], "bitcoin" if slot == "BTC/USD" else "ethereum")
            amount = _legacy_num(item.get("usd"), positive=True)
            pct = _legacy_num(item.get("usd_24h_change"))
            if pct is not None and pct <= -100:
                pct = None
            if amount is None:
                pct = None
            nominal = Decimal(1) if amount is not None else None
            reason = "quote-time-unverified" if amount is not None else "missing"
        elif slot == "GOLD":
            source = "legacy Stooq/Yahoo fallback (fixture)"
            g = raw["gold"]
            if isinstance(g, dict):
                amount = _legacy_num(g.get("amount"), positive=True)
                symbol = g.get("symbol") if g.get("symbol") in ("xauusd", "gc.f", "GC=F", "XAUUSD=X") else None
            else:
                amount = _legacy_num(g, positive=True)
            reason = "gold-identity-unverified" if amount is not None else "missing"
        elif slot.endswith("/RUB"):
            source = "ЦБ РФ / cbr-xml-daily (legacy fixture)"
            code = slot.split("/")[0]
            cbr = raw["cbr"]
            norm = raw["cbr_rates"]
            if isinstance(cbr, dict):
                item = _row(_row(cbr, "Valute"), code)
                amount = _legacy_num(item.get("Value"), positive=True)
                previous = _legacy_num(item.get("Previous"), positive=True)
                nominal = _legacy_num(item.get("Nominal"), positive=True)
                if nominal is not None and nominal != nominal.to_integral_value():
                    nominal = None
                effective = _legacy_date(cbr.get("Date"), "Europe/Moscow")
                previous_date = _legacy_date(cbr.get("PreviousDate"), "Europe/Moscow")
            elif isinstance(norm, dict):
                item = _row(norm, code)
                amount = _legacy_num(item.get("value"), positive=True)
                delta = _legacy_num(item.get("delta"))
                effective = _legacy_date(norm.get("as_of") or norm.get("date"), "Europe/Moscow")
                # Normalized legacy date may be fabricated by old parser, not verified.
                reason = "legacy-normalized-date-unverified"
            if amount is None:
                reason = "missing"; delta = previous = None
            elif reason == "legacy-normalized-date-unverified":
                pass
            elif effective is None:
                reason = "reference-date-unverified"
            elif effective > as_of.astimezone(zone("Europe/Moscow")).date():
                reason = "future-effective"
            elif reason != "legacy-normalized-date-unverified":
                reason = "reference-interval-unverified"
        else:
            code = slot.split("/")[1]
            eur = raw["eur"] if isinstance(raw["eur"], dict) else {}
            source = "legacy EUR cross (provider/time not retained)"
            amount = _legacy_num(eur.get(code), positive=True)
            if amount is not None:
                nominal = Decimal(1)
                p = raw["eur_previous"] if isinstance(raw["eur_previous"], dict) else {}
                previous = _legacy_num(p.get(code), positive=True)
                previous_date = _legacy_date(raw["eur_previous_date"], "Asia/Nicosia")
                reason = "quote-time-unverified"
            else:
                ecb = raw["ecb"]
                if isinstance(ecb, dict):
                    amount = _legacy_num(_row(ecb,"latest").get(code), positive=True)
                    previous = _legacy_num(_row(ecb,"previous").get(code), positive=True)
                    effective = _legacy_date(ecb.get("latest_date"), "Europe/Frankfurt")
                    previous_date = _legacy_date(ecb.get("previous_date"), "Europe/Frankfurt")
                    source = "ЕЦБ (legacy fixture)"
                    nominal = Decimal(1) if amount is not None else None
                    reason = "reference-interval-unverified" if amount is not None else "missing"
                    if effective and effective > as_of.astimezone(zone("Europe/Frankfurt")).date():
                        reason = "future-effective"
        facts.append(LegacyFact(slot,amount,delta,pct,previous,effective,previous_date,nominal,source,symbol,reason))
    cov = EditionCoverage(WATCHLIST,(),(),WATCHLIST)
    # Digest normalized qualified facts, not arbitrary malformed provider JSON.
    normalized = [{"slot":f.slot,"amount":f.amount,"reported_delta":f.reported_delta,"reported_pct":f.reported_pct,
                   "previous_amount":f.previous_amount,"date_label":f.date_label.isoformat() if f.date_label else None,
                   "previous_date":f.previous_date.isoformat() if f.previous_date else None,"nominal":f.nominal,
                   "source":f.source,"symbol":f.symbol,"reason":f.reason} for f in facts]
    return LegacySnapshot(as_of,target,tuple(facts),cov,digest({"as_of":iso(as_of),"target":target.isoformat(),"facts":normalized}))
