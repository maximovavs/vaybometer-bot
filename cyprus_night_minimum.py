"""R6 offline candidate: explicit capture approval, never a road-safety clearance.

No network, cache, source registry or production credentials. The caller must
supply a separately reviewed capture approval and an injected capture source.
The scheduled publisher supplies neither; the feature gate is OFF by default.
The R5 diagnostic output is not mutated or promoted to an observed minimum.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import math
import re
from zoneinfo import ZoneInfo

from tools.night_minimum_probe.forecast_window import diagnose_capture

CY = ZoneInfo("Asia/Nicosia")
UTC = timezone.utc
GATE = "CY_NIGHT_MINIMUM_R6"
# Offline review cap, not an approved production SLA.
CAPTURE_AGE_CAP = 900
R4_ARCHIVE_SHA = "48893c09c0bcd29089188255b9780fe6fd3957a781a8e4221bd15f35a953162f"
TITLE = re.compile(r"^<b>🌅 Кипр (сегодня|завтра) \((\d{2}\.\d{2}\.\d{4})\)</b>$")
MARKER = "🏔 Троодос — ночь "


@dataclass(frozen=True)
class CaptureApproval:
    """Independent, trusted review input; NOT a field supplied by the provider.

    This candidate has no production approval registry. Approval binds the
    exact body, retrieval instant and reviewed grid to evidence of a model run
    and site representativeness. It is not a cryptographic source proof by
    itself; its issuer must be separately qualified before production wiring.
    """
    body_sha256: str
    retrieved_at: datetime
    grid: tuple[float, float, float]
    site_review_id: str
    model_id: str
    model_run_at: datetime
    model_review_id: str
    source_review_id: str
    max_capture_age_seconds: int
    max_model_age_seconds: int
    warning_state: str  # UNAVAILABLE / NO_CONTRADICTION / CONFLICT
    warning_checked_at: datetime | None = None
    warning_review_id: str | None = None


@dataclass(frozen=True)
class NightDecision:
    night_date: date
    reason: str
    forecast_sample_min_c: float | None = None
    air_freezing_signal: str = "UNKNOWN"
    frost_status: str = "UNKNOWN"
    road_ice_status: str = "UNKNOWN"
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    @property
    def qualified_air(self):
        return self.forecast_sample_min_c is not None

    def fresh_at(self, now):
        if not _aware(now) or now.astimezone(CY).date() != self.night_date:
            return False
        return not self.qualified_air or (
            self.valid_from is not None and self.valid_until is not None
            and self.valid_from <= now <= self.valid_until
        )


@dataclass(frozen=True)
class NightDelivery:
    text: str
    chunks: tuple[str, ...]
    block: str | None
    decision: NightDecision | None
    reason: str

    def fresh_at(self, now):
        return self.block is None or bool(self.decision and self.decision.fresh_at(now))


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _utc(value):
    if not _aware(value) or value.utcoffset() != timedelta(0):
        raise ValueError("UTC instant required")
    return value.astimezone(UTC)


def _positive_int(value):
    return type(value) is int and value > 0


def _review_id(value):
    return isinstance(value, str) and bool(value.strip())


def _start(day):
    return datetime.combine(day, time(18), CY).astimezone(UTC)


def _unknown(day, reason):
    return NightDecision(day, reason)


def qualify_night(day, raw_body, capture, approval, *, as_of):
    """Pure R6 qualification of a fully future night; all unknowns fail closed."""
    reject = lambda reason: _unknown(day, reason)
    try:
        now = _utc(as_of)
        if type(day) is not date or now.astimezone(CY).date() != day or now > _start(day):
            return reject("NIGHT_NOT_FULLY_FUTURE")
        if type(approval) is not CaptureApproval:
            return reject("INDEPENDENT_APPROVAL_MISSING")
        if not (_positive_int(approval.max_capture_age_seconds)
                and approval.max_capture_age_seconds <= CAPTURE_AGE_CAP
                and _positive_int(approval.max_model_age_seconds)):
            return reject("FRESHNESS_POLICY_INVALID")
        if not all(_review_id(x) for x in (approval.site_review_id, approval.model_id,
                                           approval.model_review_id, approval.source_review_id)):
            return reject("REVIEW_EVIDENCE_MISSING")
        if approval.body_sha256 == R4_ARCHIVE_SHA:
            return reject("HISTORICAL_R4_NOT_APPROVED")
        result = diagnose_capture(raw_body, capture=capture, night_date=day,
                                  as_of=now, max_age_seconds=approval.max_capture_age_seconds)
        if result.get("quality_status") != "DOCUMENTED_SCHEMA_CANDIDATE":
            return reject(result.get("reason") or "R5_REJECTED")
        if result.get("publication_eligible") is not False or result.get("night_minimum_c") is not None:
            return reject("R5_CONTRACT_MISMATCH")
        retrieved = _utc(datetime.fromisoformat(result["capture_retrieved_at_utc"]))
        if (result.get("source_id") != "open-meteo"
                or result.get("source_body_sha256") != approval.body_sha256
                or retrieved != _utc(approval.retrieved_at)):
            return reject("CAPTURE_APPROVAL_MISMATCH")
        grid = (result.get("grid_latitude"), result.get("grid_longitude"), result.get("grid_elevation_m"))
        if (type(approval.grid) is not tuple or len(approval.grid) != 3
                or not all(type(v) in (int, float) and math.isfinite(v) for v in approval.grid)
                or grid != approval.grid):
            return reject("SITE_NOT_QUALIFIED")
        model_run = _utc(approval.model_run_at)
        if not model_run <= retrieved <= now:
            return reject("MODEL_RUN_UNVERIFIED")
        expiry = min(_start(day), retrieved + timedelta(seconds=approval.max_capture_age_seconds),
                     model_run + timedelta(seconds=approval.max_model_age_seconds))
        if approval.warning_state == "NO_CONTRADICTION":
            if not _review_id(approval.warning_review_id):
                return reject("WARNING_EVIDENCE_MISSING")
            checked = _utc(approval.warning_checked_at)
            if checked > now:
                return reject("WARNING_TIME_INVALID")
            expiry = min(expiry, checked + timedelta(seconds=1800))
        elif approval.warning_state == "UNAVAILABLE":
            if approval.warning_checked_at is not None or approval.warning_review_id is not None:
                return reject("WARNING_EVIDENCE_AMBIGUOUS")
        else:
            return reject("WARNING_CONFLICT_OR_UNKNOWN")
        if now > expiry:
            return reject("QUALIFICATION_EXPIRED")
        value = result.get("forecast_sample_min_c")
        if type(value) not in (int, float) or not math.isfinite(value):
            return reject("AIR_VALUE_INVALID")
        # Do not round a small positive or negative number across zero.
        if len(format(Decimal(str(value)), "f")) > 16:
            return reject("AIR_DISPLAY_PRECISION_UNSUPPORTED")
        return NightDecision(day, "QUALIFIED_AIR_SAMPLES", float(value),
                             "PRESENT_IN_SAMPLES" if value <= 0 else "NOT_SEEN_IN_SAMPLES",
                             valid_from=now, valid_until=expiry)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError):
        return reject("QUALIFICATION_INPUT_INVALID")


def _night_day(mode, base_date, target_date, slot_date, text, now):
    """Strict header/receipt/cycle identity; no guessed date or rolled window."""
    if not _aware(now) or type(base_date) is not date or mode not in ("morning", "evening"):
        return None
    if now.astimezone(CY).date() != base_date or type(slot_date) is not date or slot_date != base_date:
        return None
    wanted = base_date + timedelta(days=(mode == "evening"))
    if target_date != wanted.isoformat():
        return None
    found = [(i, TITLE.fullmatch(line)) for i, line in enumerate(text.split("\n"))]
    found = [(i, match) for i, match in found if match]
    if len(found) != 1:
        return None
    i, match = found[0]
    if match[1] != ("сегодня" if mode == "morning" else "завтра") or match[2] != wanted.strftime("%d.%m.%Y"):
        return None
    return base_date, i


def render_night(decision):
    day = decision.night_date
    label = f"{day:%d.%m.%Y} 18:00 — {day+timedelta(days=1):%d.%m.%Y} 09:00 (Кипр)"
    prefix = MARKER + label + ": "
    if not decision.qualified_air:
        return prefix + "надёжной оценки ночной температуры воздуха нет. Заморозки у поверхности и гололёд не оценены; перед поездкой проверьте состояние горных дорог."
    value = decision.forecast_sample_min_c
    num = format(Decimal(str(value)), "f")
    if "." in num:
        num = num.rstrip("0").rstrip(".")
    num = ("+" + num if value > 0 else "0" if value == 0 else num).replace("-", "−").replace(".", ",")
    line = prefix + f"минимум часовых отсчётов температуры воздуха (2 м) по прогнозу Open-Meteo: {num} °C. "
    return line + ("⚠️ Возможна температура воздуха 0 °C или ниже. " if value <= 0 else "") + "Заморозки у поверхности не оценены; гололёд не исключён. Перед поездкой проверьте состояние горных дорог."


def prepare_night_delivery(*, enabled, image_only, mode, base_date, target_date,
                           slot_date, text, chunks, splitter, clock,
                           source=None, approval=None):
    """Append only a deterministic block at the delivery boundary, never images.

    `source(day, now)` is an injected offline fixture adapter returning (bytes,
    capture). No provider calls are implemented. The scheduled caller has no
    registered source or approval, so even ON cannot publish a number.
    """
    unchanged = lambda reason: NightDelivery(text, tuple(chunks), None, None, reason)
    if enabled is not True or image_only is not False:
        return unchanged("DISABLED_OR_IMAGE_ONLY")
    if MARKER in text:
        raise ValueError("R6_DUPLICATE_OR_UNTRUSTED_BLOCK")
    now = clock()
    identity = _night_day(mode, base_date, target_date, slot_date, text, now)
    if identity is None:
        return unchanged("CYCLE_IDENTITY_UNVERIFIED")
    day, index = identity
    decision = _unknown(day, "SOURCE_OR_APPROVAL_NOT_REGISTERED")
    if now > _start(day):
        decision = _unknown(day, "NIGHT_NOT_FULLY_FUTURE")
    elif callable(source) and type(approval) is CaptureApproval:
        try:
            raw, capture = source(day, now)
            after = clock()
            if not _aware(after) or after < now:
                decision = _unknown(day, "CLOCK_INVALID")
            else:
                decision = qualify_night(day, raw, capture, approval, as_of=after)
        except Exception:
            decision = _unknown(day, "SOURCE_UNAVAILABLE")
    at_delivery = clock()
    if _night_day(mode, base_date, target_date, slot_date, text, at_delivery) is None:
        return unchanged("CYCLE_IDENTITY_EXPIRED")
    if not decision.fresh_at(at_delivery):
        decision = _unknown(day, "QUALIFICATION_EXPIRED_BEFORE_DELIVERY")
    block = render_night(decision)
    lines = text.split("\n")
    lines.insert(index + 1, block)
    rendered = "\n".join(lines)
    new_chunks = tuple(splitter(rendered))
    # The complete cold/unknown block must reach readers before later chunks.
    # Do not accept clipping, duplicate markers or other dropped base content.
    if (not new_chunks or block not in new_chunks[0]
            or sum(chunk.count(MARKER) for chunk in new_chunks) != 1
            or " ".join(rendered.split()) != " ".join("\n".join(new_chunks).split())):
        raise ValueError("R6_DELIVERY_SPLIT_INTEGRITY")
    return NightDelivery(rendered, new_chunks, block, decision, decision.reason)
