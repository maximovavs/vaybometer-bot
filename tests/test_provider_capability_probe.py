"""Offline-only probe tests. Never use os.environ credentials or real transport."""
from __future__ import annotations

import ast
import contextlib
import io
import json
from pathlib import Path
import ssl
import unittest
from unittest.mock import patch, Mock

from tools.provider_capability_probe import probe as p

FAKE = {"POLLINATIONS_TOKEN": "sk_fixture_private_value", "STABLE_HORDE_API_KEY": "fixture_horde_secret", "GEMINI_API_KEY": "fixture_gemini_secret"}
LEAK = "PRIVATE_PROVIDER_RESPONSE"


def response(data, status=200, content_type="application/json"):
    return p.Response(status, json.dumps(data).encode(), content_type)


def successful_fixtures():
    return {
        "pollinations_key": response({"valid": True, "type": "secret", "permissions": {"models": ["image"], "account": ["usage"]}, "pollenBudget": 1.2, "id": LEAK, "name": LEAK}),
        "pollinations_balance": response({"balance": 1.2, "accountBalance": {"total": 50}, "name": LEAK}),
        "pollinations_catalog": response({"data": [{"id": p.POLLINATIONS_MODEL, "supported_endpoints": ["/image/{prompt}"]}, {"id": LEAK}]}),
        "horde_account": response({"id": 1234567, "username": LEAK, "kudos": 42, "contact": LEAK}),
        "gemini_catalog": response({"data": [{"id": p.PRIMARY_QA_MODEL}, {"id": p.FALLBACK_QA_MODEL}, {"id": LEAK}]}),
    }


class FakeTransport:
    def __init__(self, fixtures=None):
        self.fixtures = successful_fixtures() if fixtures is None else fixtures
        self.calls = []

    def __call__(self, route, key):
        self.calls.append((route, key))
        item = self.fixtures[route]
        if isinstance(item, Exception):
            raise item
        return item


class MetadataTests(unittest.TestCase):
    def report(self, fixtures=None, env=None, providers=p.PROVIDERS):
        transport = FakeTransport(fixtures)
        result = p.metadata_report(transport, FAKE if env is None else env, providers)
        self.assertEqual(result["request_attempts"], len(transport.calls))
        self.assertEqual(result["generation_requests"], 0)
        self.assertEqual(result["qa_requests"], 0)
        self.assertFalse(result["production_changes"])
        self.assertLessEqual(len(transport.calls), 5)
        encoded = json.dumps(result)
        for secret in (*FAKE.values(), LEAK, "1234567"):
            self.assertNotIn(secret, encoded)
        return result, transport

    def test_all_successful_metadata_not_generation(self):
        report, t = self.report()
        self.assertEqual([r for r, _ in t.calls], list(p.ROUTES))
        self.assertEqual(len(t.calls), 5)
        a, b, c = (report["providers"][x] for x in p.PROVIDERS)
        self.assertEqual(a["credential"], "SECRET_KEY_VALID_REPORTED")
        self.assertEqual(a["candidate_model_permission"], "ALLOWED_REPORTED")
        self.assertEqual(a["candidate_image_route_advertised"], "YES")
        self.assertEqual(a["visible_balance"], "POSITIVE")
        self.assertEqual(b["credential"], "KEY_ACCEPTED_FOR_LOOKUP")
        self.assertEqual(c["reviewed_ids_listed"], [p.PRIMARY_QA_MODEL, p.FALLBACK_QA_MODEL])
        self.assertTrue(c["effective_primary_listed"])
        self.assertTrue(c["effective_fallback_listed"])
        self.assertEqual(c["other_ids_count"], 1)
        self.assertEqual(c["structured_multimodal"], "NOT_TESTED")
        self.assertEqual(a["generation"], "NOT_TESTED")

    def test_missing_credentials_zero_calls(self):
        result, t = self.report(env={})
        self.assertEqual(t.calls, [])
        self.assertEqual({x["credential"] for x in result["providers"].values()}, {"MISSING"})

    def test_blank_alias_precedence(self):
        env = {"POLLINATIONS_TOKEN": "   ", "POLLINATIONS_API_KEY": "sk_alias", "POLLINATIONS_KEY": "sk_ignore", "STABLE_HORDE_API_KEY": "", "HORDE_API_KEY": "horde_alias"}
        _, t = self.report(env=env)
        self.assertEqual(t.calls, [("horde_account", "horde_alias")])
        env["POLLINATIONS_TOKEN"] = ""
        _, t = self.report(env=env)
        self.assertEqual(t.calls, [(r, "sk_alias") for r in list(p.ROUTES)[:3]] + [("horde_account", "horde_alias")])

    def test_legacy_configured_key_selected_no_fallback(self):
        fixtures = successful_fixtures()
        fixtures["pollinations_key"] = response({"secret": LEAK}, 401)
        fixtures["horde_account"] = response({"secret": LEAK}, 401)
        result, t = self.report(fixtures)
        self.assertEqual([x[0] for x in t.calls], ["pollinations_key", "horde_account", "gemini_catalog"])
        self.assertEqual(result["requests"]["pollinations_key"]["status"], "AUTH_REJECTED")
        self.assertEqual(result["requests"]["horde_account"]["status"], "AUTH_REJECTED")
        self.assertNotIn("0000000000", [x[1] for x in t.calls])

    def test_explicit_anonymous_not_sent(self):
        result, t = self.report(env={"STABLE_HORDE_API_KEY": "0000000000"}, providers=("horde",))
        self.assertEqual(t.calls, [])
        self.assertEqual(result["providers"]["horde"]["credential"], "ANONYMOUS_CONFIGURED_NO_PROBE")

    def test_publishable_app_key_not_sent(self):
        result, t = self.report(env={"POLLINATIONS_TOKEN": "pk_fixture"}, providers=("pollinations",))
        self.assertEqual(t.calls, [])
        self.assertEqual(result["providers"]["pollinations"]["credential"], "APP_KEY_NOT_GENERATION_CREDENTIAL")

    def test_explicit_provider_subset(self):
        _, t = self.report(providers=("gemini",))
        self.assertEqual(t.calls, [("gemini_catalog", FAKE["GEMINI_API_KEY"])])

    def test_invalid_provider_rejected(self):
        t = FakeTransport()
        for selection in ((), ("horde", "horde"), ("other",)):
            with self.assertRaises(p.ProbeFailure):
                p.metadata_report(t, FAKE, selection)
        self.assertEqual(t.calls, [])

    def test_header_injection_blocked(self):
        result, t = self.report(env={"GEMINI_API_KEY": "x\r\nAuthorization: y"}, providers=("gemini",))
        self.assertEqual(t.calls, [])
        self.assertEqual(result["requests"]["gemini_catalog"]["status"], "INVALID_CREDENTIAL_FORMAT")

    def test_pollinations_public_catalog_cannot_establish_key_validity(self):
        f = successful_fixtures()
        f["pollinations_key"] = response({"data": [{"id": p.POLLINATIONS_MODEL}]})
        result, t = self.report(f, providers=("pollinations",))
        self.assertEqual([x[0] for x in t.calls], ["pollinations_key"])
        self.assertEqual(result["requests"]["pollinations_key"]["status"], "INVALID_SCHEMA")
        self.assertNotEqual(result["providers"]["pollinations"]["credential"], "SECRET_KEY_VALID_REPORTED")

    def test_pollinations_false_or_nonboolean_validity(self):
        for value in (False, 1, "true", None):
            f = successful_fixtures()
            f["pollinations_key"] = response({"valid": value, "type": "secret"})
            result, t = self.report(f, providers=("pollinations",))
            self.assertEqual(len(t.calls), 1)
            self.assertNotEqual(result["providers"]["pollinations"]["credential"], "SECRET_KEY_VALID_REPORTED")

    def test_pollinations_unbudgeted_null_not_infinite_balance(self):
        f = successful_fixtures()
        f["pollinations_key"] = response({"valid": True, "type": "secret", "permissions": {"models": None, "account": None}, "pollenBudget": None})
        f["pollinations_balance"] = response({}, 403)
        result, _ = self.report(f, providers=("pollinations",))
        row = result["providers"]["pollinations"]
        self.assertEqual(row["remaining_key_budget"], "UNBUDGETED_USES_ACCOUNT")
        self.assertEqual(row["visible_balance"], "UNKNOWN")
        self.assertEqual(row["account_usage_permission"], "ABSENT")
        self.assertEqual(row["candidate_model_permission"], "ALLOWED_REPORTED")
        self.assertEqual(result["requests"]["pollinations_balance"]["status"], "ACCESS_DENIED")

    def test_pollinations_scope_denied_and_zero_balance(self):
        f = successful_fixtures()
        f["pollinations_key"] = response({"valid": True, "type": "secret", "permissions": {"models": ["text"], "account": []}, "pollenBudget": 0})
        f["pollinations_balance"] = response({"balance": 0})
        result, _ = self.report(f, providers=("pollinations",))
        row = result["providers"]["pollinations"]
        self.assertEqual(row["candidate_model_permission"], "NOT_LISTED_IN_PERMISSION")
        self.assertEqual(row["remaining_key_budget"], "NONPOSITIVE")
        self.assertEqual(row["visible_balance"], "NONPOSITIVE")

    def test_pollinations_missing_scopes_not_unrestricted(self):
        f = successful_fixtures()
        f["pollinations_key"] = response({"valid": True, "type": "secret", "permissions": {}, "pollenBudget": True})
        result, _ = self.report(f, providers=("pollinations",))
        row = result["providers"]["pollinations"]
        self.assertEqual(row["candidate_model_permission"], "UNKNOWN")
        self.assertEqual(row["account_usage_permission"], "UNKNOWN")
        self.assertEqual(row["remaining_key_budget"], "UNKNOWN")

    def test_catalog_absent_not_definitive_model_unavailable(self):
        f = successful_fixtures()
        f["pollinations_catalog"] = response({"data": [{"id": LEAK}]})
        result, _ = self.report(f, providers=("pollinations",))
        self.assertEqual(result["providers"]["pollinations"]["candidate_catalog_presence"], "NOT_IN_RETURNED_PAGE")

    def test_catalog_missing_capability_not_inferred(self):
        f = successful_fixtures()
        f["pollinations_catalog"] = response({"data": [{"id": p.POLLINATIONS_MODEL}]})
        result, _ = self.report(f, providers=("pollinations",))
        self.assertEqual(result["providers"]["pollinations"]["candidate_image_route_advertised"], "UNKNOWN")

    def test_duplicate_catalog_candidate_invalid(self):
        f = successful_fixtures()
        f["pollinations_catalog"] = response({"data": [{"id": p.POLLINATIONS_MODEL}, {"id": p.POLLINATIONS_MODEL}]})
        result, _ = self.report(f, providers=("pollinations",))
        self.assertEqual(result["requests"]["pollinations_catalog"]["status"], "INVALID_SCHEMA")

    def test_horde_http_200_non_account_rejected(self):
        for account in ({"id": True, "username": LEAK}, {"id": 0, "username": LEAK}, {"id": 1}, {"message": LEAK}):
            f = successful_fixtures()
            f["horde_account"] = response(account)
            result, _ = self.report(f, providers=("horde",))
            self.assertEqual(result["requests"]["horde_account"]["status"], "INVALID_SCHEMA")
            self.assertEqual(result["providers"]["horde"]["account_lookup"], "NOT_TESTED")

    def test_horde_and_gemini_status_classification_no_retry(self):
        cases = {401: "AUTH_REJECTED", 403: "ACCESS_DENIED", 402: "PAYMENT_REQUIRED", 404: "NOT_FOUND", 429: "RATE_LIMITED", 503: "UPSTREAM_UNAVAILABLE", 302: "REDIRECT_BLOCKED", 400: "HTTP_ERROR"}
        for route, provider in (("horde_account", "horde"), ("gemini_catalog", "gemini")):
            for code, expected in cases.items():
                f = {route: response({"error": LEAK}, code)}
                result, t = self.report(f, providers=(provider,))
                self.assertEqual(result["requests"][route]["status"], expected)
                self.assertEqual(len(t.calls), 1)

    def test_gemini_override_no_auto_fallback_no_echo(self):
        env = {**FAKE, "CY_PROVIDER_IMAGE_QA_MODEL": LEAK, "GEMINI_MODEL": p.PRIMARY_QA_MODEL}
        result, _ = self.report(env=env, providers=("gemini",))
        row = result["providers"]["gemini"]
        self.assertFalse(row["effective_primary_is_default"])
        self.assertTrue(row["effective_primary_listed"])
        self.assertIsNone(row["effective_fallback_listed"])
        self.assertEqual(row["structured_multimodal"], "NOT_TESTED")

    def test_gemini_duplicate_ids_invalid(self):
        f = {"gemini_catalog": response({"data": [{"id": "same"}, {"id": "same"}]})}
        result, _ = self.report(f, providers=("gemini",))
        self.assertEqual(result["requests"]["gemini_catalog"]["status"], "INVALID_SCHEMA")

    def test_gemini_prefixed_catalog_recognizes_exact_defaults(self):
        ids = ["models/" + p.PRIMARY_QA_MODEL, "models/" + p.FALLBACK_QA_MODEL, "models/" + LEAK]
        result, t = self.report({"gemini_catalog": response({"data": [{"id": x} for x in ids]})}, providers=("gemini",))
        row = result["providers"]["gemini"]
        self.assertEqual(row["reviewed_ids_listed"], [p.PRIMARY_QA_MODEL, p.FALLBACK_QA_MODEL])
        self.assertTrue(row["effective_primary_listed"])
        self.assertTrue(row["effective_fallback_listed"])
        self.assertEqual(row["other_ids_count"], 1)
        self.assertEqual(row["catalog_prefixed_ids_count"], 3)
        self.assertEqual(row["structured_multimodal"], "NOT_TESTED")
        self.assertEqual(t.calls, [("gemini_catalog", FAKE["GEMINI_API_KEY"])])
        self.assertEqual(set(result["providers"]), {"gemini"})

    def test_gemini_synthetic_68_ids_with_replacements_not_legacy_aliases(self):
        # Synthetic reproduction of the R1 count, NOT the original provider payload.
        ids = ["models/gemini-3.8-flash", "models/gemini-3.5-flash-lite"]
        ids += [f"models/{LEAK}-{i}" for i in range(66)]
        result, _ = self.report({"gemini_catalog": response({"data": [{"id": x} for x in ids]})}, providers=("gemini",))
        row = result["providers"]["gemini"]
        self.assertEqual(set(row["reviewed_ids_listed"]), {"gemini-3.8-flash", "gemini-3.5-flash-lite"})
        self.assertEqual(row["other_ids_count"], 66)
        self.assertEqual(row["catalog_prefixed_ids_count"], 68)
        self.assertFalse(row["effective_primary_listed"])
        self.assertFalse(row["effective_fallback_listed"])
        self.assertEqual(row["semantic_accuracy"], "NOT_TESTED")

    def test_gemini_mixed_prefixes_and_no_fuzzy_identity(self):
        ids = [p.PRIMARY_QA_MODEL, "models/" + p.FALLBACK_QA_MODEL,
               "google/" + p.PRIMARY_QA_MODEL, "Models/" + p.PRIMARY_QA_MODEL,
               "models/" + p.PRIMARY_QA_MODEL + "-preview", "models/" + p.PRIMARY_QA_MODEL.upper()]
        result, _ = self.report({"gemini_catalog": response({"data": [{"id": x} for x in ids]})}, providers=("gemini",))
        row = result["providers"]["gemini"]
        self.assertEqual(row["reviewed_ids_listed"], [p.PRIMARY_QA_MODEL, p.FALLBACK_QA_MODEL])
        self.assertEqual(row["catalog_prefixed_ids_count"], 3)
        self.assertEqual(row["other_ids_count"], 4)

    def test_gemini_canonical_collision_invalid(self):
        for ids in ([p.PRIMARY_QA_MODEL, "models/" + p.PRIMARY_QA_MODEL],
                    [LEAK, "models/" + LEAK]):
            with self.subTest(ids=ids):
                result, _ = self.report({"gemini_catalog": response({"data": [{"id": x} for x in ids]})}, providers=("gemini",))
                self.assertEqual(result["requests"]["gemini_catalog"]["status"], "INVALID_SCHEMA")
                self.assertNotIn("reviewed_ids_listed", result["providers"]["gemini"])

    def test_gemini_empty_nested_or_whitespace_id_rejected(self):
        for raw in ("", "models/", "models/models/" + p.PRIMARY_QA_MODEL, " " + p.PRIMARY_QA_MODEL, "models/ " + p.PRIMARY_QA_MODEL):
            with self.subTest(raw=raw):
                result, _ = self.report({"gemini_catalog": response({"data": [{"id": raw}]})}, providers=("gemini",))
                self.assertEqual(result["requests"]["gemini_catalog"]["status"], "INVALID_SCHEMA")
                self.assertNotIn("reviewed_ids_listed", result["providers"]["gemini"])

    def test_gemini_prefixed_override_does_not_enable_default_fallback(self):
        env = {**FAKE, "CY_PROVIDER_IMAGE_QA_MODEL": "models/" + p.PRIMARY_QA_MODEL}
        result, _ = self.report(env=env, providers=("gemini",))
        row = result["providers"]["gemini"]
        self.assertTrue(row["effective_primary_listed"])
        self.assertFalse(row["effective_primary_is_default"])
        self.assertIsNone(row["effective_fallback_listed"])

    def test_gemini_reviewed_candidates_bare_and_prefixed(self):
        expected = {p.PRIMARY_QA_MODEL, p.FALLBACK_QA_MODEL, "gemini-3.8-flash", "gemini-3.5-flash-lite",
                    "gemini-3.6-flash", "gemini-3.1-flash-lite", "gemini-2.5-flash-lite", "gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"}
        self.assertEqual(set(p.GEMINI_REVIEWED_IDS), expected)
        for prefix in ("", "models/"):
            result, _ = self.report({"gemini_catalog": response({"data": [{"id": prefix + x} for x in sorted(expected)]})}, providers=("gemini",))
            row = result["providers"]["gemini"]
            self.assertEqual(set(row["reviewed_ids_listed"]), expected)
            self.assertEqual(row["other_ids_count"], 0)
            self.assertEqual(row["catalog_prefixed_ids_count"], len(expected) if prefix else 0)

    def test_transport_error_text_never_serialized(self):
        for exc, category in ((TimeoutError(LEAK), "TIMEOUT"), (ssl.SSLError(LEAK), "TLS_ERROR"), (RuntimeError(LEAK), "TRANSPORT_ERROR"), (p.ProbeFailure(LEAK), "TRANSPORT_ERROR"), (p.ProbeFailure([LEAK]), "TRANSPORT_ERROR")):
            result, _ = self.report({"gemini_catalog": exc}, providers=("gemini",))
            self.assertEqual(result["requests"]["gemini_catalog"]["status"], category)

    def test_invalid_json_and_wrong_content_type(self):
        for r, category in ((p.Response(200, b'<html>'), "INVALID_JSON"), (p.Response(200, b'{"data":[],"data":[]}'), "INVALID_JSON"), (p.Response(200, b'{"data":NaN}'), "INVALID_JSON"), (p.Response(200, b'{}', "text/html"), "INVALID_CONTENT_TYPE"), (p.Response(200, b'x'*(p.MAX_BODY+1)), "RESPONSE_TOO_LARGE")):
            result, _ = self.report({"gemini_catalog": r}, providers=("gemini",))
            self.assertEqual(result["requests"]["gemini_catalog"]["status"], category)

    def test_budget_rejects_repeated_route_and_unreviewed_route(self):
        t = FakeTransport()
        client = p.BudgetedMetadata(t)
        client.get("gemini_catalog", "fixture_key")
        for route in ("gemini_catalog", "generation", "https://evil.invalid"):
            with self.assertRaises(p.ProbeFailure):
                client.get(route, "fixture_key")
        self.assertEqual(len(t.calls), 1)

    def test_no_budgeted_key_amount_in_report(self):
        result, _ = self.report()
        self.assertNotIn("1.2", json.dumps(result))
        self.assertNotIn("42", json.dumps(result))


class TransportTests(unittest.TestCase):
    def fake_connection(self, status=200, body=b'{}', headers=None):
        response_obj = Mock()
        response_obj.status = status
        response_obj.read.return_value = body
        h = {"Content-Type": "application/json", "Content-Encoding": "identity", **(headers or {})}
        response_obj.getheader.side_effect = lambda name, default=None: h.get(name, default)
        conn = Mock()
        conn.getresponse.return_value = response_obj
        return conn, response_obj

    def test_transport_fixed_hosts_get_header_auth_no_query_secret(self):
        for route, (host, path, auth) in p.ROUTES.items():
            conn, res = self.fake_connection()
            with patch.object(p.http.client, "HTTPSConnection", return_value=conn) as ctor, patch.object(p, "_deadline", return_value=contextlib.nullcontext()):
                result = p._https_get(route, "fixture_secret")
            self.assertEqual(result.status, 200)
            self.assertEqual(ctor.call_args.args, (host,))
            self.assertEqual(ctor.call_args.kwargs["port"], 443)
            self.assertEqual(ctor.call_args.kwargs["timeout"], p.SOCKET_TIMEOUT)
            self.assertTrue(ctor.call_args.kwargs["context"].check_hostname)
            self.assertEqual(ctor.call_args.kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
            self.assertIsNone(ctor.call_args.kwargs["context"].keylog_filename)
            method, target = conn.request.call_args.args
            self.assertEqual((method, target), ("GET", path))
            self.assertNotIn("fixture_secret", target)
            headers = conn.request.call_args.kwargs["headers"]
            self.assertEqual(headers.get("apikey") if auth == "horde" else headers.get("Authorization"), "fixture_secret" if auth == "horde" else "Bearer fixture_secret")
            conn.close.assert_called_once()
            res.read.assert_called_once_with(p.MAX_BODY + 1)

    def test_transport_redirect_never_read_follow_or_replay(self):
        conn, res = self.fake_connection(302, headers={"Location": "https://evil.invalid"})
        with patch.object(p.http.client, "HTTPSConnection", return_value=conn) as ctor, patch.object(p, "_deadline", return_value=contextlib.nullcontext()):
            result = p._https_get("gemini_catalog", "fixture_secret")
        self.assertEqual(result.status, 302)
        self.assertEqual(ctor.call_count, 1)
        conn.request.assert_called_once()
        res.read.assert_not_called()
        conn.close.assert_called_once()

    def test_transport_rejects_large_or_compressed_response(self):
        for headers, body in (({"Content-Length": str(p.MAX_BODY + 1)}, b'{}'), ({"Content-Encoding": "gzip"}, b'{}'), ({}, b'x'*(p.MAX_BODY+1)), ({"Content-Length": "abc"}, b'{}'), ({"Content-Length": "50"}, b'{}'), ({"Content-Type": "text/html"}, b'{}')):
            conn, _ = self.fake_connection(body=body, headers=headers)
            with patch.object(p.http.client, "HTTPSConnection", return_value=conn), patch.object(p, "_deadline", return_value=contextlib.nullcontext()), self.assertRaises(p.ProbeFailure):
                p._https_get("gemini_catalog", "fixture_secret")
            conn.close.assert_called_once()

    def test_transport_no_unreviewed_host_or_header_injection(self):
        with patch.object(p.http.client, "HTTPSConnection") as ctor:
            for route, key in (("https://evil.invalid", "fixture"), ("gemini_catalog", "x\nfoo")):
                with self.assertRaises(p.ProbeFailure):
                    p._https_get(route, key)
            ctor.assert_not_called()

    def test_deadline_restored_and_elapsed(self):
        if not p._deadline_supported():
            self.skipTest("live mode is intentionally Linux-only")
        import signal
        import time
        previous = signal.getsignal(signal.SIGALRM)
        with self.assertRaises(TimeoutError):
            with p._deadline(0.01):
                time.sleep(0.1)
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)


class QAContractTests(unittest.TestCase):
    def payload(self, checks=None, finish="stop", refusal=None, content=None, count=1):
        checks = {k: True for k in p.QA_CHECK_KEYS} if checks is None else checks
        content = json.dumps({"checks": checks}) if content is None else content
        return json.dumps({"choices": [{"finish_reason": finish, "message": {"content": content, "refusal": refusal}}]*count}).encode()

    def test_valid_shape_never_semantic_accept(self):
        self.assertEqual(p.qa_contract_shape(self.payload()), "SHAPE_VALID_NOT_SEMANTIC_ACCEPTANCE")
        self.assertEqual(p.qa_contract_shape(self.payload({k: False for k in p.QA_CHECK_KEYS})), "SHAPE_VALID_NOT_SEMANTIC_ACCEPTANCE")

    def test_all_nine_required(self):
        self.assertEqual(len(set(p.QA_CHECK_KEYS)), 9)
        for k in p.QA_CHECK_KEYS:
            self.assertEqual(p.qa_contract_shape(self.payload({x: True for x in p.QA_CHECK_KEYS if x != k})), "INVALID_CONTRACT")

    def test_wrong_boolean_types(self):
        for value in (0, 1, "true", None, [], {}):
            checks = dict.fromkeys(p.QA_CHECK_KEYS, True)
            checks[p.QA_CHECK_KEYS[0]] = value
            self.assertEqual(p.qa_contract_shape(self.payload(checks)), "INVALID_CONTRACT")

    def test_refusal_truncation_or_multiple_choices(self):
        for kwargs in ({"finish": "length"}, {"finish": None}, {"refusal": LEAK}, {"count": 0}, {"count": 2}, {"content": ""}):
            self.assertEqual(p.qa_contract_shape(self.payload(**kwargs)), "INVALID_CONTRACT")

    def test_extra_keys_duplicate_json_or_markdown(self):
        checks = dict.fromkeys(p.QA_CHECK_KEYS, True)
        for content in (json.dumps({"checks": checks, "extra": True}), json.dumps({"checks": {**checks, "extra": True}}), '{"checks":{},"checks":'+json.dumps(checks)+'}', '```json\n'+json.dumps({"checks": checks})+'\n```', '{"checks":'):
            self.assertEqual(p.qa_contract_shape(self.payload(content=content)), "INVALID_CONTRACT")

    def test_production_contract_parity_when_checkout_available(self):
        path = Path(__file__).resolve().parents[1] / "cyprus_provider_image_qa.py"
        if not path.is_file():
            self.skipTest("full production source not mounted; canonical parity must be run on checkout")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        expected = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in ("QA_CHECK_KEYS", "DEFAULT_QA_MODEL", "DEFAULT_QA_AVAILABILITY_FALLBACK_MODEL", "_QA_MAX_OUTPUT_TOKENS"):
                        expected[target.id] = ast.literal_eval(node.value)
        self.assertEqual(expected, {"QA_CHECK_KEYS": p.QA_CHECK_KEYS, "DEFAULT_QA_MODEL": p.PRIMARY_QA_MODEL, "DEFAULT_QA_AVAILABILITY_FALLBACK_MODEL": p.FALLBACK_QA_MODEL, "_QA_MAX_OUTPUT_TOKENS": 4096})


class CLITests(unittest.TestCase):
    def test_default_offline_does_not_read_environment_or_network(self):
        # os.environ access is prohibited in offline mode; a fake env rejects access.
        with patch.object(p, "metadata_report", side_effect=AssertionError("must not run")), patch.object(p, "_credential", side_effect=AssertionError("must not read credential")), patch.object(p, "_https_get", side_effect=AssertionError("must not network")), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(p.main([]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["mode"], "OFFLINE_PLAN")
        self.assertEqual(data["request_attempts"], 0)
        self.assertEqual(len(data["metadata_routes"]), 5)

    def test_missing_ack_blocks(self):
        with patch.object(p, "metadata_report", side_effect=AssertionError("must not run")), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(p.main(["--live-metadata"]), 2)
        self.assertEqual(json.loads(out.getvalue())["request_attempts"], 0)

    def test_unsupported_deadline_blocks(self):
        with patch.object(p, "_deadline_supported", return_value=False), patch.object(p, "metadata_report", side_effect=AssertionError("must not run")), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(p.main(["--live-metadata", "--acknowledge-read-only"]), 2)
        self.assertEqual(json.loads(out.getvalue())["request_attempts"], 0)

    def test_acknowledged_mock_live_selection(self):
        fake = FakeTransport()
        with patch.object(p, "_https_get", fake), patch.object(p.os, "environ", FAKE), patch.object(p, "_deadline_supported", return_value=True), patch.object(p.signal, "getitimer", return_value=(0, 0)), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(p.main(["--live-metadata", "--acknowledge-read-only", "--provider", "horde"]), 0)
        self.assertEqual(json.loads(out.getvalue())["request_attempts"], 1)
        self.assertEqual(fake.calls, [("horde_account", FAKE["STABLE_HORDE_API_KEY"])])

    def test_unknown_cli_value_not_echoed(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as exc:
            p.main(["--provider", LEAK])
        self.assertEqual(exc.exception.code, 2)
        self.assertNotIn(LEAK, err.getvalue())

    def test_no_generation_cli(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            p.main(["--generate"])
        self.assertEqual(exc.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
