"""Pollinations R1.1 metadata-only probe. No generation entry point.

Uses the accepted production preflight and the existing capability-probe
HTTPS transport. No credentials are read by the offline plan.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
from stat import S_ISREG
import sys

ROOT = Path(__file__).resolve().parents[2]
SECRET_REF = "POLLINATIONS_TOKEN"
ORIGIN = "https://gen.pollinations.ai"
MODEL = "tongyi-mai/z-image-turbo"
PRICE = Decimal("0.004")
ROUTES = (
    ("pollinations_key", ORIGIN + "/account/key"),
    ("pollinations_catalog", ORIGIN + "/v1/models?source=official&category=image&limit=100"),
    ("pollinations_balance", ORIGIN + "/account/balance"),
)
PROVENANCE = {
    "tools/provider_capability_probe/probe.py": "d006ae7642b908ffbe519545d4ade114875cbf98",
    "world_en/pollinations_quest.py": "bfe880717089347f2f45b7142ef954cd04d9994f",
    "world_en/imagegen.py": "19b8a00ed19d2486ceb423a61151f1e19b4ff056",
    "world_en/__init__.py": "35ac754b37c229403db824d436517c300b0d8a01",
}
REASONS = frozenset({
    "quest_key_not_qualified", "account_usage_required", "model_permission_rejected",
    "invalid_metadata", "key_budget_insufficient", "model_not_qualified",
    "model_price_changed", "quest_balance_unavailable", "paid_balance_not_zero",
    "quest_balance_insufficient", "authentication_rejected", "financial_gate_rejected",
    "permission_rejected", "rate_limited", "server_error", "submission_rejected",
    "expiry_unqualified", "route_blocked", "transport_failed", "provenance_failed",
    "execution_guard_failed", "credential_format_rejected", "offline_plan",
    "metadata_preflight_passed", "internal_failure",
})


def _base_report():
    return {
        "schema_version": 1, "mode": "METADATA_ONLY", "verdict": "BLOCKED",
        "reason": "internal_failure", "credential_source": SECRET_REF,
        "model": MODEL, "required_price_pollen": "0.004", "request_limit": 3,
        "request_attempts": 0, "requests": {}, "generation_requests": 0,
        "production_changes": False, "valid_secret_key": "NOT_VERIFIED",
        "quest_only": "NOT_VERIFIED", "account_usage": "NOT_VERIFIED",
        "model_permission": "NOT_VERIFIED", "byop": "NOT_VERIFIED",
        "expiry": "NOT_REPORTED", "key_budget": "NOT_VERIFIED",
        "quest_balance": "NOT_VERIFIED", "paid_balance": "NOT_VERIFIED",
        "key_preflight": "NOT_VERIFIED", "model_eligibility_and_price": "NOT_VERIFIED",
        "balance_preflight": "NOT_VERIFIED", "auto_top_up": "NOT_VERIFIED",
        "financial_obligations": "NOT_VERIFIED", "dashboard_key_identity": "NOT_VERIFIED",
        "generation_quality": "NOT_TESTED", "activation": "NOT_PERFORMED",
    }


def _amount_state(quest, value):
    try:
        amount = quest._amount(value)
    except quest.Refusal:
        return "UNKNOWN"
    if amount < 0:
        return "NEGATIVE"
    if amount == 0:
        return "ZERO"
    return "AT_LEAST_PRICE" if amount >= PRICE else "BELOW_PRICE"


def _expiry(data, now):
    # The reviewed /account/key contract supplies expiresAt (ISO 8601 or
    # null) and expiresIn (seconds or null). Never emit timestamps or IDs.
    if "expiresAt" not in data and "expiresIn" not in data:
        return "NOT_REPORTED"
    if "expiresAt" not in data or "expiresIn" not in data:
        return "INVALID_OR_EXPIRED"
    at, seconds = data["expiresAt"], data["expiresIn"]
    if at is None and seconds is None:
        return "NEVER_REPORTED"
    if type(at) is not str or len(at) > 64 or type(seconds) is not int or seconds <= 0:
        return "INVALID_OR_EXPIRED"
    try:
        expiry = datetime.fromisoformat(at.replace("Z", "+00:00"))
        if expiry.tzinfo is None or expiry <= now:
            return "INVALID_OR_EXPIRED"
        # Allow clock/transport skew but reject contradictory metadata.
        if abs((expiry - now).total_seconds() - seconds) > 120:
            return "INVALID_OR_EXPIRED"
    except (ValueError, OverflowError, TypeError):
        return "INVALID_OR_EXPIRED"
    return "ACTIVE_REPORTED"


def _key_report(quest, out, data, now):
    out["valid_secret_key"] = "YES" if data.get("valid") is True and data.get("type") == "secret" else "NOT_VERIFIED"
    out["quest_only"] = {True: "YES", False: "NO"}.get(data.get("questPollenOnly"), "NOT_VERIFIED") if type(data.get("questPollenOnly")) is bool else "NOT_VERIFIED"
    out["byop"] = "ABSENT_REPORTED" if "byopApp" in data and data["byopApp"] is None else "NOT_VERIFIED"
    perms = data.get("permissions")
    if isinstance(perms, dict):
        account, models = perms.get("account"), perms.get("models", False)
        if isinstance(account, list) and all(type(x) is str for x in account):
            out["account_usage"] = "YES" if "usage" in account else "NO"
        if models is None:
            out["model_permission"] = "ALL_REPORTED"
        elif isinstance(models, list) and all(type(x) is str for x in models):
            out["model_permission"] = "YES" if {"image", MODEL} & set(models) else "NO"
    if "pollenBudget" in data:
        out["key_budget"] = "UNBUDGETED_USES_ACCOUNT" if data["pollenBudget"] is None else _amount_state(quest, data["pollenBudget"])
    if "byopApp" not in data:
        raise quest.Refusal("invalid_metadata")
    out["expiry"] = _expiry(data, now)
    if out["expiry"] == "INVALID_OR_EXPIRED":
        raise quest.Refusal("expiry_unqualified")


def _balance_report(quest, out, data):
    account = data.get("accountBalance")
    if isinstance(account, dict):
        out["quest_balance"] = _amount_state(quest, account.get("tier"))
        paid = _amount_state(quest, account.get("paid"))
        out["paid_balance"] = "ZERO" if paid == "ZERO" else "UNKNOWN" if paid == "UNKNOWN" else "NONZERO"
        if out["key_budget"] != "UNBUDGETED_USES_ACCOUNT":
            out["key_budget"] = _amount_state(quest, data.get("balance"))


def metadata_report(quest, transport, token, *, now=None):
    """The real production _preflight, restricted to three metadata routes.

    Transport takes (fixed route name, token); the existing probe implements
    HTTPS GET, TLS, response caps, no redirects and per-route Linux alarms.
    No call to QuestClient.generate or production _get is made.
    """
    out = _base_report()
    if (not isinstance(token, str) or len(token) > 4096
            or re.fullmatch(r"sk_[A-Za-z0-9_-]+", token) is None):
        out["reason"] = "credential_format_rejected"
        return out
    now = now or datetime.now(timezone.utc)

    class MetadataClient(quest.QuestClient):
        def _json(self, url, headers, timeout):
            index = out["request_attempts"]
            if index >= len(ROUTES) or url != ROUTES[index][1] or headers != {"Authorization": "Bearer " + token}:
                raise quest.Refusal("route_blocked")
            name = ROUTES[index][0]
            out["request_attempts"] += 1  # reserve before transport, no retry
            out["requests"][name] = "ATTEMPTED"
            if index == 1:
                out["key_preflight"] = "PASS"
            if index == 2:
                out["model_eligibility_and_price"] = "PASS"
            try:
                response = transport(name, token)
                status = response.status
                if type(status) is not int or not 100 <= status <= 599:
                    raise quest.Refusal("invalid_metadata")
                if status != 200:
                    out["requests"][name] = "HTTP_REJECTED"
                    raise quest.Refusal(quest._status(status))
                if (not isinstance(response.content_type, str)
                        or response.content_type.split(";", 1)[0].strip().lower() != "application/json"
                        or type(response.body) is not bytes or len(response.body) > quest.MAX_METADATA):
                    raise quest.Refusal("invalid_metadata")
                # Match production strict JSON/Decimal decoding, including duplicates.
                data = json.loads(response.body, object_pairs_hook=quest._unique,
                                  parse_float=Decimal, parse_constant=lambda _: (_ for _ in ()).throw(quest.Refusal("invalid_metadata")))
                if not isinstance(data, dict):
                    raise quest.Refusal("invalid_metadata")
                out["requests"][name] = "METADATA_RECEIVED"
                if index == 0:
                    _key_report(quest, out, data, now)
                elif index == 2:
                    _balance_report(quest, out, data)
                return data
            except quest.Refusal:
                if out["requests"][name] == "ATTEMPTED":
                    out["requests"][name] = "INVALID_METADATA"
                raise
            except (ValueError, UnicodeError, RecursionError):
                out["requests"][name] = "INVALID_METADATA"
                raise quest.Refusal("invalid_metadata") from None
            except Exception:
                out["requests"][name] = "TRANSPORT_FAILED"
                raise quest.Refusal("transport_failed") from None

    try:
        MetadataClient()._preflight({"Authorization": "Bearer " + token}, 8)
        if out["request_attempts"] != 3 or out["key_preflight"] != "PASS" or out["model_eligibility_and_price"] != "PASS":
            raise quest.Refusal("route_blocked")
        out["balance_preflight"] = "PASS"
        out["verdict"] = "PREFLIGHT_PASS_ACCOUNT_GATES_PENDING"
        out["reason"] = "metadata_preflight_passed"
    except quest.Refusal as exc:
        out["reason"] = exc.args[0] if len(exc.args) == 1 and type(exc.args[0]) is str and exc.args[0] in REASONS else "internal_failure"
    except Exception:
        out["reason"] = "internal_failure"
    return out


def _provenance_ok(root=ROOT):
    for path, expected in PROVENANCE.items():
        data = (root / path).read_bytes()
        if hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest() != expected:
            return False
    return True


def _execution_ok(env, expected):
    return (re.fullmatch(r"[0-9a-f]{40}", expected or "") is not None
            and env.get("GITHUB_REPOSITORY") == "maximovavs/vaybometer-bot"
            and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_SHA") == expected
            and env.get("GITHUB_RUN_ATTEMPT") == "1"
            and env.get("POLLINATIONS_QUEST_ENABLED", "0") in ("", "0"))


def _load_exact_module(name, path):
    # Avoid package __init__ hooks and ambient module search paths.
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    if spec is None or spec.loader is None:
        raise RuntimeError("module unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Fixed schema, no free-form strings or raw amounts/IDs in the report.
AMOUNT_STATES = {"NOT_VERIFIED", "UNKNOWN", "NEGATIVE", "ZERO", "BELOW_PRICE", "AT_LEAST_PRICE"}
ENUMS = {
    "mode": {"METADATA_ONLY", "OFFLINE_PLAN"},
    "verdict": {"BLOCKED", "NOT_EXECUTED", "PREFLIGHT_PASS_ACCOUNT_GATES_PENDING"},
    "reason": REASONS,
    "valid_secret_key": {"NOT_VERIFIED", "YES"},
    "quest_only": {"NOT_VERIFIED", "YES", "NO"},
    "account_usage": {"NOT_VERIFIED", "YES", "NO"},
    "model_permission": {"NOT_VERIFIED", "YES", "NO", "ALL_REPORTED"},
    "byop": {"NOT_VERIFIED", "ABSENT_REPORTED"},
    "expiry": {"NOT_REPORTED", "NEVER_REPORTED", "ACTIVE_REPORTED", "INVALID_OR_EXPIRED"},
    "key_budget": AMOUNT_STATES | {"UNBUDGETED_USES_ACCOUNT"},
    "quest_balance": AMOUNT_STATES,
    "paid_balance": {"NOT_VERIFIED", "UNKNOWN", "ZERO", "NONZERO"},
    "key_preflight": {"NOT_VERIFIED", "PASS"},
    "model_eligibility_and_price": {"NOT_VERIFIED", "PASS"},
    "balance_preflight": {"NOT_VERIFIED", "PASS"},
}
ROUTE_STATES = {"METADATA_RECEIVED", "HTTP_REJECTED", "INVALID_METADATA", "TRANSPORT_FAILED"}


def validate_report(out):
    """Independent allowlist check before serialization or artifact upload."""
    if type(out) is not dict or set(out) != set(_base_report()):
        return False
    for k, expected in _base_report().items():
        if k in ENUMS:
            if type(out[k]) is not str or out[k] not in ENUMS[k]:
                return False
        elif k not in {"requests", "request_attempts"}:
            if type(out[k]) is not type(expected) or out[k] != expected:
                return False
    n, calls = out["request_attempts"], out["requests"]
    if (type(n) is not int or not 0 <= n <= 3 or type(calls) is not dict
            or set(calls) != {name for name, _ in ROUTES[:n]}
            or any(type(v) is not str or v not in ROUTE_STATES for v in calls.values())):
        return False
    if any(calls[name] != "METADATA_RECEIVED" for name, _ in ROUTES[:max(0, n-1)]):
        return False
    if (out["key_preflight"] == "PASS") != (n >= 2) or (out["model_eligibility_and_price"] == "PASS") != (n == 3):
        return False
    passed = out["verdict"] == "PREFLIGHT_PASS_ACCOUNT_GATES_PENDING"
    if passed != (out["balance_preflight"] == "PASS"):
        return False
    if passed:
        return (n == 3 and out["reason"] == "metadata_preflight_passed"
                and all(v == "METADATA_RECEIVED" for v in calls.values())
                and out["mode"] == "METADATA_ONLY" and out["valid_secret_key"] == "YES"
                and out["quest_only"] == "YES" and out["account_usage"] == "YES"
                and out["byop"] == "ABSENT_REPORTED"
                and out["model_permission"] in {"YES", "ALL_REPORTED"}
                and out["key_budget"] in {"UNBUDGETED_USES_ACCOUNT", "AT_LEAST_PRICE"}
                and out["quest_balance"] == "AT_LEAST_PRICE" and out["paid_balance"] == "ZERO"
                and out["expiry"] != "INVALID_OR_EXPIRED")
    if out["verdict"] == "NOT_EXECUTED":
        return out["mode"] == "OFFLINE_PLAN" and out["reason"] == "offline_plan" and n == 0
    return out["mode"] == "METADATA_ONLY" and out["reason"] not in {"offline_plan", "metadata_preflight_passed"}


def validate_report_file(raw, report):
    """Secret-free second-stage validation. Only fixed report fields survive."""
    def unique(pairs):
        data = {}
        for key, value in pairs:
            if key in data:
                raise ValueError("invalid report")
            data[key] = value
        return data

    info = raw.lstat()
    if not S_ISREG(info.st_mode) or not 0 < info.st_size <= 65536:
        raise ValueError("invalid report")
    content = raw.read_bytes()
    if len(content) != info.st_size or len(content) > 65536:
        raise ValueError("invalid report")
    data = json.loads(content.decode("utf-8"), object_pairs_hook=unique)
    if not validate_report(data) or data["mode"] != "METADATA_ONLY":
        raise ValueError("invalid report")
    with report.open("x", encoding="utf-8") as output:
        json.dump(data, output, sort_keys=True, indent=2, allow_nan=False)
        output.write("\n")
    raw.unlink()
    return data["verdict"]


def main(argv=None):
    # Exact arguments only; never echo an untrusted argument or traceback.
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--validate-report"]:
        try:
            folder = Path(os.environ["RUNNER_TEMP"]) / "cyprus-provider-capability"
            verdict = validate_report_file(folder / "quest-raw.json", folder / "report.json")
        except Exception:
            print("QUEST_METADATA_REPORT_REJECTED", file=sys.stderr)
            return 2
        print("QUEST_METADATA_REPORT_ALLOWLIST_PASS")
        print("Quest metadata verdict:", verdict)
        return 0  # report acceptance, not financial or generation acceptance
    out = _base_report()
    if not args:
        out.update(mode="OFFLINE_PLAN", verdict="NOT_EXECUTED", reason="offline_plan")
    elif (len(args) != 4 or args[:3] != ["--live-metadata", "--acknowledge-read-only", "--expected-sha"]
          or not _execution_ok(os.environ, args[3])):
        out["reason"] = "execution_guard_failed"
    else:
        try:
            if not _provenance_ok():
                out["reason"] = "provenance_failed"
            else:
                probe = _load_exact_module("_vaybometer_reviewed_metadata_transport", "tools/provider_capability_probe/probe.py")
                quest = _load_exact_module("_vaybometer_reviewed_quest", "world_en/pollinations_quest.py")
                if (not probe._deadline_supported() or probe.signal.getitimer(probe.signal.ITIMER_REAL)[0] > 0
                        or any(probe.ROUTES.get(name) != ("gen.pollinations.ai", url[len(ORIGIN):], "bearer") for name, url in ROUTES)
                        or quest.MODEL != MODEL or quest.PRICE != PRICE):
                    out["reason"] = "provenance_failed"
                else:
                    out = metadata_report(quest, probe._https_get, os.environ.get(SECRET_REF, ""))
        except Exception:
            out["reason"] = "internal_failure"
    if not validate_report(out):
        print('{"verdict":"BLOCKED","reason":"report_validation_failed"}')
        return 2
    print(json.dumps(out, sort_keys=True, allow_nan=False))
    return 0 if out["verdict"] in ("NOT_EXECUTED", "PREFLIGHT_PASS_ACCOUNT_GATES_PENDING") else 2


if __name__ == "__main__":
    sys.exit(main())
