"""Deterministic metadata-only acceptance; actual production preflight."""
from __future__ import annotations

import contextlib
import copy
from datetime import datetime, timezone
import importlib.util
import io
import json
import signal
import socket
import ssl
import tempfile
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
# In the standalone evidence harness, production bytes are copied from the
# accepted archive and independently checked against live GitHub blob SHA.
BASE = ROOT if (ROOT / 'world_en/pollinations_quest.py').is_file() else ROOT.parent / 'base'
ATTEMPTS = []


def audit(event, _args):
    if event.startswith(('socket.', 'subprocess.', 'os.spawn', 'os.exec', 'os.posix_spawn')) or event in {'os.system', 'os.fork', 'os.forkpty', 'pty.spawn'}:
        ATTEMPTS.append(event)
        raise AssertionError('external operation blocked')


sys.addaudithook(audit)


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# urllib3 may probe loopback IPv6 on import; emulate an IPv4-only host.
# All socket audit events remain blocked.
with patch.object(socket, 'has_ipv6', False):
    q = load('_actual_r11_quest', BASE / 'world_en/pollinations_quest.py')
p = load('_quest_metadata_candidate', ROOT / 'tools/provider_capability_probe/quest_metadata.py')
TOKEN = 'sk_OFFLINE_FIXTURE_NOT_A_REAL_KEY'
NOW = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)
KEY = {'valid': True, 'type': 'secret', 'questPollenOnly': True, 'byopApp': None,
       'permissions': {'account': ['usage'], 'models': ['image']}, 'pollenBudget': 0.02,
       'expiresAt': None, 'expiresIn': None}
MODEL = {'data': [{'id': q.MODEL, 'category': 'image', 'paid_only': False, 'community': False,
                   'supported_endpoints': ['/image/{prompt}'],
                   'pricing': {'currency': 'pollen', 'completionImageTokens': '0.004'}}]}
BALANCE = {'accountBalance': {'tier': 0.02, 'paid': 0, 'questPollenRestricted': False}, 'balance': 0.02}


def response(data=None, *, status=200, mime='application/json', body=None):
    return SimpleNamespace(status=status, content_type=mime, body=body if body is not None else json.dumps(data).encode())


class Transport:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, name, token):
        assert token == TOKEN
        assert name == p.ROUTES[len(self.calls)][0]
        self.calls.append(name)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Acceptance(unittest.TestCase):
    def run_probe(self, key=None, model=None, balance=None, replies=None, token=TOKEN):
        if replies is None:
            replies = [response(KEY if key is None else key), response(MODEL if model is None else model), response(BALANCE if balance is None else balance)]
        t = Transport(replies)
        # Any attempt to call the real generation entry or production transport fails.
        with patch.object(q.QuestClient, 'generate', side_effect=AssertionError('generation forbidden')) as gen, patch.object(q, '_get', side_effect=AssertionError('production transport forbidden')) as get:
            out = p.metadata_report(q, t, token, now=NOW)
            gen.assert_not_called()
            get.assert_not_called()
        self.assertTrue(p.validate_report(out), out)
        self.assertEqual(out['request_attempts'], len(t.calls))
        self.assertLessEqual(len(t.calls), 3)
        self.assertEqual(out['generation_requests'], 0)
        self.assertEqual(out['auto_top_up'], 'NOT_VERIFIED')
        self.assertEqual(out['financial_obligations'], 'NOT_VERIFIED')
        self.assertEqual(out['dashboard_key_identity'], 'NOT_VERIFIED')
        self.assertFalse(out['production_changes'])
        self.assertNotIn(TOKEN, json.dumps(out))
        return out

    def blocked(self, reason, n, **kw):
        out = self.run_probe(**kw)
        self.assertEqual(out['verdict'], 'BLOCKED')
        self.assertEqual(out['reason'], reason)
        self.assertEqual(out['request_attempts'], n)
        return out

    def test_exact_preflight_pass_not_full_financial_acceptance(self):
        out = self.run_probe()
        self.assertEqual(out['verdict'], 'PREFLIGHT_PASS_ACCOUNT_GATES_PENDING')
        self.assertEqual(out['request_attempts'], 3)
        self.assertEqual(out['expiry'], 'NEVER_REPORTED')
        self.assertEqual(out['paid_balance'], 'ZERO')
        self.assertEqual(out['quest_balance'], 'AT_LEAST_PRICE')

    def test_unbudgeted_key_uses_account_not_unlimited_money(self):
        out = self.run_probe(key={**KEY, 'pollenBudget': None, 'permissions': {'account': ['usage'], 'models': None}})
        self.assertEqual(out['key_budget'], 'UNBUDGETED_USES_ACCOUNT')
        self.assertEqual(out['verdict'], 'PREFLIGHT_PASS_ACCOUNT_GATES_PENDING')

    def test_raw_production_key_format_no_alias_or_strip(self):
        for token in ['', 'pk_fake', ' '+TOKEN, TOKEN+'\n', 'sk_', 'sk_'+('a'*4096)]:
            with self.subTest(token_length=len(token)):
                self.blocked('credential_format_rejected', 0, token=token)

    def test_invalid_key_or_nonquest_stops(self):
        for update in [{'valid': False}, {'valid': 1}, {'type': 'publishable'}, {'questPollenOnly': False}, {'questPollenOnly': 1}, {'byopApp': 'anything'}]:
            with self.subTest(update=update):
                self.blocked('quest_key_not_qualified', 1, key={**KEY, **update})

    def test_scope_and_budget_preflight(self):
        self.blocked('account_usage_required', 1, key={**KEY, 'permissions': {'account': [], 'models': ['image']}})
        self.blocked('model_permission_rejected', 1, key={**KEY, 'permissions': {'account': ['usage'], 'models': ['text']}})
        for v in [-1, 0, 0.0039]:
            self.blocked('key_budget_insufficient', 1, key={**KEY, 'pollenBudget': v})
        for v in ['1', True, {}]:
            self.blocked('invalid_metadata', 1, key={**KEY, 'pollenBudget': v})
        k = copy.deepcopy(KEY); del k['pollenBudget']
        self.blocked('invalid_metadata', 1, key=k)

    def test_expiry_report_and_consistency(self):
        k = {**KEY, 'expiresAt': '2026-12-10T21:00:00Z', 'expiresIn': 3600}
        self.assertEqual(self.run_probe(key=k)['expiry'], 'ACTIVE_REPORTED')
        for update in [{'expiresIn': 0}, {'expiresAt': '2026-12-10T19:00:00Z'}, {'expiresAt': '2026-12-10T21:00:00'}, {'expiresAt': 'SECRET_MARKER'}, {'expiresIn': 9000}, {'expiresIn': True}]:
            self.blocked('expiry_unqualified', 1, key={**k, **update})
        missing = {x:y for x,y in KEY.items() if not x.startswith('expires')}
        self.assertEqual(self.run_probe(key=missing)['expiry'], 'NOT_REPORTED')
        self.blocked('expiry_unqualified', 1, key={**missing, 'expiresAt': None})

    def test_catalog_exact_model_price_and_route(self):
        for update in [{'id': 'other'}, {'paid_only': True}, {'paid_only': 0}, {'community': True}, {'category': 'text'}, {'supported_endpoints': ['/v1/images/generations']}, {'pricing_units': {'x': 'y'}}, {'pricing_variants': [1]}]:
            self.blocked('model_not_qualified', 2, model={'data': [{**MODEL['data'][0], **update}]})
        for price in [{'currency': 'pollen', 'completionImageTokens': '0.005'}, {'currency': 'USD', 'completionImageTokens': '0.004'}, {'currency': 'pollen', 'completionImageTokens': 0.004}, {'currency': 'pollen', 'completionImageTokens': '0.004', 'other': '1'}]:
            self.blocked('invalid_metadata' if type(price['completionImageTokens']) is not str else 'model_price_changed', 2, model={'data': [{**MODEL['data'][0], 'pricing': price}]})
        self.blocked('model_not_qualified', 2, model={'data': MODEL['data'] * 2})

    def test_quest_paid_and_effective_budget(self):
        for v in [-0.01, 0, 0.003999]:
            out = self.blocked('quest_balance_insufficient', 3, balance={**BALANCE, 'accountBalance': {'tier': v, 'paid': 0}})
            self.assertNotEqual(out['quest_balance'], 'AT_LEAST_PRICE')
        for v in [0.001, -1]:
            self.blocked('paid_balance_not_zero', 3, balance={**BALANCE, 'accountBalance': {'tier': 1, 'paid': v}})
        for v in [None, '0', True]:
            self.blocked('invalid_metadata', 3, balance={**BALANCE, 'accountBalance': {'tier': 1, 'paid': v}})
        self.blocked('quest_balance_unavailable', 3, balance={'balance': 1})
        self.blocked('quest_balance_unavailable', 3, balance={**BALANCE, 'accountBalance': {'tier': 1, 'paid': 0, 'questPollenRestricted': True}})
        self.blocked('key_budget_insufficient', 3, balance={**BALANCE, 'balance': 0.003})
        out = self.run_probe(balance={'accountBalance': {'tier': 0.004, 'paid': 0}, 'balance': 0.004})
        self.assertEqual(out['verdict'], 'PREFLIGHT_PASS_ACCOUNT_GATES_PENDING')

    def test_transport_status_and_no_retries(self):
        for status, reason in [(301,'submission_rejected'), (401,'authentication_rejected'), (402,'financial_gate_rejected'), (403,'permission_rejected'), (429,'rate_limited'), (503,'server_error')]:
            for i in range(3):
                replies = [response(KEY), response(MODEL), response(BALANCE)]
                replies[i] = response(status=status, body=b'SECRET_MARKER')
                self.blocked(reason, i+1, replies=replies)
        self.blocked('transport_failed', 2, replies=[response(KEY), TimeoutError(TOKEN)])

    def test_malformed_and_oversized_json(self):
        for bad in [response(body=b'{"valid":true,"valid":false}'), response(body=b'{"valid":NaN}'), response(body=b'[]'), response(body=b'\xff'), response(body=b'x'*(q.MAX_METADATA+1)), response(KEY, mime='image/png')]:
            self.blocked('invalid_metadata', 1, replies=[bad])

    def test_route_allowlist_even_if_preflight_drifts(self):
        def bad(client, headers, timeout):
            client._json(q.ORIGIN + '/image/a', headers, timeout)
        with patch.object(q.QuestClient, '_preflight', bad):
            self.blocked('route_blocked', 0)
        def repeat(client, headers, timeout):
            client._json(p.ROUTES[0][1], headers, timeout)
            client._json(p.ROUTES[0][1], headers, timeout)
        with patch.object(q.QuestClient, '_preflight', repeat):
            self.blocked('route_blocked', 1, replies=[response(KEY)])

    def test_no_raw_metadata_or_exception_in_report(self):
        out = self.run_probe(key={**KEY, 'name': TOKEN, 'id': TOKEN}, model={**MODEL, 'hidden': TOKEN}, balance={**BALANCE, 'email': TOKEN})
        self.assertNotIn(TOKEN, json.dumps(out))
        out = self.blocked('transport_failed', 1, replies=[RuntimeError(TOKEN)])
        self.assertNotIn(TOKEN, json.dumps(out))

    def test_report_allowlist_tampering(self):
        out = self.run_probe()
        for k,v in [('quest_balance', TOKEN), ('generation_requests', True), ('request_attempts', 4), ('auto_top_up','OFF'), ('key_budget', 1), ('financial_obligations','NONE'), ('verdict','ACCEPT')]:
            self.assertFalse(p.validate_report({**out,k:v}))
        self.assertFalse(p.validate_report({**out,'raw':TOKEN}))
        self.assertFalse(p.validate_report({**out,'requests':{'generation':'METADATA_RECEIVED'}}))
        self.assertFalse(p.validate_report({**out,'paid_balance':'NONZERO'}))

    def test_execution_guard_and_offline_plan(self):
        sha = 'a'*40
        env = {'GITHUB_REPOSITORY':'maximovavs/vaybometer-bot','GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_REF':'refs/heads/main','GITHUB_SHA':sha,'GITHUB_RUN_ATTEMPT':'1'}
        self.assertTrue(p._execution_ok(env,sha))
        for k,v in [('GITHUB_REPOSITORY','other'),('GITHUB_EVENT_NAME','pull_request'),('GITHUB_REF','refs/heads/other'),('GITHUB_SHA','b'*40),('GITHUB_RUN_ATTEMPT','2'),('POLLINATIONS_QUEST_ENABLED','1')]:
            self.assertFalse(p._execution_ok({**env,k:v},sha))
        with patch.object(p,'_provenance_ok',side_effect=AssertionError('offline must not load')), contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(p.main([]),0)
            self.assertEqual(json.loads(buf.getvalue())['mode'],'OFFLINE_PLAN')
        with patch.dict(p.os.environ,{},clear=True), contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(p.main(['--live-metadata','--acknowledge-read-only','--expected-sha',sha]),2)
            self.assertEqual(json.loads(buf.getvalue())['request_attempts'],0)

    def test_provenance_failure_no_secret_or_transport(self):
        sha='a'*40
        env={'GITHUB_REPOSITORY':'maximovavs/vaybometer-bot','GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_REF':'refs/heads/main','GITHUB_SHA':sha,'GITHUB_RUN_ATTEMPT':'1',p.SECRET_REF:TOKEN}
        with patch.dict(p.os.environ,env,clear=True), patch.object(p,'_provenance_ok',return_value=False), patch.object(p,'_load_exact_module',side_effect=AssertionError('must not import')) as loader, contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(p.main(['--live-metadata','--acknowledge-read-only','--expected-sha',sha]),2)
            loader.assert_not_called()
        self.assertEqual(json.loads(buf.getvalue())['reason'],'provenance_failed')
        self.assertNotIn(TOKEN,buf.getvalue())


class TransportAcceptance(unittest.TestCase):
    """Exercise the exact existing HTTPS transport at its HTTPConnection boundary."""

    def setUp(self):
        self.probe = load('_actual_reviewed_probe', BASE / 'tools/provider_capability_probe/probe.py')
        self.connections = []
        self.responses = []

    def factory(self, host, port, timeout, context):
        self.assertEqual((host, port, timeout), ('gen.pollinations.ai', 443, 8))
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        reply = self.responses.pop(0)
        test = self

        class Connection:
            def __init__(self):
                self.requests = []
                self.closed = False

            def request(self, method, path, headers):
                self.requests.append((method, path, headers))
                test.assertEqual(method, 'GET')
                test.assertEqual(headers['Authorization'], 'Bearer ' + TOKEN)
                test.assertEqual(headers['Accept-Encoding'], 'identity')
                test.assertNotIn('apikey', headers)
                test.assertNotIn(TOKEN, path)
                test.assertGreater(signal.getitimer(signal.ITIMER_REAL)[0], 0)
                if isinstance(reply, Exception):
                    raise reply

            def getresponse(self):
                return reply

            def close(self):
                self.closed = True

        c = Connection()
        self.connections.append(c)
        return c

    def reply(self, data=None, *, status=200, mime='application/json', encoding='identity', length=None, body=None):
        data = json.dumps(data).encode() if body is None else body
        headers = {'Content-Type': mime, 'Content-Encoding': encoding,
                   'Content-Length': str(len(data) if length is None else length)}
        return SimpleNamespace(status=status, getheader=lambda k, default=None: headers.get(k, default),
                               read=Mock(side_effect=lambda n: data[:n]))

    def transport(self, replies):
        self.responses = list(replies)
        with patch.object(self.probe.http.client, 'HTTPSConnection', side_effect=self.factory):
            out = p.metadata_report(q, self.probe._https_get, TOKEN, now=NOW)
        self.assertTrue(p.validate_report(out), out)
        self.assertEqual(out['request_attempts'], len(self.connections))
        self.assertTrue(all(c.closed and len(c.requests) == 1 for c in self.connections))
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)
        self.assertNotIn(TOKEN, json.dumps(out))
        return out

    def test_exact_three_https_routes_and_provenance(self):
        self.assertTrue(p._provenance_ok(BASE))
        self.assertEqual(self.probe.REQUEST_DEADLINE, 10)
        self.assertEqual(self.probe.MAX_BODY, q.MAX_METADATA)
        out = self.transport([self.reply(KEY), self.reply(MODEL), self.reply(BALANCE)])
        self.assertEqual(out['verdict'], 'PREFLIGHT_PASS_ACCOUNT_GATES_PENDING')
        self.assertEqual([c.requests[0][1] for c in self.connections], [url[len(p.ORIGIN):] for _, url in p.ROUTES])

    def test_redirect_is_not_followed_or_read(self):
        redir = self.reply(status=302, body=TOKEN.encode())
        out = self.transport([redir])
        self.assertEqual((out['verdict'], out['reason'], out['request_attempts']), ('BLOCKED','submission_rejected',1))
        redir.read.assert_not_called()

    def test_actual_transport_limits_and_malformed_headers(self):
        for kw in [{'mime':'text/html'}, {'encoding':'gzip'}, {'length':q.MAX_METADATA+1}, {'length':'invalid'}, {'length':-1}, {'length':4}]:
            with self.subTest(case=kw):
                self.connections.clear()
                reply = self.reply(KEY, **kw)
                out = self.transport([reply])
                self.assertEqual((out['verdict'],out['reason'],out['request_attempts']), ('BLOCKED','transport_failed',1))
                if kw != {'length':4}:
                    reply.read.assert_not_called()

    def test_actual_transport_timeout_tls_and_no_retry(self):
        for error in [TimeoutError(TOKEN), ssl.SSLError(TOKEN)]:
            self.connections.clear()
            out = self.transport([error])
            self.assertEqual((out['verdict'],out['reason'],out['request_attempts']), ('BLOCKED','transport_failed',1))

    def test_actual_transport_rejects_unreviewed_route_before_connection(self):
        with patch.object(self.probe.http.client, 'HTTPSConnection') as conn:
            with self.assertRaises(self.probe.ProbeFailure):
                self.probe._https_get('generation', TOKEN)
            with self.assertRaises(self.probe.ProbeFailure):
                self.probe._https_get('pollinations_key', TOKEN+'\n')
            conn.assert_not_called()

    def test_cli_with_exact_sources_and_actual_transport(self):
        sha = 'a'*40
        env = {'GITHUB_REPOSITORY':'maximovavs/vaybometer-bot','GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_REF':'refs/heads/main','GITHUB_SHA':sha,'GITHUB_RUN_ATTEMPT':'1',p.SECRET_REF:TOKEN}
        self.responses = [self.reply(KEY), self.reply(MODEL), self.reply(BALANCE)]
        self.assertTrue(p._provenance_ok())
        with patch.dict(p.os.environ,env,clear=True), patch.object(self.probe.http.client,'HTTPSConnection',side_effect=self.factory), contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = p.main(['--live-metadata','--acknowledge-read-only','--expected-sha',sha])
        self.assertEqual(rc,0)
        out = json.loads(buf.getvalue())
        self.assertTrue(p.validate_report(out))
        self.assertEqual(out['verdict'],'PREFLIGHT_PASS_ACCOUNT_GATES_PENDING')
        self.assertEqual(len(self.connections),3)
        self.assertTrue(all(c.closed and len(c.requests)==1 for c in self.connections))
        self.assertNotIn(TOKEN,buf.getvalue())

    def test_provenance_tamper_real_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in p.PROVENANCE:
                dest=root/path
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes((BASE/path).read_bytes())
            self.assertTrue(p._provenance_ok(root))
            (root/'tools/provider_capability_probe/probe.py').write_bytes(b'tampered')
            self.assertFalse(p._provenance_ok(root))


class ReportAcceptance(unittest.TestCase):
    def test_secret_free_validator_pass_and_blocked_reports(self):
        for replies, verdict in [([response(KEY),response(MODEL),response(BALANCE)],'PREFLIGHT_PASS_ACCOUNT_GATES_PENDING'),([response(status=401,body=TOKEN.encode())],'BLOCKED')]:
            out=p.metadata_report(q,Transport(replies),TOKEN,now=NOW)
            with tempfile.TemporaryDirectory() as tmp:
                folder=Path(tmp)/'cyprus-provider-capability';folder.mkdir()
                raw=folder/'quest-raw.json'; raw.write_text(json.dumps(out))
                with patch.dict(p.os.environ,{'RUNNER_TEMP':tmp},clear=True),patch.object(p,'_load_exact_module',side_effect=AssertionError('no transport load')),contextlib.redirect_stdout(io.StringIO()) as buf:
                    self.assertEqual(p.main(['--validate-report']),0)
                self.assertFalse(raw.exists())
                self.assertEqual(json.loads((folder/'report.json').read_text()),out)
                self.assertIn(verdict,buf.getvalue())
                self.assertNotIn(TOKEN,buf.getvalue())

    def test_secret_free_validator_rejects_tampering(self):
        out=p.metadata_report(q,Transport([response(KEY),response(MODEL),response(BALANCE)]),TOKEN,now=NOW)
        for bad in [json.dumps({**out,'raw':TOKEN}), json.dumps(out).replace('"mode":', '"mode":"METADATA_ONLY","mode":',1), json.dumps({**out,'mode':'OFFLINE_PLAN'}), 'x'*65537]:
            with tempfile.TemporaryDirectory() as tmp:
                folder=Path(tmp)/'cyprus-provider-capability';folder.mkdir()
                raw=folder/'quest-raw.json';raw.write_text(bad)
                with patch.dict(p.os.environ,{'RUNNER_TEMP':tmp},clear=True),contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(p.main(['--validate-report']),2)
                self.assertFalse((folder/'report.json').exists())
                self.assertNotIn(TOKEN,err.getvalue())

    def test_missing_byop_is_fail_closed(self):
        key={k:v for k,v in KEY.items() if k!='byopApp'}
        out=p.metadata_report(q,Transport([response(key)]),TOKEN,now=NOW)
        self.assertEqual((out['verdict'],out['reason'],out['request_attempts']),('BLOCKED','invalid_metadata',1))
        self.assertTrue(p.validate_report(out))


if __name__ == '__main__':
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(cls)
                               for cls in (Acceptance, TransportAcceptance, ReportAcceptance))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(f'Quest metadata audited network/subprocess attempts: {len(ATTEMPTS)}')
    sys.exit(0 if result.wasSuccessful() and result.testsRun == 25 and not result.skipped and not ATTEMPTS else 1)
