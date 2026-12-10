"""R8.3 bounded, opt-in shadow capture; never a scheduler or an approval issuer.

One fresh operator-owned directory and one civil night per session. The caller
must separately authorize every live pilot. No live CLI, retry, fallback, resume,
credentials, publisher wiring, or paid endpoint. Injected transport is SYNTHETIC.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256
import http.client
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import ssl
import threading
from urllib.parse import urlencode, urlsplit

from tools.night_minimum_probe import shadow_evidence as evidence
from tools.night_minimum_probe import single_run

UTC = evidence.UTC
DOM_LIMIT = 256 * 1024
FORECAST_LIMIT = 64 * 1024
STORAGE_LIMIT = 40 * 1024 * 1024
REQUEST_TIMEOUT = 12
DEADLINE = 25
LIVE_ACK = "SEPARATELY_AUTHORIZED_NONCOMMERCIAL_SHADOW_PILOT"


class CaptureError(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise CaptureError(reason)


def now_utc():
    return datetime.now(UTC)


@dataclass(frozen=True)
class Plan:
    day: date
    observation_budget: int
    forecast_budget: int

    def __post_init__(self):
        start, end = evidence.night_window(self.day)
        need(type(self.observation_budget) is int and 0 <= self.observation_budget <= len(evidence.grid(start, end, 10)),
             "OBSERVATION_BUDGET_INVALID")
        need(type(self.forecast_budget) is int and self.forecast_budget in (0, 1), "FORECAST_BUDGET_INVALID")
        need(self.observation_budget + self.forecast_budget > 0, "EMPTY_BUDGET")

    @property
    def window(self):
        return evidence.night_window(self.day)

    @property
    def run(self):
        return datetime(self.day.year, self.day.month, self.day.day, 6, tzinfo=UTC)

    @property
    def forecast_url(self):
        return single_run.ENDPOINT + "?" + urlencode(single_run._request(self.run, *self.window))


@dataclass(frozen=True)
class Request:
    kind: str
    url: str
    limit: int
    mime: tuple[str, ...]


def request_for(plan, kind):
    if kind == "DOM_OBSERVATION":
        return Request(kind, evidence.DOM_URL, DOM_LIMIT, ("application/xml", "text/xml"))
    need(kind == "SINGLE_RUN_FORECAST", "KIND_INVALID")
    return Request(kind, plan.forecast_url, FORECAST_LIMIT, ("application/json",))


@contextmanager
def wall_deadline():
    # Linux/WSL main-thread only. Fail before connection if an existing alarm
    # or unsupported runtime prevents enforcing the request wall-time budget.
    need(threading.current_thread() is threading.main_thread() and hasattr(signal, "setitimer"),
         "DEADLINE_RUNTIME_UNSUPPORTED")
    need(signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0), "DEADLINE_ALREADY_ACTIVE")
    def expired(*_):
        raise CaptureError("REQUEST_DEADLINE")
    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, DEADLINE)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _one_header(response, name):
    values = [v.strip() for k, v in response.getheaders() if k.lower() == name]
    need(len(values) <= 1, "AMBIGUOUS_HTTP_HEADER")
    return values[0] if values else None


def _connect_one(address, timeout, source_address=None):
    """One resolved address / one TCP connect; no address-fallback retry."""
    need(source_address is None, "SOURCE_BIND_BLOCKED")
    host, port = address
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    need(bool(addresses), "DNS_NO_ADDRESS")
    family, socktype, proto, _, target = addresses[0]
    sock = socket.socket(family, socktype, proto)
    try:
        sock.settimeout(timeout)
        sock.connect(target)
        return sock
    except BaseException:
        sock.close()
        raise


class _HTTPS:
    """Fixed direct TLS GET. No redirect, proxy, auth or retry implementation."""

    def capture(self, plan, spec, clock, earliest, latest):
        need(spec == request_for(plan, spec.kind), "REQUEST_CONTRACT_MISMATCH")
        start, end = plan.window
        if spec.kind == "SINGLE_RUN_FORECAST":
            need((earliest, latest) == (start-timedelta(hours=2), start-timedelta(hours=1)),
                 "REQUEST_WINDOW_CONTRACT_MISMATCH")
        else:
            slot = earliest-timedelta(minutes=2)
            need(slot in evidence.grid(start, end, 10) and latest == slot+timedelta(minutes=9),
                 "REQUEST_WINDOW_CONTRACT_MISMATCH")
        parts = urlsplit(spec.url)
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        conn = None
        with wall_deadline():
            try:
                need(earliest <= evidence.utc(clock()) < latest, "REQUEST_WINDOW_MISSED")
                conn = http.client.HTTPSConnection(parts.hostname, port=443,
                    timeout=REQUEST_TIMEOUT, context=context)
                # http.client normally tries successive DNS addresses. Pin a
                # single connect attempt so the capture budget is literal.
                conn._create_connection = _connect_one
                conn.connect()
                version = conn.sock.version()
                cert = conn.sock.getpeercert(binary_form=True)
                need(version in ("TLSv1.2", "TLSv1.3") and type(cert) is bytes and bool(cert),
                     "TLS_EVIDENCE_MISSING")
                target = parts.path + ("?" + parts.query if parts.query else "")
                started = evidence.utc(clock())
                need(earliest <= started < latest, "REQUEST_WINDOW_MISSED")
                conn.request("GET", target, headers={"Accept": ", ".join(spec.mime),
                    "Accept-Encoding": "identity", "User-Agent": "VayboMeter-Shadow-R83/1.0",
                    "Connection": "close"})
                with conn.getresponse() as response:
                    headers = evidence.utc(clock())
                    need(response.status == 200, "HTTP_STATUS_" + str(response.status)
                         if type(response.status) is int and 100 <= response.status <= 599 else "HTTP_STATUS_INVALID")
                    need(_one_header(response, "www-authenticate") is None and _one_header(response, "proxy-authenticate") is None,
                         "AUTH_CHALLENGE_BLOCKED")
                    mime = (_one_header(response, "content-type") or "").split(";", 1)[0].strip().lower()
                    need(mime in spec.mime, "CONTENT_TYPE_BLOCKED")
                    encoding = _one_header(response, "content-encoding")
                    need(encoding is None or encoding.lower() == "identity", "ENCODING_BLOCKED")
                    length = _one_header(response, "content-length")
                    transfer = _one_header(response, "transfer-encoding")
                    need(transfer is None or (transfer.lower() == "chunked" and length is None), "FRAMING_BLOCKED")
                    need(length is None or (re.fullmatch(r"[0-9]{1,10}", length) is not None), "LENGTH_INVALID")
                    declared = int(length) if length is not None else None
                    need(declared is None or 0 < declared <= spec.limit, "BODY_LIMIT")
                    body = response.read(spec.limit + 1)
                    received = evidence.utc(clock())  # after complete HTTP entity read
                    need(type(body) is bytes and 0 < len(body) <= spec.limit, "BODY_LIMIT")
                    need(declared is None or declared == len(body), "INCOMPLETE_BODY")
                # Always close before recording a successful capture.
            except CaptureError:
                raise
            except (OSError, http.client.HTTPException, ValueError, AttributeError):
                raise CaptureError("TRANSPORT_FAILED") from None
            finally:
                if conn is not None:
                    conn.close()
        finished = evidence.utc(clock())
        need(started <= headers <= received <= finished, "CAPTURE_CLOCK_INVALID")
        meta = dict(url=spec.url, method="GET", status="CAPTURED", http_status=200,
                    connection_attempts=1, get_invocations=1, retries=0, redirects_followed=0,
                    credentials_used=False, tls_connected=True, tls_version=version,
                    peer_certificate_sha256=sha256(cert).hexdigest(), body_complete=True,
                    content_encoding="identity", content_type=mime, declared_content_length=declared,
                    body_bytes=len(body), body_sha256=evidence.digest(body),
                    capture_basis="http.client HTTP entity bytes, not packet trace",
                    source_production_eligible=False, request_started_at_utc=started.isoformat(),
                    headers_received_at_utc=headers.isoformat(), retrieved_at_utc=received.isoformat(),
                    finished_at_utc=finished.isoformat())
        if spec.kind == "SINGLE_RUN_FORECAST":
            meta.update(model_id_requested=single_run.MODEL, model_run_requested_utc=plan.run.isoformat())
        return body, meta


def _write_once(path, data):
    # A partial attempt marker still consumes that slot. Never overwrite.
    with path.open("xb") as stream:
        stream.write(evidence.canonical(data))
        stream.flush()
        os.fsync(stream.fileno())
    _sync_dir(path.parent)


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Session:
    """Construct with synthetic transport or explicit separately authorized live mode.

    Not resumable: existing directory blocks startup, even after a crash. All
    attempts, including errors, count. No automatic scheduling or calls on init.
    The budget is per authorized directory/session, not an account-wide quota.
    """

    def __init__(self, directory, plan, *, transport, clock):
        self._init(directory, plan, transport, clock, "SYNTHETIC")

    @classmethod
    def live(cls, directory, plan, *, acknowledgement, noncommercial_research):
        need(acknowledgement == LIVE_ACK and noncommercial_research is True, "LIVE_NOT_ACKNOWLEDGED")
        session = cls.__new__(cls)
        session._init(directory, plan, _HTTPS(), now_utc, "SHADOW_CAPTURE")
        return session

    def _init(self, directory, plan, transport, clock, kind):
        need(type(plan) is Plan, "PLAN_INVALID")
        need(hasattr(os, "O_DIRECTORY"), "DURABLE_DIRECTORY_UNSUPPORTED")
        self._plan, self._transport, self._clock, self._class = plan, transport, clock, kind
        self._directory = Path(directory)
        self._lock = threading.Lock()
        self._counts = {"DOM_OBSERVATION": 0, "SINGLE_RUN_FORECAST": 0}
        self._stopped = False
        self._directory.mkdir(mode=0o700, exist_ok=False)
        _sync_dir(self._directory.parent)
        _write_once(self._directory / "plan.json", dict(schema="CY_SHADOW_R83_V1", night=plan.day.isoformat(),
            observation_budget=plan.observation_budget, forecast_budget=plan.forecast_budget,
            storage_limit_bytes=STORAGE_LIMIT, evidence_class=kind, publication_eligible=False,
            forecast_run_requested_utc=plan.run.isoformat(), forecast_url=plan.forecast_url,
            station_ids=sorted(evidence.STATIONS), observation_source=evidence.DOM_URL,
            created_at_utc=evidence.utc(clock()).isoformat()))

    def forecast(self):
        return self._capture("SINGLE_RUN_FORECAST", None)

    def observe(self, slot):
        return self._capture("DOM_OBSERVATION", evidence.utc(slot))

    def _capture(self, kind, slot):
        with self._lock:
            need(not self._stopped and not (self._directory / "STOP.json").exists(), "SESSION_STOPPED")
            now = evidence.utc(self._clock())
            start, end = self._plan.window
            if kind == "DOM_OBSERVATION":
                need(slot in evidence.grid(start, end, 10), "OBSERVATION_SLOT_INVALID")
                earliest, latest = slot + timedelta(minutes=2), slot + timedelta(minutes=9)
                need(earliest <= now < latest, "OBSERVATION_SLOT_MISSED")
                cutoff = slot + timedelta(minutes=10)
                key = "obs-" + slot.strftime("%Y%m%dT%H%MZ")
                budget = self._plan.observation_budget
            else:
                earliest, latest = start - timedelta(hours=2), start - timedelta(hours=1)
                need(earliest <= now < latest, "FORECAST_SLOT_MISSED")
                cutoff = start
                key, budget = "forecast", self._plan.forecast_budget
            marker = self._directory / (key + ".attempt.json")
            need(not marker.exists() and not marker.is_symlink(), "SLOT_ALREADY_ATTEMPTED")
            need(self._counts[kind] < budget, "REQUEST_BUDGET_EXHAUSTED")
            spec = request_for(self._plan, kind)
            # Reserve worst-case base64 envelope, bounded metadata, marker/outcome
            # before any connection. Operator-owned directory, no unrelated files.
            reserve = 4 * ((spec.limit + 2) // 3) + evidence.MAX_METADATA + 16384
            files = list(self._directory.iterdir())
            need(all(p.is_file() and not p.is_symlink() for p in files), "STORAGE_LAYOUT_INVALID")
            need(sum(p.stat().st_size for p in files) + reserve <= STORAGE_LIMIT and
                 shutil.disk_usage(self._directory).free >= reserve, "STORAGE_BUDGET_EXHAUSTED")
            self._counts[kind] += 1
            try:
                _write_once(marker, dict(kind=kind, slot_utc=slot.isoformat() if slot else None,
                                         attempted_at_utc=now.isoformat(), url=spec.url))
                need(earliest <= evidence.utc(self._clock()) < latest, "REQUEST_WINDOW_MISSED")
                body, meta = self._transport.capture(self._plan, spec, self._clock, earliest, latest)
                recorded = evidence.utc(self._clock())
                need(type(body) is bytes and 0 < len(body) <= spec.limit and meta.get("url") == spec.url,
                     "CAPTURE_CONTRACT_INVALID")
                # Persist exact bytes first, including structurally rejected 200 responses.
                record = evidence.Record(*evidence.make_record(kind, self._class, body, meta, recorded_at=recorded))
                evidence.store_record(self._directory, record)
                _sync_dir(self._directory)
                request_started = evidence.utc(meta["request_started_at_utc"])
                need(earliest <= request_started < latest and now <= request_started <= evidence.utc(meta["headers_received_at_utc"])
                     <= evidence.utc(meta["retrieved_at_utc"]) <= evidence.utc(meta["finished_at_utc"]) <= recorded,
                     "CAPTURE_CLOCK_INVALID")
                need(recorded < cutoff and evidence.utc(self._clock()) < cutoff, "CAPTURE_AFTER_CUTOFF")
                if kind == "SINGLE_RUN_FORECAST":
                    diagnostic = single_run.diagnose_fresh_single_run(body, meta, night_date=self._plan.day,
                        as_of=recorded, max_capture_age_seconds=900, max_model_age_seconds=43200)
                    need(diagnostic["status"] == "FRESH_STRUCTURE_CANDIDATE" and diagnostic["publication_eligible"] is False,
                         "R75_FORECAST_REJECTED")
                    detail = {"model_run_requested_utc": diagnostic["run_requested_utc"],
                              "model_run_provenance": diagnostic["model_run_provenance"]}
                else:
                    stations = {}
                    for station in sorted(evidence.STATIONS):
                        item = evidence.dom_values(record, station)
                        stations[station] = None if item is None else dict(source_time_text=item["source_time_text"],
                            source_time_utc=None, qc_status="PRELIMINARY", air_present=item["air_c"] is not None,
                            surface_present=item["surface_5cm_c"] is not None, coordinates=item["coordinates"])
                    detail = {"stations": stations, "time_basis": "UNVERIFIED"}
                result = dict(status="SHADOW_STRUCTURE_ONLY", record_sha256=record.record_sha256,
                              kind=kind, evidence_class=self._class, publication_eligible=False,
                              source_approval="MISSING", night_minimum_c=None, frost_status="UNKNOWN",
                              road_ice_status="UNKNOWN", **detail)
                _write_once(self._directory / (key + ".result.json"), result)
                return result
            except Exception as exc:
                self._stopped = True
                # No provider-controlled exception text or response body in logs.
                reason = str(exc) if type(exc) is CaptureError and re.fullmatch(r"[A-Z0-9_]{1,64}", str(exc)) else "CAPTURE_OR_STORE_REJECTED"
                _write_once(self._directory / "STOP.json", dict(reason=reason, kind=kind, slot=key,
                    publication_eligible=False, source_approval="MISSING", frost_status="UNKNOWN", road_ice_status="UNKNOWN"))
                raise CaptureError(reason) from None
