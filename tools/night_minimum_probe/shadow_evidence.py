"""R8.2 offline shadow evidence. Not an approval issuer or a publication path.

The caller supplies original bytes and capture metadata; hashes detect changes,
not authenticity. All time/site reviews are explicit caller-supplied diagnostic
inputs. No network, scheduler, provider, registry or production integration.
"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import tempfile
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

UTC = timezone.utc
CY = ZoneInfo("Asia/Nicosia")
DOM_URL = "https://dom.org.cy/AWS/OpenData/CyDoM.xml"
STATIONS = frozenset({"TROODOS", "PRODROMOS"})
CLASSES = frozenset({"SYNTHETIC", "HISTORICAL", "SHADOW_CAPTURE"})
KINDS = frozenset({"SINGLE_RUN_FORECAST", "DOM_OBSERVATION"})
MAX_BODY = 8 * 1024 * 1024
MAX_RECORD = 12 * 1024 * 1024
MAX_METADATA = 65536
HEX = re.compile(r"[0-9a-f]{64}\Z")
LOCAL_LABEL = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} \(Local Time\)\Z")
AIR = "Air Temperature (1.2m)"
SURFACE = "Air Temperature (5cm)"


class EvidenceError(ValueError):
    """Invalid or insufficient diagnostic evidence; never a favourable verdict."""


def require(condition, reason):
    if not condition:
        raise EvidenceError(reason)


def digest(value):
    return sha256(value).hexdigest()


def strict_object(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, "DUPLICATE_JSON_KEY")
        out[key] = value
    return out


def invalid_constant(_):
    raise EvidenceError("NONFINITE_JSON")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def parse_json(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=strict_object,
                      parse_constant=invalid_constant)


def utc(value):
    if type(value) is str:
        value = datetime.fromisoformat(value)
    require(isinstance(value, datetime) and value.utcoffset() == timedelta(0),
            "UTC_INSTANT_REQUIRED")
    return value.astimezone(UTC)


def night_window(day):
    require(type(day) is date, "NIGHT_DATE_INVALID")
    return (datetime.combine(day, time(18), CY).astimezone(UTC),
            datetime.combine(day + timedelta(days=1), time(9), CY).astimezone(UTC))


def grid(start, end, minutes):
    step = timedelta(minutes=minutes)
    require((end-start) % step == timedelta(0), "GRID_NOT_ALIGNED")
    return tuple(start + i * step for i in range((end-start)//step))


def resolve_local_label(label):
    """Only after a caller explicitly selects the reviewed/scenario time basis.

    Never infer a DST fold from retrieval time; reject ambiguous/nonexistent labels.
    """
    require(type(label) is str and LOCAL_LABEL.fullmatch(label), "DOM_TIME_LABEL_INVALID")
    naive = datetime.strptime(label, "%Y-%m-%d %H:%M (Local Time)")
    candidates = set()
    for fold in (0, 1):
        value = naive.replace(tzinfo=CY, fold=fold).astimezone(UTC)
        if value.astimezone(CY).replace(tzinfo=None) == naive:
            candidates.add(value)
    require(len(candidates) == 1, "DOM_DST_UNRESOLVED")
    return candidates.pop()


def make_record(kind, evidence_class, body, capture, *, recorded_at):
    """Return immutable envelope bytes and their SHA256; preserve raw entity bytes.

    Metadata is canonicalized, not a byte-for-byte representation of a metadata
    file. Capture timestamps/identity are supplied by the caller, not attested.
    """
    require(type(kind) is str and kind in KINDS and type(evidence_class) is str
            and evidence_class in CLASSES, "RECORD_CLASS_INVALID")
    require(type(body) is bytes and 0 < len(body) <= MAX_BODY, "BODY_LIMIT")
    require(type(capture) is dict and len(canonical(capture)) <= MAX_METADATA,
            "METADATA_INVALID")
    require(capture.get("credentials_used") is False, "CREDENTIAL_METADATA_FORBIDDEN")
    require(type(capture.get("body_bytes")) is int and capture["body_bytes"] == len(body)
            and capture.get("body_sha256") == digest(body), "BODY_INTEGRITY_MISMATCH")
    require(utc(capture["retrieved_at_utc"]) <= utc(capture["finished_at_utc"]) <= utc(recorded_at),
            "RECORD_CLOCK_INVALID")
    # Reject credential-bearing request URLs and fields; no paid/auth path.
    from urllib.parse import urlsplit, parse_qsl
    url = capture.get("url")
    require(type(url) is str and url.isascii() and all(32 < ord(c) < 127 for c in url), "URL_INVALID")
    parts = urlsplit(url)
    require(parts.scheme == "https" and parts.netloc in {"dom.org.cy", "single-runs-api.open-meteo.com"}
            and not parts.fragment and parts.username is None and parts.password is None,
            "URL_INVALID")
    allowed_query = {"latitude", "longitude", "models", "run", "hourly", "timezone", "timeformat",
                     "temperature_unit", "cell_selection", "forecast_hours"}
    require(all(key in allowed_query for key, _ in parse_qsl(parts.query, strict_parsing=True)),
            "REQUEST_QUERY_UNREVIEWED")
    require((kind == "DOM_OBSERVATION" and url == DOM_URL) or
            (kind == "SINGLE_RUN_FORECAST" and parts.netloc == "single-runs-api.open-meteo.com"
             and parts.path == "/v1/forecast"), "RECORD_SOURCE_KIND_MISMATCH")
    # Exact raw capture contract metadata; no arbitrary nested payload or secrets.
    allowed_meta = {"url", "method", "status", "request_started_at_utc", "connection_attempts",
                    "get_invocations", "retries", "redirects_followed", "credentials_used",
                    "tls_connected", "body_complete", "http_status", "capture_basis", "model_id_requested",
                    "model_run_requested_utc", "source_production_eligible", "tls_version",
                    "peer_certificate_sha256", "headers_received_at_utc", "content_type", "content_encoding",
                    "declared_content_length", "http_date", "age_header", "retrieved_at_utc", "body_bytes",
                    "body_sha256", "finished_at_utc"}
    require(set(capture) <= allowed_meta and all(type(v) in (str, int, bool, type(None))
                                               for v in capture.values()), "CAPTURE_METADATA_UNREVIEWED")
    require(capture.get("source_production_eligible") is False, "SOURCE_APPROVAL_FORBIDDEN")
    value = dict(schema="CY_SHADOW_R82_V1", kind=kind, evidence_class=evidence_class,
                 body_b64=base64.b64encode(body).decode("ascii"), body_sha256=digest(body),
                 capture=capture, recorded_at_utc=utc(recorded_at).isoformat())
    raw = canonical(value)
    require(len(raw) <= MAX_RECORD, "RECORD_LIMIT")
    return digest(raw), raw


@dataclass(frozen=True)
class Record:
    record_sha256: str
    payload: bytes


def checked_record(record):
    require(type(record) is Record and type(record.payload) is bytes and len(record.payload) <= MAX_RECORD
            and type(record.record_sha256) is str and HEX.fullmatch(record.record_sha256)
            and digest(record.payload) == record.record_sha256, "RECORD_INTEGRITY_MISMATCH")
    value = parse_json(record.payload)
    require(type(value) is dict and set(value) == {"schema", "kind", "evidence_class", "body_b64",
            "body_sha256", "capture", "recorded_at_utc"} and value["schema"] == "CY_SHADOW_R82_V1",
            "RECORD_SCHEMA_INVALID")
    body = base64.b64decode(value["body_b64"], validate=True)
    expected, raw = make_record(value["kind"], value["evidence_class"], body, value["capture"],
                               recorded_at=value["recorded_at_utc"])
    require(expected == record.record_sha256 and raw == record.payload
            and value["body_sha256"] == digest(body), "NONCANONICAL_RECORD")
    return value, body


def store_record(directory, record):
    """Publish an atomic, content-addressed local record without overwriting.

    The operator owns the directory. It is not a trusted external clock/issuer.
    A crash before link leaves no complete destination; retry is idempotent.
    """
    checked_record(record)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (record.record_sha256 + ".json")
    if target.exists() or target.is_symlink():
        require(not target.is_symlink() and target.is_file() and target.stat().st_size == len(record.payload)
                and target.read_bytes() == record.payload, "ARCHIVE_CONFLICT")
        return target
    fd, temp = tempfile.mkstemp(prefix=".shadow-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(record.payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temp, target)
        except FileExistsError:
            require(not target.is_symlink() and target.is_file() and target.stat().st_size == len(record.payload)
                    and target.read_bytes() == record.payload, "ARCHIVE_CONFLICT")
        return target
    finally:
        os.unlink(temp)


def load_record(directory, sha):
    require(type(sha) is str and HEX.fullmatch(sha), "RECORD_ID_INVALID")
    target = Path(directory) / (sha + ".json")
    require(not target.is_symlink() and target.is_file() and target.stat().st_size <= MAX_RECORD,
            "RECORD_MISSING_OR_LIMIT")
    record = Record(sha, target.read_bytes())
    checked_record(record)
    return record


@dataclass(frozen=True)
class ComparisonReview:
    """Caller-reviewed diagnostic scope, NOT a source approval or trusted issuer.

    No production review is shipped. References must bind the station/grid and
    time-basis evidence externally; this module cannot authenticate those refs.
    """
    station: str
    station_coordinates: tuple[float, float]
    time_basis: str
    time_review_ref: str
    site_review_ref: str
    max_observation_lag_seconds: int
    max_capture_age_seconds: int
    max_model_age_seconds: int


def temperature(raw):
    require(type(raw) in (int, float, str) and type(raw) is not bool, "TEMPERATURE_INVALID")
    n = float(raw)
    require(math.isfinite(n) and -90 <= n <= 65, "TEMPERATURE_INVALID")
    return n


def check_review(review, evidence_class, station):
    require(type(review) is ComparisonReview and review.station == station, "COMPARISON_REVIEW_MISSING")
    require(station in STATIONS and type(review.station_coordinates) is tuple
            and len(review.station_coordinates) == 2 and all(type(v) in (int, float)
            and math.isfinite(v) for v in review.station_coordinates)
            and -90 <= review.station_coordinates[0] <= 90 and -180 <= review.station_coordinates[1] <= 180,
            "SITE_REVIEW_INVALID")
    require(review.time_basis == "ASIA_NICOSIA_EXPLICIT_REVIEW", "DOM_TIME_BASIS_UNREVIEWED")
    require(all(type(ref) is str and 0 < len(ref.strip()) <= 512
                for ref in (review.time_review_ref, review.site_review_ref)), "COMPARISON_REVIEW_MISSING")
    if evidence_class == "SYNTHETIC":
        require(all(ref.startswith("synthetic:") for ref in (review.time_review_ref, review.site_review_ref)),
                "SYNTHETIC_REVIEW_REQUIRED")
    else:
        # Do not silently promote synthetic or historical review IDs. A trusted
        # operational issuer is a different stage; no real metrics are enabled.
        raise EvidenceError("INDEPENDENT_TIME_SITE_REVIEW_NOT_IMPLEMENTED")
    require(type(review.max_observation_lag_seconds) is int and 0 < review.max_observation_lag_seconds <= 1800
            and type(review.max_capture_age_seconds) is int and 0 < review.max_capture_age_seconds <= 900
            and type(review.max_model_age_seconds) is int and 0 < review.max_model_age_seconds <= 172800,
            "DIAGNOSTIC_POLICY_INVALID")


def dom_values(record, station):
    """Reuse R5 structural gate, then extract only reviewed numeric fields.

    Preserve the local label and catalog coordinates. No inferred UTC, official
    QC, station altitude or road state. Real capture records can be archived and
    inspected even while metric qualification is unavailable.
    """
    value, body = checked_record(record)
    require(value["kind"] == "DOM_OBSERVATION" and station in STATIONS, "OBSERVATION_KIND_INVALID")
    cap = value["capture"]
    require(cap.get("url") == DOM_URL and cap.get("method") == "GET" and cap.get("status") == "CAPTURED"
            and type(cap.get("http_status")) is int and cap["http_status"] == 200
            and cap.get("tls_connected") is True and cap.get("body_complete") is True
            and all(type(cap.get(k)) is int and cap[k] == v for k, v in
                    (("connection_attempts",1),("get_invocations",1),("retries",0),("redirects_followed",0)))
            and cap.get("content_encoding") == "identity" and cap.get("capture_basis") ==
            "http.client HTTP entity bytes, not packet trace"
            and cap.get("tls_version") in ("TLSv1.2", "TLSv1.3")
            and type(cap.get("peer_certificate_sha256")) is str and HEX.fullmatch(cap["peer_certificate_sha256"]),
            "DOM_TRANSPORT_UNVERIFIED")
    require(type(cap.get("content_type")) is str and cap["content_type"].split(";",1)[0].strip().lower()
            in {"application/xml", "text/xml"}, "DOM_CONTENT_TYPE_INVALID")
    require("declared_content_length" in cap and (cap["declared_content_length"] is None or
            (type(cap["declared_content_length"]) is int and cap["declared_content_length"] == len(body))),
            "BODY_LENGTH_MISMATCH")
    request, headers, retrieved, finished = (utc(cap[k]) for k in ("request_started_at_utc",
                                  "headers_received_at_utc", "retrieved_at_utc", "finished_at_utc"))
    require(request <= headers <= retrieved <= finished <= utc(value["recorded_at_utc"]), "DOM_CLOCK_INVALID")
    from tools.night_minimum_probe.probe import dom_snapshot
    structure = dom_snapshot(body)
    require(structure.get("schema_variant") == "DOM_AWS_ELEMENT_BASED" and
            structure.get("schema_status") == "STRUCTURE_CANDIDATE" and
            structure.get("publication_eligible") is False and structure.get("qc_status") == "PRELIMINARY",
            "DOM_STRUCTURE_UNREVIEWED")
    root = ET.fromstring(body.decode("utf-8-sig"))  # R5 has already rejected DTD/entity/unsupported encodings.
    catalog = [x for x in root.findall("./stations/station") if x.findtext("station_code") == station]
    require(len(catalog) == 1, "DOM_STATION_NOT_CATALOGUED")
    coordinates = tuple(float(catalog[0].findtext(k)) for k in ("station_latitude", "station_longitude"))
    groups = [x for x in root.findall("observations") if x.findtext("station_code") == station]
    if not groups:
        return None
    require(len(groups) == 1, "DOM_AMBIGUOUS_STATION")
    group = groups[0]
    info = structure["observation_time_by_station"][station]
    require(info.get("time_status") == "LOCAL_TIME_OFFSET_UNVERIFIED" and
            info.get("source_text") == group.findtext("date_time"), "DOM_TIME_LABEL_INVALID")
    values = {}
    for name in (AIR, SURFACE):
        items = [x for x in group.findall("observation") if x.findtext("observation_name") == name]
        if not items:
            continue
        require(len(items) == 1 and structure["unit_candidates"][station].get(name) == "MATCHES_DOCUMENTATION"
                and structure["value_candidates"][station].get(name) == "FINITE_NUMERIC_CANDIDATE",
                "DOM_PARAMETER_UNQUALIFIED")
        values[name] = temperature(items[0].findtext("observation_value"))
    return dict(station=station, coordinates=coordinates, source_time_text=info["source_text"],
                source_time_utc=None, retrieved_at=retrieved, recorded_at=utc(value["recorded_at_utc"]),
                air_c=values.get(AIR), surface_5cm_c=values.get(SURFACE), qc_status="PRELIMINARY",
                record_sha256=record.record_sha256, body_sha256=value["body_sha256"],
                evidence_class=value["evidence_class"])


def coverage_summary(samples, day):
    """Exact 10-minute and hourly coverage; no interpolation or fill.

    Input is already UTC diagnostic timestamps, not raw source observations.
    Used for negative archive evidence and tests, not station qualification.
    """
    start, end = night_window(day)
    expected = grid(start, end, 10)
    hours = grid(start, end, 60)
    seen = {}
    duplicates = conflicts = off_grid = 0
    for timestamp, value in samples:
        t = utc(timestamp)
        if not start <= t < end:
            continue
        if t not in expected:
            off_grid += 1
            continue
        v = temperature(value)
        if t in seen:
            duplicates += 1
            if seen[t] != v:
                conflicts += 1
        else:
            seen[t] = v
    return dict(expected_10min=len(expected), observed_10min=len(seen), missing_10min=len(expected)-len(seen),
                expected_hourly=len(hours), observed_hourly=sum(t in seen for t in hours),
                duplicates=duplicates, conflicts=conflicts, off_grid=off_grid,
                complete=len(seen)==len(expected) and not conflicts and not off_grid, values=seen)


def evaluate_night(forecast, observations, *, station, day, review):
    """Only complete synthetic comparisons currently run metrics.

    Real shadow evidence remains collectible but cannot produce metrics until a
    separate independent time/site review mechanism is accepted. No data class
    is production eligible. Positive air-temperature values never clear roads.
    """
    result = dict(status="STOP", reason=None, station=station, publication_eligible=False,
                  source_approval="MISSING", frost_status="UNKNOWN", road_ice_status="UNKNOWN",
                  night_minimum_c=None, metrics=None, coverage=None, qc_status="UNVERIFIED",
                  model_run_provenance="REQUEST_CONTRACT_ONLY_NOT_INDEPENDENTLY_VERIFIED")
    try:
        start, end = night_window(day)
        f, body = checked_record(forecast)
        require(f["kind"] == "SINGLE_RUN_FORECAST", "FORECAST_KIND_INVALID")
        require(station == "TROODOS", "FORECAST_SITE_CONTRACT_MISSING")
        require(f["evidence_class"] != "HISTORICAL", "HISTORICAL_NOT_POINT_IN_TIME")
        require(utc(f["recorded_at_utc"]) <= start and utc(f["capture"]["finished_at_utc"]) <= start,
                "FORECAST_NOT_AVAILABLE_BEFORE_NIGHT")
        check_review(review, f["evidence_class"], station)
        from tools.night_minimum_probe.single_run import diagnose_fresh_single_run
        diagnostic = diagnose_fresh_single_run(body, f["capture"], night_date=day,
            as_of=utc(f["recorded_at_utc"]), max_capture_age_seconds=review.max_capture_age_seconds,
            max_model_age_seconds=review.max_model_age_seconds)
        require(diagnostic.get("status") == "FRESH_STRUCTURE_CANDIDATE" and
                diagnostic.get("publication_eligible") is False and diagnostic.get("night_minimum_c") is None
                and diagnostic.get("frost_status") == diagnostic.get("road_ice_status") == "UNKNOWN",
                "R75_FORECAST_REJECTED")
        pairs = []
        no_air = stale = 0
        observation_refs = set()
        for record in observations:
            meta, _ = checked_record(record)
            require(meta["evidence_class"] == f["evidence_class"], "MIXED_EVIDENCE_CLASSES")
            item = dom_values(record, station)
            if item is None or item["air_c"] is None:
                no_air += 1
                continue
            require(item["coordinates"] == review.station_coordinates, "STATION_COORDINATES_DRIFT")
            timestamp = resolve_local_label(item["source_time_text"])
            require(timestamp <= item["retrieved_at"], "OBSERVATION_FROM_FUTURE")
            if not start <= timestamp < end:
                continue
            if (item["retrieved_at"] - timestamp).total_seconds() > review.max_observation_lag_seconds:
                stale += 1
                continue
            pairs.append((timestamp, item["air_c"]))
            observation_refs.add(item["record_sha256"])
        summary = coverage_summary(pairs, day)
        values = summary.pop("values")
        result["coverage"] = {**summary, "no_air_records": no_air, "stale_records": stale}
        require(summary["complete"] and not stale, "OBSERVATION_WINDOW_INCOMPLETE_OR_CONFLICT")
        raw = parse_json(body)["hourly"]
        model = {datetime.fromtimestamp(t, UTC): temperature(v) for t,v in zip(raw["time"], raw["temperature_2m"])}
        hours = grid(start, end, 60)
        require(all(t in model and t in values for t in hours), "HOURLY_PAIR_MISSING")
        fmin = min(model[t] for t in hours)
        omin = min(values[t] for t in hours)
        omin10 = min(values.values())
        errors = [model[t] - values[t] for t in hours]
        result.update(status="SYNTHETIC_DIAGNOSTIC_COMPARISON", reason=None, qc_status="SYNTHETIC_ONLY",
            evidence_class=f["evidence_class"], forecast_record_sha256=forecast.record_sha256,
            model_run_requested_utc=diagnostic["run_requested_utc"],
            observation_record_sha256=sorted(observation_refs),
            metrics=dict(hourly_pairs=len(hours), mae_c=math.fsum(abs(x) for x in errors)/len(errors),
                         bias_forecast_minus_observation_c=math.fsum(errors)/len(errors),
                         forecast_hourly_sample_min_c=fmin, observation_hourly_sample_min_c=omin,
                         observation_10min_sample_min_c=omin10, hourly_min_error_c=fmin-omin,
                         missed_hourly_air_freezing=fmin>0 and omin<=0,
                         missed_10min_air_freezing=fmin>0 and omin10<=0))
    except (EvidenceError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            OSError, RecursionError, ET.ParseError, binascii.Error) as exc:
        result["reason"] = str(exc) if isinstance(exc, EvidenceError) else "INPUT_INVALID"
    return result
