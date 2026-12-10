#!/usr/bin/env python3
"""Deterministic Quest gate tests; the entrypoint denies real I/O."""
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from world_en import pollinations_quest as q

TOKEN = "sk_fixture_only_not_a_credential"
KEY = {"valid": True, "type": "secret", "questPollenOnly": True,
       "permissions": {"account": ["usage"], "models": [q.MODEL]},
       "pollenBudget": None, "byopApp": None}
MODEL = {"id": q.MODEL, "category": "image", "paid_only": False,
         "community": False, "supported_endpoints": ["/image/{prompt}"],
         "pricing": {"currency": "pollen", "completionImageTokens": "0.004"}}
BALANCE = {"balance": 0.15, "accountBalance": {"total": 0.15, "tier": 0.15, "paid": 0}}


class Transport:
    def __init__(self):
        self.key = deepcopy(KEY)
        self.model = {"data": [deepcopy(MODEL)]}
        self.balance = deepcopy(BALANCE)
        self.calls = []
        self.response = (200, "image/png", b"fixture image bytes")
        self.overrides = {}

    def __call__(self, url, headers, timeout, limit):
        self.calls.append((url, dict(headers), timeout, limit))
        if headers.get("Authorization") != "Bearer " + TOKEN or any(k.lower() in ("apikey", "x-api-key") for k in headers):
            raise AssertionError("unexpected authentication")
        if url in self.overrides:
            value = self.overrides[url]
        elif url == q.ORIGIN + "/account/key":
            value = self.key
        elif url == q.CATALOG:
            value = self.model
        elif url == q.ORIGIN + "/account/balance":
            value = self.balance
        elif url.startswith(q.BASE_URL):
            value = self.response
        else:
            raise AssertionError("unexpected route")
        if isinstance(value, Exception):
            raise value
        if isinstance(value, tuple):
            return value
        return 200, "application/json", json.dumps(value).encode()

    @property
    def generations(self):
        return [v for v in self.calls if v[0].startswith(q.BASE_URL)]


class QuestTests(unittest.TestCase):
    def setUp(self):
        self.transport = Transport()
        self.client = q.QuestClient()
        self.p = patch.object(q, "_get", self.transport)
        self.p.start()
        self.addCleanup(self.p.stop)

    def generate(self, **kw):
        args = dict(prompt="rain / Cyprus? # coast + Δ", size=(512, 512), token=TOKEN,
                    timeout=30, enabled=True, base_url=q.BASE_URL)
        args.update(kw)
        return self.client.generate(**args)

    def refuse(self, expected, **kw):
        with self.assertRaisesRegex(q.Refusal, "^" + expected + "$"):
            self.generate(**kw)
        self.assertTrue(self.client.blocked)
        before = len(self.transport.calls)
        with self.assertRaisesRegex(q.Refusal, "^pollinations_circuit_open$"):
            self.generate()
        self.assertEqual(len(self.transport.calls), before)

    def test_exact_routes_and_authentication(self):
        self.assertEqual(self.generate(), self.transport.response)
        self.assertTrue(self.client.blocked)
        self.assertEqual([x[0] for x in self.transport.calls[:3]], [q.ORIGIN + "/account/key", q.CATALOG, q.ORIGIN + "/account/balance"])
        url, headers, timeout, limit = self.transport.generations[0]
        parts = urlsplit(url)
        self.assertEqual(parts.netloc, "gen.pollinations.ai")
        self.assertEqual(parts.scheme, "https")
        self.assertTrue(unquote(parts.path).startswith("/image/rain / Cyprus? # coast + "))
        self.assertEqual(parse_qs(parts.query), {"model": [q.MODEL], "width": ["512"], "height": ["512"]})
        self.assertNotIn(TOKEN, url)
        self.assertEqual(headers, {"Authorization": "Bearer " + TOKEN, "Accept": "image/jpeg,image/png"})
        self.assertEqual(timeout, 30)
        self.assertEqual(limit, q.MAX_IMAGE)
        self.client.accept_image()
        self.assertFalse(self.client.blocked)
        self.generate()
        self.assertEqual(len(self.transport.generations), 2)
        self.assertEqual(len(self.transport.calls), 8)  # every request requalifies

    def test_disabled_no_traffic(self):
        self.refuse("quest_migration_disabled_or_unsafe_config", enabled=False)
        self.assertEqual(self.transport.calls, [])

    def test_other_host_no_traffic(self):
        self.refuse("quest_migration_disabled_or_unsafe_config", base_url="https://image.pollinations.ai/prompt/")
        self.assertEqual(self.transport.calls, [])

    def test_query_auth_no_traffic(self):
        self.refuse("quest_migration_disabled_or_unsafe_config", query_auth=True)
        self.assertEqual(self.transport.calls, [])

    def test_bad_key_no_traffic(self):
        self.refuse("quest_key_not_qualified", token="pk_fixture")
        self.assertEqual(self.transport.calls, [])

    def test_quest_only_false(self):
        self.transport.key["questPollenOnly"] = False
        self.refuse("quest_key_not_qualified")
        self.assertEqual(len(self.transport.calls), 1)

    def test_quest_only_missing(self):
        del self.transport.key["questPollenOnly"]
        self.refuse("quest_key_not_qualified")
        self.assertEqual(len(self.transport.calls), 1)

    def test_invalid_key_type(self):
        self.transport.key["type"] = "publishable"
        self.refuse("quest_key_not_qualified")
        self.assertFalse(self.transport.generations)

    def test_invalid_key(self):
        self.transport.key["valid"] = 1
        self.refuse("quest_key_not_qualified")

    def test_byop_key_rejected(self):
        self.transport.key["byopApp"] = {"clientKeyId": "fixture"}
        self.refuse("quest_key_not_qualified")

    def test_usage_permission(self):
        self.transport.key["permissions"]["account"] = ["profile"]
        self.refuse("account_usage_required")

    def test_model_permission(self):
        self.transport.key["permissions"]["models"] = ["text"]
        self.refuse("model_permission_rejected")

    def test_category_permission(self):
        self.transport.key["permissions"]["models"] = ["image"]
        self.generate()
        self.assertEqual(len(self.transport.generations), 1)

    def test_documented_unrestricted_models(self):
        self.transport.key["permissions"]["models"] = None
        self.generate()
        self.assertEqual(len(self.transport.generations), 1)

    def test_budget_missing(self):
        del self.transport.key["pollenBudget"]
        self.refuse("invalid_metadata")

    def test_budget_insufficient(self):
        self.transport.key["pollenBudget"] = 0.0039
        self.refuse("key_budget_insufficient")

    def test_budget_rechecked(self):
        self.transport.key["pollenBudget"] = 0.15
        self.transport.balance["balance"] = 0
        self.refuse("key_budget_insufficient")

    def test_negative_quest_balance(self):
        self.transport.balance["accountBalance"]["tier"] = -0.01
        self.refuse("quest_balance_insufficient")
        self.assertFalse(self.transport.generations)

    def test_zero_quest_balance(self):
        self.transport.balance["accountBalance"]["tier"] = 0
        self.refuse("quest_balance_insufficient")
        self.assertFalse(self.transport.generations)

    def test_tier_insufficient_total_positive(self):
        self.transport.balance["accountBalance"]["tier"] = 0.003
        self.refuse("quest_balance_insufficient")

    def test_balance_unknown(self):
        del self.transport.balance["accountBalance"]
        self.refuse("quest_balance_unavailable")

    def test_balance_wrong_type(self):
        self.transport.balance["accountBalance"]["tier"] = True
        self.refuse("invalid_metadata")

    def test_paid_not_zero(self):
        self.transport.balance["accountBalance"]["paid"] = 0.01
        self.refuse("paid_balance_not_zero")

    def test_restricted_quest(self):
        self.transport.balance["accountBalance"]["questPollenRestricted"] = True
        self.refuse("quest_balance_unavailable")

    def test_paid_only_model(self):
        self.transport.model["data"][0]["paid_only"] = True
        self.refuse("model_not_qualified")

    def test_unknown_eligibility(self):
        del self.transport.model["data"][0]["paid_only"]
        self.refuse("model_not_qualified")

    def test_missing_model(self):
        self.transport.model["data"] = []
        self.refuse("model_not_qualified")

    def test_duplicate_model(self):
        self.transport.model["data"].append(deepcopy(MODEL))
        self.refuse("model_not_qualified")

    def test_wrong_route(self):
        self.transport.model["data"][0]["supported_endpoints"] = ["/v1/images/generations"]
        self.refuse("model_not_qualified")

    def test_price_changed(self):
        self.transport.model["data"][0]["pricing"]["completionImageTokens"] = "0.005"
        self.refuse("model_price_changed")

    def test_price_adjustments_rejected(self):
        self.transport.model["data"][0]["pricing_adjustments"] = [{"cost": 0.001}]
        self.refuse("model_not_qualified")

    def test_duplicate_json_keys(self):
        self.transport.overrides[q.ORIGIN + "/account/key"] = (200, "application/json", b'{"valid":true,"valid":false}')
        self.refuse("invalid_metadata")

    def test_nonfinite_json(self):
        self.transport.overrides[q.ORIGIN + "/account/key"] = (200, "application/json", b'{"x":NaN}')
        self.refuse("invalid_metadata")

    def test_malformed_json(self):
        self.transport.overrides[q.ORIGIN + "/account/key"] = (200, "application/json", b'{')
        self.refuse("invalid_metadata")

    def test_metadata_wrong_mime(self):
        self.transport.overrides[q.ORIGIN + "/account/key"] = (200, "text/html", b'{}')
        self.refuse("invalid_metadata")

    def test_invalid_dimensions(self):
        self.refuse("invalid_dimensions", size=(255, 512))
        self.assertFalse(self.transport.calls)

    def test_url_limit(self):
        self.refuse("url_too_long", prompt="a b " * 1000)
        self.assertFalse(self.transport.calls)

    def test_timeout_secret_sanitization_and_no_retry(self):
        self.transport.response = TimeoutError(TOKEN + " raw provider exception")
        with self.assertRaises(q.Refusal) as error:
            self.generate()
        self.assertEqual(str(error.exception), "provider_transport_ambiguous")
        self.assertNotIn(TOKEN, str(error.exception))
        self.assertEqual(len(self.transport.generations), 1)
        with self.assertRaisesRegex(q.Refusal, "pollinations_circuit_open"):
            self.generate()
        self.assertEqual(len(self.transport.generations), 1)

    def test_http_statuses_never_retry(self):
        for status, category in ((302, "submission_rejected"), (401, "authentication_rejected"),
                                 (402, "financial_gate_rejected"), (403, "permission_rejected"),
                                 (429, "rate_limited"), (503, "server_error")):
            with self.subTest(status=status):
                self.client = q.QuestClient()
                self.transport.calls.clear()
                self.transport.response = (status, "text/plain", TOKEN.encode())
                self.refuse(category)
                self.assertEqual(len(self.transport.generations), 1)

    def test_json_success_rejected(self):
        self.transport.response = (200, "application/json", b'{"error":"fixture"}')
        self.refuse("invalid_response")
        self.assertEqual(len(self.transport.generations), 1)

    def test_empty_response_rejected(self):
        self.transport.response = (200, "image/png", b'')
        self.refuse("invalid_response")

    def test_validation_pending_prevents_second_generation(self):
        self.generate()
        self.assertTrue(self.client.blocked)
        with self.assertRaisesRegex(q.Refusal, "pollinations_circuit_open"):
            self.generate()
        self.assertEqual(len(self.transport.generations), 1)

    def test_failed_preflight_cannot_reopen(self):
        self.transport.key["questPollenOnly"] = False
        self.refuse("quest_key_not_qualified")
        with self.assertRaisesRegex(q.Refusal, "invalid_validation_state"):
            self.client.accept_image()
        self.assertTrue(self.client.blocked)


class HTTPTransportTests(unittest.TestCase):
    def test_fixed_session_without_redirect_or_proxy(self):
        response = MagicMock(status_code=302)
        response.__enter__.return_value = response
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = response
        with patch.object(q.requests, "Session", return_value=session):
            result = q._get(q.ORIGIN + "/account/key", {"Authorization": "Bearer " + TOKEN}, 8, 1024)
        self.assertEqual(result, (302, "", b""))
        self.assertIs(session.trust_env, False)
        session.get.assert_called_once_with(q.ORIGIN + "/account/key", headers={"Authorization": "Bearer " + TOKEN}, timeout=8, allow_redirects=False, stream=True)
        response.iter_content.assert_not_called()

    def test_body_limit(self):
        response = MagicMock(status_code=200, headers={"Content-Type": "image/png"})
        response.__enter__.return_value = response
        response.iter_content.return_value = [b"1234", b"5678"]
        session = MagicMock()
        session.__enter__.return_value = session
        session.get.return_value = response
        with patch.object(q.requests, "Session", return_value=session):
            with self.assertRaisesRegex(q.Refusal, "response_too_large"):
                q._get(q.BASE_URL + "fixture", {}, 8, 7)
        session.get.assert_called_once()


class AdapterTests(unittest.TestCase):
    """Runs against the repository's actual shared adapter in canonical CI."""
    def test_transport_timeout_stops_inner_and_outer_attempts(self):
        from world_en import imagegen
        transport = Transport()
        transport.response = TimeoutError(TOKEN)
        client = q.QuestClient()
        with self.assertLogs("imagegen", level="INFO") as captured, \
                tempfile.TemporaryDirectory() as d, patch.object(q, "_get", transport), \
                patch.object(imagegen, "_POLLINATIONS_CLIENT", client), \
                patch.object(imagegen, "POLLINATIONS_TOKEN", TOKEN), \
                patch.object(imagegen, "POLLINATIONS_BASE_URL", q.BASE_URL), \
                patch.object(imagegen, "POLLINATIONS_TOKEN_AS_QUERY", False), \
                patch.object(imagegen, "CUSTOM_IMAGE_BASE_URL", ""), \
                patch.object(imagegen, "MAX_ATTEMPTS", 3), \
                patch.object(imagegen, "_fetch_from_horde", return_value=None) as fallback, \
                patch.dict(imagegen.os.environ, {"POLLINATIONS_QUEST_ENABLED": "1"}):
            first = imagegen.generate_astro_image_outcome("fixture", str(Path(d) / "one.jpg"))
            second = imagegen.generate_astro_image("fixture two", str(Path(d) / "two.jpg"))
            third = imagegen.generate_astro_image_result("fixture three", str(Path(d) / "three.jpg"))
        self.assertIsNone(first.result)
        self.assertIsNone(second)
        self.assertIsNone(third)
        self.assertEqual(len(transport.generations), 1)
        self.assertGreater(fallback.call_count, 0)
        attempts = [a for a in first.backend_attempts if a["backend"] == "pollinations"]
        self.assertEqual(len(attempts), 1)
        self.assertIs(attempts[0]["pollinations_circuit_open"], True)
        self.assertNotIn(TOKEN, str(first.backend_attempts))
        self.assertNotIn(TOKEN, "\n".join(captured.output))

    def test_valid_fixture_preserves_shared_adapter_success(self):
        from PIL import Image
        from world_en import imagegen
        transport = Transport()
        fixture = io.BytesIO()
        # Deterministic local PNG, not a generated provider image.
        image = Image.new("RGB", (256, 256))
        image.putdata([((x * 37 + y * 17) % 256, (x * 13 + y * 61) % 256,
                        (x * y * 7) % 256) for y in range(256) for x in range(256)])
        image.save(fixture, format="PNG")
        transport.response = (200, "image/png", fixture.getvalue())
        client = q.QuestClient()
        with tempfile.TemporaryDirectory() as d, patch.object(q, "_get", transport), \
                patch.object(imagegen, "_POLLINATIONS_CLIENT", client), \
                patch.object(imagegen, "POLLINATIONS_TOKEN", TOKEN), \
                patch.object(imagegen, "POLLINATIONS_BASE_URL", q.BASE_URL), \
                patch.object(imagegen, "POLLINATIONS_TOKEN_AS_QUERY", False), \
                patch.dict(imagegen.os.environ, {"POLLINATIONS_QUEST_ENABLED": "1"}):
            out = Path(d) / "fixture.png"
            result = imagegen._fetch_from_pollinations("fixture", out)
            self.assertIsNotNone(result)
            self.assertEqual(result.backend, "pollinations")
            self.assertEqual(out.read_bytes(), fixture.getvalue())
            self.assertFalse(client.blocked)
            self.assertIsNotNone(imagegen._fetch_from_pollinations("new fixture", out))
        self.assertEqual(len(transport.generations), 2)
        self.assertEqual(len(transport.calls), 8)

    def test_technical_rejection_latches_closed(self):
        from world_en import imagegen
        transport = Transport()
        transport.response = (200, "image/jpeg", b"\xff\xd8\xff" + b"bad" * 2000)
        with tempfile.TemporaryDirectory() as d, patch.object(q, "_get", transport), \
                patch.object(imagegen, "_POLLINATIONS_CLIENT", q.QuestClient()), \
                patch.object(imagegen, "POLLINATIONS_TOKEN", TOKEN), \
                patch.object(imagegen, "POLLINATIONS_BASE_URL", q.BASE_URL), \
                patch.object(imagegen, "POLLINATIONS_TOKEN_AS_QUERY", False), \
                patch.dict(imagegen.os.environ, {"POLLINATIONS_QUEST_ENABLED": "1"}):
            out = Path(d) / "invalid.jpg"
            self.assertIsNone(imagegen._fetch_from_pollinations("fixture", out))
            self.assertFalse(out.exists())
            self.assertTrue(imagegen._POLLINATIONS_CLIENT.blocked)
            self.assertIsNone(imagegen._fetch_from_pollinations("fixture again", out))
        self.assertEqual(len(transport.generations), 1)


def main():
    attempts = []
    def deny(event, args):
        if (event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                      "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto", "socket.sendmsg",
                      "socket.bind", "socket.listen", "os.system", "os.exec", "os.posix_spawn", "os.fork",
                      "os.forkpty", "urllib.Request") or event.startswith("subprocess.")):
            attempts.append(event)
            raise RuntimeError("POLLINATIONS_OFFLINE_FORBIDDEN: " + event)
    sys.addaudithook(deny)
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("Pollinations audited network/subprocess attempts:", len(attempts))
    if attempts or not result.wasSuccessful() or result.skipped:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
