"""Isolated Cyprus metadata probe; no generation or publication implementation.

Default CLI is an offline plan. Live GETs require two explicit CLI switches.
No production module is imported, no credentials are read in offline mode.
"""
from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import math
import os
import signal
import ssl
import sys
import threading
from dataclasses import dataclass
from typing import Callable, Mapping

# Reviewed API routes only. No configurable hosts, query credentials, redirects,
# proxy discovery, dynamic pagination, or retry. All are metadata GETs.
ROUTES = {
    "pollinations_key": ("gen.pollinations.ai", "/account/key", "bearer"),
    "pollinations_balance": ("gen.pollinations.ai", "/account/balance", "bearer"),
    "pollinations_catalog": ("gen.pollinations.ai", "/v1/models?source=official&category=image&limit=100", "bearer"),
    "horde_account": ("aihorde.net", "/api/v2/find_user", "horde"),
    "gemini_catalog": ("generativelanguage.googleapis.com", "/v1beta/openai/models", "bearer"),
}
PROVIDERS = ("pollinations", "horde", "gemini")
MAX_REQUESTS = 5
MAX_BODY = 2 * 1024 * 1024
SOCKET_TIMEOUT = 8
REQUEST_DEADLINE = 10
# Serial calls with Linux alarms. A separate process supervisor is required
# for the outer wall-clock limit (e.g. a blocked native DNS resolver).
MAX_WALL_SECONDS = MAX_REQUESTS * REQUEST_DEADLINE
POLLINATIONS_MODEL = "black-forest-labs/flux.1-schnell"
PRIMARY_QA_MODEL = "gemini-3.7-flash"
FALLBACK_QA_MODEL = "gemini-2.5-flash"
# Report only reviewed public names, never arbitrary provider-supplied strings.
GEMINI_REVIEWED_IDS = (PRIMARY_QA_MODEL, FALLBACK_QA_MODEL,
                       "gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash",
                       "gemini-3.1-flash-lite", "gemini-2.5-flash-lite",
                       "gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon")
QA_CHECK_KEYS = (
    "scene_family_present_and_dominant",
    "composition_present_and_dominant",
    "cyprus_mediterranean_character",
    "tropical_or_jungle_mismatch",
    "major_landscape_or_architecture_malformed",
    "weather_compatible",
    "visible_text_logo_or_watermark",
    "screenshot_or_ui",
    "photographic_editorial_realism",
)
ENV_NAMES = {
    "pollinations": ("POLLINATIONS_TOKEN", "POLLINATIONS_API_KEY", "POLLINATIONS_KEY"),
    "horde": ("STABLE_HORDE_API_KEY", "HORDE_API_KEY"),
    "gemini": ("GEMINI_API_KEY",),
}


class ProbeFailure(Exception):
    """Only a fixed internal status code is ever serialized."""


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes
    content_type: str = "application/json"


def _status(status: int) -> str:
    if status == 401:
        return "AUTH_REJECTED"
    if status == 403:
        return "ACCESS_DENIED"
    if status == 402:
        return "PAYMENT_REQUIRED"
    if status == 429:
        return "RATE_LIMITED"
    if 300 <= status < 400:
        return "REDIRECT_BLOCKED"
    if status == 404:
        return "NOT_FOUND"
    if 500 <= status < 600:
        return "UPSTREAM_UNAVAILABLE"
    return "HTTP_ERROR"


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _bad_constant(_value):
    raise ValueError("non-finite JSON constant")


def _decode(body: bytes):
    if type(body) is not bytes or len(body) > MAX_BODY:
        raise ProbeFailure("RESPONSE_TOO_LARGE")
    try:
        return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_pairs,
                          parse_constant=_bad_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ProbeFailure("INVALID_JSON") from None


def _credential(env: Mapping[str, str], provider: str) -> str:
    # Pollinations selects the first truthy raw alias, THEN strips it.
    # Horde strips each alias before the fallback; Gemini has a single alias.
    # Preserve this distinction so a whitespace-only Pollinations primary
    # does not silently probe a different credential than production uses.
    for name in ENV_NAMES[provider]:
        val = env.get(name, "")
        if isinstance(val, str) and (val if provider == "pollinations" else val.strip()):
            return val.strip()
    return ""


def _valid_header_value(key: str) -> bool:
    return bool(key) and len(key) <= 4096 and all(33 <= ord(c) <= 126 for c in key)


def _deadline_supported() -> bool:
    return (sys.platform.startswith("linux") and hasattr(signal, "setitimer")
            and threading.current_thread() is threading.main_thread())


@contextlib.contextmanager
def _deadline(seconds: float):
    if not _deadline_supported() or signal.getitimer(signal.ITIMER_REAL)[0] > 0:
        raise ProbeFailure("DEADLINE_UNAVAILABLE")
    def expired(_signum, _frame):
        raise TimeoutError("probe deadline")
    old = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def _https_get(route: str, key: str) -> Response:
    if route not in ROUTES or not _valid_header_value(key):
        raise ProbeFailure("REQUEST_BLOCKED")
    host, path, auth = ROUTES[route]
    headers = {"Accept": "application/json", "Accept-Encoding": "identity",
               "User-Agent": "VayboMeter-Cyprus-Capability-Probe/1.0"}
    if auth == "horde":
        headers["apikey"] = key
        headers["Client-Agent"] = "VayboMeter:1.0:capability-probe"
    else:
        headers["Authorization"] = "Bearer " + key
    # No SSLKEYLOGFILE auto-activation; no use of HTTP_PROXY/HTTPS_PROXY.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    connection = http.client.HTTPSConnection(host, port=443,
                                             timeout=SOCKET_TIMEOUT, context=context)
    try:
        with _deadline(REQUEST_DEADLINE):
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            status = response.status
            if status != 200:  # no untrusted error-body read, never follow Location
                return Response(status, b"")
            content_type = response.getheader("Content-Type", "")
            if content_type.split(";", 1)[0].strip().lower() != "application/json":
                raise ProbeFailure("INVALID_CONTENT_TYPE")
            encoding = response.getheader("Content-Encoding", "identity").strip().lower()
            if encoding not in ("", "identity"):
                raise ProbeFailure("UNSUPPORTED_ENCODING")
            length = response.getheader("Content-Length")
            if length is not None:
                try:
                    size = int(length)
                except ValueError:
                    raise ProbeFailure("INVALID_RESPONSE") from None
                if size < 0 or size > MAX_BODY:
                    raise ProbeFailure("RESPONSE_TOO_LARGE")
            body = response.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                raise ProbeFailure("RESPONSE_TOO_LARGE")
            if length is not None and len(body) != size:
                raise ProbeFailure("INVALID_RESPONSE")
            return Response(status, body, content_type)
    finally:
        connection.close()


class BudgetedMetadata:
    def __init__(self, transport: Callable[[str, str], Response]):
        self.transport = transport
        self.attempted: set[str] = set()
        self.results: dict[str, dict] = {}

    def get(self, route: str, key: str):
        if route not in ROUTES or route in self.attempted or len(self.attempted) >= MAX_REQUESTS:
            raise ProbeFailure("REQUEST_BLOCKED")
        if not _valid_header_value(key):
            self.results[route] = {"status": "INVALID_CREDENTIAL_FORMAT"}
            return None
        self.attempted.add(route)  # charge even failure, before transport
        result = {"status": "UNKNOWN"}
        self.results[route] = result
        try:
            response = self.transport(route, key)
            if type(response.status) is not int or not 100 <= response.status <= 599:
                raise ProbeFailure("INVALID_RESPONSE")
            result["http_status"] = response.status
            if response.status != 200:
                result["status"] = _status(response.status)
                return None
            if response.content_type.split(";", 1)[0].strip().lower() != "application/json":
                raise ProbeFailure("INVALID_CONTENT_TYPE")
            data = _decode(response.body)
            result["status"] = "METADATA_RECEIVED"
            return data
        except ProbeFailure as exc:
            # Never serialize arbitrary exception text (including mock or SDK errors).
            allowed = {"RESPONSE_TOO_LARGE", "INVALID_JSON", "INVALID_RESPONSE",
                       "REQUEST_BLOCKED", "DEADLINE_UNAVAILABLE", "UNSUPPORTED_ENCODING",
                       "INVALID_CONTENT_TYPE"}
            result["status"] = exc.args[0] if len(exc.args) == 1 and type(exc.args[0]) is str and exc.args[0] in allowed else "TRANSPORT_ERROR"
        except TimeoutError:
            result["status"] = "TIMEOUT"
        except ssl.SSLError:
            result["status"] = "TLS_ERROR"
        except Exception:
            result["status"] = "TRANSPORT_ERROR"
        return None


def _amount_state(value) -> str:
    if type(value) not in (int, float):
        return "UNKNOWN"
    # Limit numeric magnitude as well as type; do not emit raw amounts or IDs.
    if abs(value) > 10**12 or not math.isfinite(value):
        return "UNKNOWN"
    return "POSITIVE" if value > 0 else "NONPOSITIVE"


def _pollinations(client: BudgetedMetadata, key: str) -> dict:
    out = {"credential": "MISSING", "generation": "NOT_TESTED"}
    if not key:
        return out
    out["credential"] = "PRESENT_UNVERIFIED"
    if key.startswith("pk_"):
        out["credential"] = "APP_KEY_NOT_GENERATION_CREDENTIAL"
        return out
    data = client.get("pollinations_key", key)
    if not isinstance(data, dict):
        if client.results["pollinations_key"]["status"] == "METADATA_RECEIVED":
            client.results["pollinations_key"]["status"] = "INVALID_SCHEMA"
        return out
    if data.get("valid") is not True:
        out["credential"] = "REPORTED_INVALID" if data.get("valid") is False else "PRESENT_UNVERIFIED"
        client.results["pollinations_key"]["status"] = "INVALID_SCHEMA" if type(data.get("valid")) is not bool else "METADATA_RECEIVED"
        return out
    if data.get("type") != "secret":
        out["credential"] = "NOT_SECRET_KEY" if data.get("type") == "publishable" else "PRESENT_UNVERIFIED"
        return out
    out["credential"] = "SECRET_KEY_VALID_REPORTED"
    permissions = data.get("permissions")
    out["candidate_model_permission"] = "UNKNOWN"
    out["account_usage_permission"] = "UNKNOWN"
    if isinstance(permissions, dict):
        models = permissions.get("models", False)
        if models is None:
            out["candidate_model_permission"] = "ALLOWED_REPORTED"
        elif isinstance(models, list) and all(type(x) is str for x in models):
            out["candidate_model_permission"] = ("ALLOWED_REPORTED" if "image" in models or POLLINATIONS_MODEL in models else "NOT_LISTED_IN_PERMISSION")
        account = permissions.get("account", False)
        if account is None or (isinstance(account, list) and all(type(x) is str for x in account)):
            out["account_usage_permission"] = "PRESENT" if account and "usage" in account else "ABSENT"
    out["quest_balance_only"] = data.get("questPollenOnly") if type(data.get("questPollenOnly")) is bool else None
    out["remaining_key_budget"] = ("UNBUDGETED_USES_ACCOUNT" if "pollenBudget" in data and data["pollenBudget"] is None else _amount_state(data.get("pollenBudget")))
    balance = client.get("pollinations_balance", key)
    out["visible_balance"] = _amount_state(balance.get("balance")) if isinstance(balance, dict) else "UNKNOWN"
    if client.results["pollinations_balance"]["status"] == "METADATA_RECEIVED" and out["visible_balance"] == "UNKNOWN":
        client.results["pollinations_balance"]["status"] = "INVALID_SCHEMA"
    catalog = client.get("pollinations_catalog", key)
    out["candidate_model"] = POLLINATIONS_MODEL
    out["candidate_catalog_presence"] = "UNKNOWN"
    out["candidate_image_route_advertised"] = "UNKNOWN"
    rows = catalog.get("data") if isinstance(catalog, dict) else None
    if isinstance(rows, list) and len(rows) <= 100 and all(isinstance(row, dict) and type(row.get("id")) is str for row in rows):
        matching = [r for r in rows if r["id"] == POLLINATIONS_MODEL]
        if len(matching) == 1:
            out["candidate_catalog_presence"] = "LISTED"
            endpoints = matching[0].get("supported_endpoints")
            if isinstance(endpoints, list) and all(type(x) is str for x in endpoints):
                out["candidate_image_route_advertised"] = "YES" if "/image/{prompt}" in endpoints or "/v1/images/generations" in endpoints else "NOT_ADVERTISED"
        elif len(matching) == 0:
            out["candidate_catalog_presence"] = "NOT_IN_RETURNED_PAGE"
        else:
            client.results["pollinations_catalog"]["status"] = "INVALID_SCHEMA"
        out["catalog_returned_count"] = len(rows)
    elif client.results["pollinations_catalog"]["status"] == "METADATA_RECEIVED":
        client.results["pollinations_catalog"]["status"] = "INVALID_SCHEMA"
    return out


def _horde(client: BudgetedMetadata, key: str) -> dict:
    out = {"credential": "MISSING", "account_lookup": "NOT_TESTED", "generation": "NOT_TESTED"}
    if not key:
        return out
    if key == "0000000000":
        out["credential"] = "ANONYMOUS_CONFIGURED_NO_PROBE"
        return out
    out["credential"] = "PRESENT_UNVERIFIED"
    data = client.get("horde_account", key)
    if isinstance(data, dict) and type(data.get("id")) is int and data["id"] > 0 and isinstance(data.get("username"), str) and data["username"]:
        out["account_lookup"] = "ACCOUNT_RETURNED"
        out["credential"] = "KEY_ACCEPTED_FOR_LOOKUP"
        out["kudos_state"] = _amount_state(data.get("kudos"))
        # Never output username, id, contact, worker data, raw payload.
    elif client.results["horde_account"]["status"] == "METADATA_RECEIVED":
        client.results["horde_account"]["status"] = "INVALID_SCHEMA"
    elif client.results["horde_account"]["status"] == "NOT_FOUND":
        out["account_lookup"] = "NOT_FOUND_REPORTED"
    return out


def _gemini(client: BudgetedMetadata, key: str, env: Mapping[str, str]) -> dict:
    out = {"credential": "MISSING", "structured_multimodal": "NOT_TESTED", "semantic_accuracy": "NOT_TESTED"}
    if not key:
        return out
    out["credential"] = "PRESENT_UNVERIFIED"
    primary = (env.get("CY_PROVIDER_IMAGE_QA_MODEL", "").strip() or env.get("GEMINI_MODEL", "").strip() or PRIMARY_QA_MODEL)
    fallback = FALLBACK_QA_MODEL if primary == PRIMARY_QA_MODEL else None
    data = client.get("gemini_catalog", key)
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) > 1000 or not all(isinstance(row, dict) and type(row.get("id")) is str for row in rows):
        if client.results["gemini_catalog"]["status"] == "METADATA_RECEIVED":
            client.results["gemini_catalog"]["status"] = "INVALID_SCHEMA"
        return out
    # Google OpenAI-compatible catalog IDs may be resource names, e.g.
    # models/gemini-3.8-flash. Remove only one exact, case-sensitive prefix.
    # Reject ambiguous duplicates after normalization; never echo raw IDs.
    raw_ids = [row["id"] for row in rows]
    ids = {raw.removeprefix("models/") for raw in raw_ids}
    if (len(ids) != len(rows) or any(not model_id or model_id.startswith("models/")
                                   or model_id != model_id.strip() for model_id in ids)):
        client.results["gemini_catalog"]["status"] = "INVALID_SCHEMA"
        return out
    out["credential"] = "CATALOG_ACCESS_REPORTED"
    out["reviewed_ids_listed"] = [x for x in GEMINI_REVIEWED_IDS if x in ids]
    out["other_ids_count"] = len(ids.difference(GEMINI_REVIEWED_IDS))
    out["catalog_prefixed_ids_count"] = sum(raw.startswith("models/") for raw in raw_ids)
    out["effective_primary_is_default"] = primary == PRIMARY_QA_MODEL
    # Normalize comparison only. Preserve exact production default/fallback selection.
    out["effective_primary_listed"] = primary.removeprefix("models/") in ids
    out["effective_fallback_listed"] = fallback in ids if fallback else None
    out["catalog_scope"] = "RETURNED_PAGE_ONLY"
    return out


def metadata_report(transport: Callable[[str, str], Response], env: Mapping[str, str], providers=PROVIDERS) -> dict:
    if not providers or len(set(providers)) != len(providers) or not set(providers) <= set(PROVIDERS):
        raise ProbeFailure("REQUEST_BLOCKED")
    client = BudgetedMetadata(transport)
    result = {}
    for name in PROVIDERS:
        if name not in providers:
            continue
        key = _credential(env, name)
        if name == "pollinations":
            result[name] = _pollinations(client, key)
        elif name == "horde":
            result[name] = _horde(client, key)
        else:
            result[name] = _gemini(client, key, env)
    return {"schema_version": 1, "mode": "METADATA_ONLY", "providers": result,
            "requests": client.results, "request_attempts": len(client.attempted),
            "request_limit": MAX_REQUESTS, "generation_requests": 0, "qa_requests": 0,
            "production_changes": False}


def qa_contract_shape(body: bytes) -> str:
    """Offline-only fixture evaluator: tests wire shape, not semantic quality.

    No transport calls this function. Exact production keys are checked by tests.
    It must not be used as a replacement for production semantic QA.
    """
    try:
        obj = _decode(body)
        choices = obj.get("choices") if isinstance(obj, dict) else None
        if not isinstance(choices, list) or len(choices) != 1:
            return "INVALID_CONTRACT"
        choice = choices[0]
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            return "INVALID_CONTRACT"
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("refusal") or type(message.get("content")) is not str:
            return "INVALID_CONTRACT"
        parsed = _decode(message["content"].encode("utf-8"))
        checks = parsed.get("checks") if isinstance(parsed, dict) and set(parsed) == {"checks"} else None
        if not isinstance(checks, dict) or set(checks) != set(QA_CHECK_KEYS) or any(type(v) is not bool for v in checks.values()):
            return "INVALID_CONTRACT"
        return "SHAPE_VALID_NOT_SEMANTIC_ACCEPTANCE"
    except (ProbeFailure, ValueError, UnicodeError, RecursionError):
        return "INVALID_CONTRACT"


def offline_plan() -> dict:
    return {"schema_version": 1, "mode": "OFFLINE_PLAN", "request_attempts": 0,
            "metadata_routes": [{"name": name, "method": "GET", "host": host, "path": path}
                                for name, (host, path, _auth) in ROUTES.items()],
            "limits": {"requests": MAX_REQUESTS, "request_deadline_seconds": REQUEST_DEADLINE,
                       "sum_of_request_alarms_seconds": MAX_WALL_SECONDS, "external_supervisor_seconds": 60, "response_bytes": MAX_BODY},
            "paid_operations": "NOT_IMPLEMENTED_REQUIRES_SEPARATE_AUTHORIZATION",
            "generation_requests": 0, "qa_requests": 0, "production_changes": False,
            "qa_check_keys": list(QA_CHECK_KEYS)}


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        # argparse normally echoes unknown argument values; do not risk doing so.
        self.exit(2, "INVALID_PROBE_ARGUMENTS\n")


def main(argv=None) -> int:
    parser = SafeArgumentParser(description=__doc__)
    parser.add_argument("--live-metadata", action="store_true")
    parser.add_argument("--acknowledge-read-only", action="store_true")
    parser.add_argument("--provider", action="append", choices=PROVIDERS)
    args = parser.parse_args(argv)
    if not args.live_metadata:
        print(json.dumps(offline_plan(), sort_keys=True))
        return 0
    if not args.acknowledge_read_only or not _deadline_supported() or signal.getitimer(signal.ITIMER_REAL)[0] > 0:
        print(json.dumps({"mode": "BLOCKED", "reason": "EXPLICIT_ACK_AND_LINUX_DEADLINE_REQUIRED", "request_attempts": 0}))
        return 2
    providers = tuple(args.provider or PROVIDERS)
    if len(set(providers)) != len(providers):
        print(json.dumps({"mode": "BLOCKED", "reason": "DUPLICATE_PROVIDER", "request_attempts": 0}))
        return 2
    try:
        report = metadata_report(_https_get, os.environ, providers)
    except Exception:
        # Suppress traceback, paths, exception text and environment.
        print(json.dumps({"mode": "FAILED", "reason": "INTERNAL_PROBE_ERROR", "request_attempts": "UNKNOWN"}))
        return 2
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0  # execution success only; per-route statuses carry capability evidence


if __name__ == "__main__":
    sys.exit(main())
