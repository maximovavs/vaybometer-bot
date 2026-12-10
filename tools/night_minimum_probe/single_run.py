"""R7.5: isolated, offline Single Runs diagnostics; never publication approval.

The exact R7.4 R2 capture establishes an observed request/response contract, not
station accuracy, model-run authentication, or an operational freshness SLA.
No I/O, network, registry, provider credentials or publisher integration.
"""
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import math
import re
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

from tools.night_minimum_probe.forecast_window import (
    diagnose, _strict_object, _invalid_constant,
)

UTC = timezone.utc
CY = ZoneInfo("Asia/Nicosia")
ENDPOINT = "https://single-runs-api.open-meteo.com/v1/forecast"
SITE_ID = "CY_TROODOS_POINT_01"
MODEL = "ecmwf_ifs"
POINT = ("34.924542", "32.881496")
# Exact observed response tuple, NOT an approved model grid or station height.
OBSERVED_RESPONSE = (34.90334, 32.893402, 1735.0)
ELEVATION_SEMANTICS = "PROVIDER_DEFAULT_DEM; NOT_CONFIRMED_GRID_OR_STATION_HEIGHT"
ARCHIVE_BODY_SHA = "83396c554d0a8fc965e7010f0f186b79d6369b6e10e3acc3cef46fa7f9c14adc"
ARCHIVE_META_SHA = "d186ffb7d7ff606c2178f5b658c00fef51568c0edfcb67c9cfc5d303c6619f6e"
R4_ARCHIVE_SHA = "48893c09c0bcd29089188255b9780fe6fd3957a781a8e4221bd15f35a953162f"
ARCHIVE_DAY = date(2026, 12, 9)
# Preserve R6's diagnostic capture cap; no default operational model-age SLA.
CAPTURE_AGE_CAP = 900
# Bounded diagnostic horizon, not a meteorological qualification threshold.
MAX_HOURS = 48
MAX_BODY = 8 * 1024 * 1024
HEX64 = re.compile(r"[0-9a-f]{64}")
RUN_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}T(?:00|06|12|18):00")
RESPONSE_KEYS = {"latitude", "longitude", "generationtime_ms", "utc_offset_seconds",
                 "timezone", "timezone_abbreviation", "elevation", "hourly_units", "hourly"}


class _Reject(ValueError):
    pass


def _require(condition, reason):
    if not condition:
        raise _Reject(reason)


def _utc(value):
    _require(isinstance(value, datetime) and value.utcoffset() == timedelta(0),
             "UTC_INSTANT_REQUIRED")
    return value.astimezone(UTC)


def _meta_time(capture, key):
    value = capture.get(key)
    _require(type(value) is str, "CAPTURE_CLOCK_UNVERIFIED")
    return _utc(datetime.fromisoformat(value))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _int(value, expected):
    return type(value) is int and value == expected


def _window(day):
    _require(type(day) is date, "NIGHT_DATE_INVALID")
    start = datetime.combine(day, time(18), CY).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time(9), CY).astimezone(UTC)
    return start, end


def _request(run, start, end):
    _require(run <= start, "RUN_AFTER_NIGHT_START")
    hours = (end - run).total_seconds() / 3600
    _require(hours.is_integer() and 0 < hours <= MAX_HOURS, "RUN_HORIZON_UNSUPPORTED")
    return {"latitude": POINT[0], "longitude": POINT[1], "models": MODEL,
            "run": run.strftime("%Y-%m-%dT%H:%M"), "hourly": "temperature_2m",
            "timezone": "GMT", "timeformat": "unixtime", "temperature_unit": "celsius",
            "cell_selection": "land", "forecast_hours": str(int(hours))}


def _checked_capture(body, capture, day):
    start, end = _window(day)
    _require(type(capture) is dict and type(body) is bytes and 0 < len(body) <= MAX_BODY,
             "CAPTURE_MISSING_OR_INVALID")
    digest = sha256(body).hexdigest()
    _require(_int(capture.get("body_bytes"), len(body)) and capture.get("body_sha256") == digest,
             "BODY_INTEGRITY_MISMATCH")
    _require(capture.get("status") == "CAPTURED" and capture.get("method") == "GET"
             and all(_int(capture.get(k), v) for k, v in (("connection_attempts", 1),
                 ("get_invocations", 1), ("retries", 0), ("redirects_followed", 0), ("http_status", 200)))
             and capture.get("credentials_used") is False and capture.get("tls_connected") is True
             and capture.get("body_complete") is True
             and capture.get("source_production_eligible") is False
             and capture.get("capture_basis") == "http.client HTTP entity bytes, not packet trace"
             and capture.get("tls_version") in ("TLSv1.2", "TLSv1.3")
             and type(capture.get("peer_certificate_sha256")) is str
             and HEX64.fullmatch(capture["peer_certificate_sha256"]), "TRANSPORT_UNVERIFIED")
    content_type = capture.get("content_type")
    _require(type(content_type) is str and content_type.split(";", 1)[0].strip().lower() == "application/json"
             and capture.get("content_encoding") == "identity", "CONTENT_CONTRACT_MISMATCH")
    _require("declared_content_length" in capture and (capture["declared_content_length"] is None
             or _int(capture["declared_content_length"], len(body))), "BODY_LENGTH_MISMATCH")
    url = capture.get("url")
    _require(type(url) is str and url.isascii() and all(32 < ord(c) < 127 for c in url), "REQUEST_MISMATCH")
    parts = urlsplit(url)
    _require((parts.scheme, parts.netloc, parts.path, parts.fragment) ==
             ("https", "single-runs-api.open-meteo.com", "/v1/forecast", ""), "REQUEST_MISMATCH")
    pairs = parse_qsl(parts.query, strict_parsing=True, max_num_fields=10)
    query = dict(pairs)
    run_text = query.get("run", "")
    _require(RUN_FORMAT.fullmatch(run_text), "RUN_IDENTITY_UNVERIFIED")
    run = datetime.strptime(run_text, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)
    expected = _request(run, start, end)
    _require(len(pairs) == len(expected) and query == expected and url == ENDPOINT + "?" + urlencode(expected),
             "REQUEST_MISMATCH")
    _require(capture.get("model_id_requested") == MODEL
             and _meta_time(capture, "model_run_requested_utc") == run, "RUN_IDENTITY_UNVERIFIED")
    requested, headers, retrieved, finished = (_meta_time(capture, k) for k in
        ("request_started_at_utc", "headers_received_at_utc", "retrieved_at_utc", "finished_at_utc"))
    _require(run <= requested <= headers <= retrieved <= finished, "CAPTURE_CLOCK_UNVERIFIED")
    raw = json.loads(body.decode("utf-8"), object_pairs_hook=_strict_object, parse_constant=_invalid_constant)
    _require(type(raw) is dict and set(raw) == RESPONSE_KEYS, "RESPONSE_SCHEMA_UNREVIEWED")
    _require(_number(raw["generationtime_ms"]) and raw["generationtime_ms"] >= 0,
             "RESPONSE_SCHEMA_UNREVIEWED")
    _require(raw["timezone"] == "GMT" and raw["timezone_abbreviation"] == "GMT"
             and _int(raw["utc_offset_seconds"], 0), "UTC_RESPONSE_REQUIRED")
    position = tuple(raw[k] for k in ("latitude", "longitude", "elevation"))
    _require(all(_number(x) for x in position) and position == OBSERVED_RESPONSE,
             "RESPONSE_SITE_DRIFT_OR_INVALID")
    _require(raw["hourly_units"] == {"time": "unixtime", "temperature_2m": "°C"}, "UNITS_UNVERIFIED")
    hourly = raw["hourly"]
    _require(type(hourly) is dict and set(hourly) == {"time", "temperature_2m"}, "HOURLY_SCHEMA_UNREVIEWED")
    ts, values = hourly["time"], hourly["temperature_2m"]
    expected_ts = list(range(int(run.timestamp()), int(end.timestamp()), 3600))
    _require(type(ts) is list and all(type(t) is int for t in ts) and ts == expected_ts
             and type(values) is list and len(values) == len(ts), "FULL_RUN_WINDOW_MISMATCH")
    _require(all(_number(v) and -90 <= v <= 65 for v in values), "TEMPERATURE_INVALID_OR_MISSING")
    return raw, digest, run, start, end, retrieved, finished, position


def _base(kind):
    return dict(status="STOP", data_kind=kind, site_id=SITE_ID, model_id_requested=MODEL,
                publication_eligible=False, night_minimum_c=None, forecast_sample_min_c=None,
                air_freezing_signal="UNKNOWN", frost_status="UNKNOWN", road_ice_status="UNKNOWN",
                sample_count=0, model_run_provenance="REQUEST_CONTRACT_ONLY_NOT_INDEPENDENTLY_VERIFIED",
                site_status="OBSERVED_RESPONSE_ONLY_NOT_APPROVED", station_accuracy="UNVALIDATED",
                source_approval="MISSING", historical_availability="UNVERIFIED")


def _result(base, checked, kernel, status, **extra):
    _, digest, run, start, end, retrieved, finished, position = checked
    _require(kernel.get("quality_status") == "DOCUMENTED_SCHEMA_CANDIDATE", kernel.get("reason") or "KERNEL_REJECTED")
    _require(kernel.get("publication_eligible") is False and kernel.get("night_minimum_c") is None
             and kernel.get("frost_status") == kernel.get("road_ice_status") == "UNKNOWN",
             "R5_CONTRACT_MISMATCH")
    return {**base, "status": status, "reason": None, "body_sha256": digest,
            "run_requested_utc": run.isoformat(), "window_start_utc": start.isoformat(),
            "window_end_utc": end.isoformat(), "retrieved_at_utc": retrieved.isoformat(),
            "finished_at_utc": finished.isoformat(), "requested_latitude": float(POINT[0]),
            "requested_longitude": float(POINT[1]), "response_latitude": position[0],
            "response_longitude": position[1], "response_elevation_m": position[2],
            "elevation_semantics": ELEVATION_SEMANTICS, "expected_samples": kernel["expected_samples"],
            "sample_count": kernel["sample_count"], "forecast_sample_min_c": kernel["forecast_sample_min_c"],
            "air_freezing_signal": kernel["air_freezing_signal"], **extra}


def replay_accepted_history(body, capture):
    """Only the pinned R7.4 R2 body AND metadata; arithmetic, not fresh evidence."""
    base = _base("historical_forecast_candidate")
    try:
        _require(type(body) is bytes and sha256(body).hexdigest() == ARCHIVE_BODY_SHA
                 and type(capture) is dict, "HISTORICAL_ARCHIVE_MISMATCH")
        canonical = json.dumps(capture, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
        _require(sha256(canonical).hexdigest() == ARCHIVE_META_SHA, "HISTORICAL_ARCHIVE_MISMATCH")
        checked = _checked_capture(body, capture, ARCHIVE_DAY)
        raw, _, _, start, end, retrieved, finished, _ = checked
        _require(retrieved >= end, "HISTORICAL_CLOCK_MISMATCH")
        actual = diagnose(raw, start=start, end=end, as_of=finished, retrieved_at=retrieved,
                          max_age_seconds=CAPTURE_AGE_CAP)
        _require(actual.get("quality_status") == "UNQUALIFIED"
                 and actual.get("publication_eligible") is False
                 and actual.get("reason") == "WINDOW_INVALID_OR_NOT_FUTURE", "HISTORICAL_FRESHNESS_GUARD_FAILED")
        # Explicit hypothetical clock ONLY to reuse the existing pure arithmetic.
        kernel = diagnose(raw, start=start, end=end, as_of=start, retrieved_at=start, max_age_seconds=1)
        return _result(base, checked, kernel, "HISTORICAL_STRUCTURE_PASS",
                       real_clock_diagnostic_reason=actual["reason"],
                       synthetic_kernel_clock_for_arithmetic_only=start.isoformat())
    except _Reject as exc:
        return {**base, "reason": str(exc)}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError, RecursionError):
        return {**base, "reason": "INPUT_INVALID"}


def diagnose_fresh_single_run(body, capture, *, night_date, as_of,
                              max_capture_age_seconds, max_model_age_seconds):
    """Future-window structure only; policy inputs are diagnostic, NOT approved SLA.

    No synthetic clock, no independent source approval, no publication path.
    Caller must provide actual UTC as_of; an external trusted clock and source
    issuer must be separately qualified before wiring this into production.
    """
    base = _base("future_forecast_candidate")
    try:
        _require(type(body) is bytes and sha256(body).hexdigest() not in (ARCHIVE_BODY_SHA, R4_ARCHIVE_SHA),
                 "HISTORICAL_BODY_NOT_ELIGIBLE")
        now = _utc(as_of)
        start, _ = _window(night_date)
        _require(now.astimezone(CY).date() == night_date and now <= start, "NIGHT_NOT_FULLY_FUTURE")
        _require(type(max_capture_age_seconds) is int and 0 < max_capture_age_seconds <= CAPTURE_AGE_CAP
                 and type(max_model_age_seconds) is int and 0 < max_model_age_seconds <= MAX_HOURS * 3600,
                 "DIAGNOSTIC_FRESHNESS_POLICY_INVALID")
        checked = _checked_capture(body, capture, night_date)
        raw, _, run, start, end, retrieved, finished, _ = checked
        _require(finished <= now, "CAPTURE_CLOCK_UNVERIFIED")
        _require(now - run <= timedelta(seconds=max_model_age_seconds), "MODEL_AGE_EXCEEDED")
        kernel = diagnose(raw, start=start, end=end, as_of=now, retrieved_at=retrieved,
                          max_age_seconds=max_capture_age_seconds)
        expiry = min(start, retrieved + timedelta(seconds=max_capture_age_seconds),
                     run + timedelta(seconds=max_model_age_seconds))
        return _result(base, checked, kernel, "FRESH_STRUCTURE_CANDIDATE",
                       as_of_utc=now.isoformat(), diagnostic_valid_until_utc=expiry.isoformat(),
                       diagnostic_capture_age_seconds=(now-retrieved).total_seconds(),
                       diagnostic_model_age_seconds=(now-run).total_seconds())
    except _Reject as exc:
        return {**base, "reason": str(exc)}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError, RecursionError):
        return {**base, "reason": "INPUT_INVALID"}
