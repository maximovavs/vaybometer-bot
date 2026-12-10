"""Deterministic tests. All GitHub requests are intercepted by a mock opener."""
from __future__ import annotations

import base64
import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib import error

import signed_collector_commit as s

BASE = "1" * 40
NEW = "2" * 40
DRIFT = "3" * 40
TOKEN = "mock-secret-never-log"
SAFE = s.ALLOWLIST["safecast"][0]
SCHU = s.ALLOWLIST["schumann"]
STAMP = datetime(2026, 12, 10, 14, 30, tzinfo=timezone.utc)


class FakeCheckout:
    def __init__(self, before=None, after=None, head=BASE, staged=()):
        self.old = before or {}
        self.new = after or {}
        self._head = head
        self._staged = set(staged)
        self.read_paths = []

    def head(self):
        return self._head

    def staged(self):
        return self._staged

    def before(self, base, path):
        assert base == BASE
        self.read_paths.append(path)
        return self.old.get(path)

    def after(self, path):
        return self.new.get(path)


class Response(io.BytesIO):
    status = 200


class FakeOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def open(self, req, timeout):
        self.calls.append(req)
        assert req.full_url.startswith(s.API + "/")
        assert req.get_header("Authorization") == "Bearer " + TOKEN
        assert timeout == 30
        if not self.responses:
            raise AssertionError("Unexpected request or retry")
        value = self.responses.pop(0)
        if isinstance(value, BaseException):
            raise value
        return Response(value if isinstance(value, bytes) else json.dumps(value).encode())

    @property
    def posts(self):
        return [r for r in self.calls if r.get_method() == "POST"]


def head(sha):
    return {"ref": "refs/heads/main", "object": {"type": "commit", "sha": sha}}


def mutation(sha=NEW):
    return {"data": {"createCommitOnBranch": {"commit": {"oid": sha}}}}


def commit(changes, sha=NEW, parent=BASE):
    return {"sha": sha, "parents": [{"sha": parent}],
            "commit": {"verification": {"verified": True, "reason": "valid"}},
            "files": [{"filename": c.path, "status": c.status, "sha": s.blob_oid(c.payload)} for c in changes]}


def blob(change):
    return {"sha": s.blob_oid(change.payload), "size": len(change.payload),
            "encoding": "base64", "content": base64.b64encode(change.payload).decode()}


def success(changes):
    return [head(BASE), mutation(), commit(changes), *map(blob, changes), head(NEW)]


def history(*points):
    return json.dumps([{"ts": 1755890193 + delta, "freq": 7.83, "amp": amp}
                       for delta, amp in points]).encode()


def png():
    from PIL import Image
    stream = io.BytesIO()
    Image.new("RGB", (2, 2), (17, 34, 51)).save(stream, format="PNG")
    return stream.getvalue()


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.checkout = FakeCheckout({SAFE: b"old"}, {SAFE: b"new"})
        self.changes = [s.Change(SAFE, b"new", "modified")]

    def run_case(self, responses, collector="safecast", checkout=None):
        self.opener = FakeOpener(responses)
        return s.execute(collector, BASE, checkout or self.checkout,
                         s.GitHubTransport(TOKEN, self.opener), now=STAMP)

    def blocked(self, code, responses, posts=0, **kwargs):
        with self.assertRaisesRegex(s.CollectorError, code) as ctx:
            self.run_case(responses, **kwargs)
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertEqual(len(self.opener.posts), posts)

    def test_safecast_success_exact_request(self):
        self.assertEqual(self.run_case(success(self.changes)), NEW)
        self.assertEqual(len(self.opener.posts), 1)
        self.assertEqual(len(self.opener.responses), 0)
        req = self.opener.posts[0]
        self.assertEqual(req.full_url, s.API + "/graphql")
        body = json.loads(req.data)
        self.assertEqual(body["query"], s.MUTATION)
        self.assertEqual(body["variables"]["input"], {
            "branch": {"repositoryNameWithOwner": s.REPOSITORY, "branchName": "main"},
            "expectedHeadOid": BASE, "message": {"headline": "safecast(cy): update data/safecast_cy.json"},
            "fileChanges": {"additions": [{"path": SAFE, "contents": "bmV3"}]}})
        self.assertNotIn(TOKEN.encode(), req.data)

    def test_schumann_atomic_binary_and_json(self):
        old = {SCHU[0]: b"[]", SCHU[1]: b"oldchart"}
        new = {SCHU[0]: b"[1]", SCHU[1]: b"\x89PNG\x00\xff", SCHU[2]: b"\x89PNG\xff\x00",
               ".cache/debug.html": b"ignored"}
        changes = [s.Change(p, new[p], "modified" if p in old else "added") for p in SCHU]
        check = FakeCheckout(old, new)
        self.assertEqual(self.run_case(success(changes), "schumann", check), NEW)
        self.assertEqual(len(self.opener.posts), 1)
        req = json.loads(self.opener.posts[0].data)["variables"]["input"]
        self.assertEqual(req["expectedHeadOid"], BASE)
        self.assertEqual(req["message"]["headline"], "schumann: update (v2.4; fix-history; charts) 2026-12-10T14:30Z")
        self.assertEqual({x["path"]: base64.b64decode(x["contents"]) for x in req["fileChanges"]["additions"]},
                         {p: new[p] for p in SCHU})
        self.assertEqual(check.read_paths, list(SCHU))
        self.assertEqual(len(self.opener.responses), 0)

    def test_schumann_unchanged_charts_not_sent(self):
        old = dict(zip(SCHU, (b"old", b"chart1", b"chart2")))
        new = {**old, SCHU[0]: b"new"}
        changes = [s.Change(SCHU[0], b"new", "modified")]
        self.assertEqual(self.run_case(success(changes), "schumann", FakeCheckout(old, new)), NEW)
        self.assertEqual(len(self.opener.posts), 1)

    def test_added_output(self):
        changes = [s.Change(SAFE, b"new", "added")]
        self.assertEqual(self.run_case(success(changes), checkout=FakeCheckout({}, {SAFE: b"new"})), NEW)

    def test_noop(self):
        self.assertIsNone(self.run_case([head(BASE)], checkout=FakeCheckout({SAFE: b"same"}, {SAFE: b"same"})))
        self.assertEqual(len(self.opener.posts), 0)

    def test_noop_missing_optional_charts(self):
        data = {SCHU[0]: b"[]"}
        self.assertIsNone(self.run_case([head(BASE)], "schumann", FakeCheckout(data, data)))
        self.assertEqual(len(self.opener.posts), 0)

    def test_missing_optional_chart_changed_batch_invalid_history_rejected(self):
        self.blocked("INVALID_SCHUMANN_HISTORY", [], collector="schumann",
                     checkout=FakeCheckout({SCHU[0]: b"old"}, {SCHU[0]: b"new"}))

    def test_incomplete_batch_one_recent_point_skips(self):
        # Production-shaped history: old points are outside both chart windows.
        old = history((0, -1.16), (3600, 0.49))
        new = history((0, -1.16), (3600, 0.49), (200 * 3600, -1.16))
        check = FakeCheckout({SCHU[0]: old}, {SCHU[0]: new})
        self.assertEqual(self.run_case([head(BASE)], "schumann", check), s.SKIPPED_INCOMPLETE_BATCH)
        self.assertEqual([r.get_method() for r in self.opener.calls], ["GET"])
        self.assertEqual(self.opener.responses, [])

    def test_incomplete_batch_no_numeric_amplitude_skips(self):
        check = FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: history((0, None))})
        self.assertEqual(self.run_case([head(BASE)], "schumann", check), s.SKIPPED_INCOMPLETE_BATCH)
        self.assertEqual(len(self.opener.posts), 0)

    def test_incomplete_batch_only_48h_chart_missing_skips(self):
        # Two points in seven days, but only one within 48 hours.
        old = history((0, 0.1))
        new = history((0, 0.1), (49 * 3600, 0.2))
        check = FakeCheckout({SCHU[0]: old}, {SCHU[0]: new, SCHU[2]: png()})
        self.assertEqual(self.run_case([head(BASE)], "schumann", check), s.SKIPPED_INCOMPLETE_BATCH)
        self.assertEqual(len(self.opener.posts), 0)

    def test_missing_chart_at_inclusive_48h_boundary_rejected(self):
        check = FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: history((0, 1), (48 * 3600, 2)), SCHU[2]: png()})
        self.blocked("UNEXPECTED_MISSING_SCHUMANN_CHART", [], collector="schumann", checkout=check)

    def test_missing_chart_at_inclusive_7d_boundary_rejected(self):
        check = FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: history((0, 1), (168 * 3600, 2))})
        self.blocked("UNEXPECTED_MISSING_SCHUMANN_CHART", [], collector="schumann", checkout=check)

    def test_missing_tracked_chart_never_skips(self):
        check = FakeCheckout({SCHU[0]: b"[]", SCHU[1]: png()}, {SCHU[0]: history((0, 1))})
        self.blocked("TRACKED_OUTPUT_MISSING", [], collector="schumann", checkout=check)

    def test_missing_required_history_never_skips(self):
        for check in (FakeCheckout({}, {SCHU[2]: png()}), FakeCheckout()):
            with self.subTest(check=check):
                self.blocked("INCOMPLETE_COLLECTOR_BATCH", [], collector="schumann", checkout=check)
        self.blocked("TRACKED_OUTPUT_MISSING", [], collector="schumann",
                     checkout=FakeCheckout({SCHU[0]: b"[]"}, {}))

    def test_incomplete_batch_invalid_history_fields_rejected(self):
        for payload in (b'{"ts": 1}', b'[1]', b'[{"ts": 1}]',
                        b'[{"ts": true, "amp": 1}]', b'[{"ts": 1, "amp": true}]',
                        b'[{"ts": 1, "amp": "1"}]', b'[{"ts": 1, "amp": NaN}]',
                        b'[{"ts": 1, "amp": 1e999}]', b'[{"ts": 1, "amp": 1, "freq": "bad"}]',
                        history((0, 1), (0, 2)), history((3600, 1), (0, 2))):
            with self.subTest(payload=payload):
                self.blocked("INVALID_SCHUMANN_HISTORY", [], collector="schumann",
                             checkout=FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: payload}))

    def test_incomplete_batch_history_reset_rejected(self):
        self.blocked("SCHUMANN_HISTORY_RESET", [], collector="schumann",
                     checkout=FakeCheckout({SCHU[0]: history((0, 1))}, {SCHU[0]: b"[]"}))

    def test_incomplete_batch_corrupt_present_chart_rejected(self):
        valid = png()
        for data in (b"not a PNG", valid[:-12], valid[:40] + b"corrupt" + valid[47:]):
            with self.subTest(data=data):
                check = FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: history((0, 1), (49 * 3600, 2)), SCHU[2]: data})
                self.blocked("INVALID_SCHUMANN_CHART", [], collector="schumann", checkout=check)

    def test_incomplete_batch_unexpected_staged_path_rejected(self):
        check = FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: history((0, 1))}, staged=(SAFE,))
        self.blocked("UNEXPECTED_STAGED_PATH", [], collector="schumann", checkout=check)

    def test_incomplete_batch_total_size_guard_preserved(self):
        check = FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: history((0, 1))})
        with mock.patch.object(s, "MAX_TOTAL_BYTES", 2):
            self.blocked("TOTAL_OUTPUT_TOO_LARGE", [], collector="schumann", checkout=check)

    def test_incomplete_batch_head_guard_preserved(self):
        check = FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: history((0, 1))})
        self.blocked("REMOTE_HEAD_MISMATCH", [head(DRIFT)], collector="schumann", checkout=check)
        check._head = DRIFT
        self.blocked("CHECKOUT_HEAD_MISMATCH", [], collector="schumann", checkout=check)

    def test_incomplete_batch_cli_changed_false_warning_and_no_post(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            env = {"GITHUB_REPOSITORY": s.REPOSITORY, "GITHUB_REF": "refs/heads/main",
                   "GITHUB_SHA": BASE, "GITHUB_WORKSPACE": tmp, "GITHUB_OUTPUT": str(output), "GITHUB_TOKEN": TOKEN}
            check = FakeCheckout({SCHU[0]: b"[]"}, {SCHU[0]: history((0, 1))})
            for remote, rc, expected in ((BASE, 0, "changed=false\n"), (DRIFT, 1, "")):
                output.write_text("")
                opener = FakeOpener([head(remote)])
                transport = s.GitHubTransport(TOKEN, opener)
                buf = io.StringIO()
                with self.subTest(remote=remote), mock.patch.dict(os.environ, env, clear=True), \
                        mock.patch.object(s, "GitCheckout", return_value=check), \
                        mock.patch.object(s, "GitHubTransport", return_value=transport), \
                        contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    self.assertEqual(s.main(["schumann"]), rc)
                self.assertEqual(output.read_text(), expected)
                self.assertEqual([r.get_method() for r in opener.calls], ["GET"])
                self.assertNotIn(TOKEN, buf.getvalue())
                self.assertEqual("SKIPPED_INCOMPLETE_BATCH" in buf.getvalue(), rc == 0)
                self.assertNotIn("changed=true", output.read_text())

    def test_tracked_output_missing(self):
        self.blocked("TRACKED_OUTPUT_MISSING", [], checkout=FakeCheckout({SAFE: b"old"}, {}))

    def test_local_head_mismatch(self):
        self.blocked("CHECKOUT_HEAD_MISMATCH", [], checkout=FakeCheckout(head=DRIFT))

    def test_remote_head_mismatch(self):
        self.blocked("REMOTE_HEAD_MISMATCH", [head(DRIFT)])

    def test_noop_head_mismatch_still_rejected(self):
        self.blocked("REMOTE_HEAD_MISMATCH", [head(DRIFT)], checkout=FakeCheckout({SAFE: b"same"}, {SAFE: b"same"}))

    def test_wrong_ref_in_response(self):
        wrong = head(BASE); wrong["ref"] = "refs/heads/other"
        self.blocked("INVALID_HEAD_RESPONSE", [wrong])

    def test_unexpected_staged_path(self):
        self.blocked("UNEXPECTED_STAGED_PATH", [], checkout=FakeCheckout({SAFE: b"old"}, {SAFE: b"new"}, staged=("weather.py",)))

    def test_explicit_scope_validation(self):
        for path in ("../x", "weather.py", SCHU[0], SAFE + "/x"):
            with self.subTest(path=path), self.assertRaisesRegex(s.CollectorError, "INVALID_CHANGE_SCOPE"):
                s.validate_changes("safecast", [s.Change(path, b"x", "added")])

    def test_duplicate_path_validation(self):
        with self.assertRaisesRegex(s.CollectorError, "DUPLICATE_CHANGE_PATH"):
            s.validate_changes("safecast", self.changes * 2)

    def test_oversize_file_validation(self):
        with mock.patch.object(s, "MAX_FILE_BYTES", 2):
            with self.assertRaisesRegex(s.CollectorError, "INVALID_CHANGE_SCOPE"):
                s.validate_changes("safecast", self.changes)

    def test_graphql_conflict_no_retry(self):
        self.blocked("GRAPHQL_ERROR", [head(BASE), {"errors": [{"message": "head mismatch " + TOKEN}]}], posts=1)

    def test_graphql_partial_data_error_no_retry(self):
        response = mutation(); response["errors"] = [{"message": TOKEN}]
        self.blocked("GRAPHQL_ERROR", [head(BASE), response], posts=1)

    def test_timeout_no_retry(self):
        self.blocked("TRANSPORT_OR_INVALID_JSON", [head(BASE), TimeoutError(TOKEN)], posts=1)

    def test_http_errors_no_retry(self):
        for code in (301, 401, 403, 409, 422, 429, 500, 503):
            with self.subTest(code=code):
                self.blocked(f"HTTP_{code}", [head(BASE), error.HTTPError(s.API + "/graphql", code, TOKEN, {}, None)], posts=1)

    def test_malformed_json_no_retry(self):
        self.blocked("TRANSPORT_OR_INVALID_JSON", [head(BASE), b"not json " + TOKEN.encode()], posts=1)

    def test_malformed_shape_no_retry(self):
        self.blocked("INVALID_MUTATION_RESPONSE", [head(BASE), {"data": None}], posts=1)

    def test_invalid_oid_no_retry(self):
        for sha in ("", BASE, TOKEN):
            with self.subTest(sha=sha):
                self.blocked("INVALID_MUTATION_OID", [head(BASE), mutation(sha)], posts=1)

    def test_unsigned_post_commit(self):
        result = commit(self.changes); result["commit"]["verification"] = {"verified": False, "reason": "unsigned"}
        self.blocked("COMMIT_NOT_VERIFIED", [head(BASE), mutation(), result], posts=1)

    def test_verified_invalid_reason(self):
        result = commit(self.changes); result["commit"]["verification"]["reason"] = "unknown_key"
        self.blocked("COMMIT_NOT_VERIFIED", [head(BASE), mutation(), result], posts=1)

    def test_parent_mismatch(self):
        self.blocked("COMMIT_PARENT_MISMATCH", [head(BASE), mutation(), commit(self.changes, parent=DRIFT)], posts=1)

    def test_multiple_parents(self):
        result = commit(self.changes); result["parents"].append({"sha": DRIFT})
        self.blocked("COMMIT_PARENT_MISMATCH", [head(BASE), mutation(), result], posts=1)

    def test_exact_commit_oid(self):
        self.blocked("COMMIT_OID_MISMATCH", [head(BASE), mutation(), commit(self.changes, sha=DRIFT)], posts=1)

    def test_post_commit_extra_file(self):
        result = commit(self.changes + [s.Change("weather.py", b"x", "modified")])
        self.blocked("COMMIT_FILE_SCOPE_MISMATCH", [head(BASE), mutation(), result], posts=1)

    def test_post_commit_missing_file(self):
        self.blocked("COMMIT_FILE_SCOPE_MISMATCH", [head(BASE), mutation(), commit([])], posts=1)

    def test_post_commit_wrong_blob_sha(self):
        result = commit(self.changes); result["files"][0]["sha"] = DRIFT
        self.blocked("COMMIT_FILE_METADATA_MISMATCH", [head(BASE), mutation(), result], posts=1)

    def test_post_commit_wrong_status(self):
        result = commit(self.changes); result["files"][0]["status"] = "renamed"
        self.blocked("COMMIT_FILE_METADATA_MISMATCH", [head(BASE), mutation(), result], posts=1)

    def test_post_commit_wrong_content(self):
        result = blob(self.changes[0]); result["content"] = "b2xk"
        self.blocked("BLOB_CONTENT_MISMATCH", [head(BASE), mutation(), commit(self.changes), result], posts=1)

    def test_post_commit_bad_blob_encoding(self):
        result = blob(self.changes[0]); result["content"] = "!"
        self.blocked("INVALID_BLOB_ENCODING", [head(BASE), mutation(), commit(self.changes), result], posts=1)

    def test_post_commit_drift(self):
        responses = success(self.changes); responses[-1] = head(DRIFT)
        self.blocked("POST_COMMIT_HEAD_MISMATCH", responses, posts=1)

    def test_post_commit_verification_timeout(self):
        self.blocked("TRANSPORT_OR_INVALID_JSON", [head(BASE), mutation(), TimeoutError(TOKEN)], posts=1)

    def test_missing_token_and_host_restriction(self):
        with self.assertRaisesRegex(s.CollectorError, "MISSING_OR_INVALID_TOKEN"):
            s.GitHubTransport("", FakeOpener([]))
        transport = s.GitHubTransport(TOKEN, FakeOpener([]))
        with self.assertRaisesRegex(s.CollectorError, "INVALID_API_ROUTE"):
            transport._json("GET", "//evil.invalid")
        self.assertIsNone(s.NoRedirect().redirect_request(None, None, 302, None, {}, "https://evil.invalid"))


class LocalCheckoutTests(unittest.TestCase):
    def test_exact_blob_read_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = s.GitCheckout(tmp)
            payload = b"\x00\xff"
            sha = s.blob_oid(payload)
            entry = f"100644 blob {sha}\t{SAFE}\0".encode()
            with mock.patch.object(c, "git", side_effect=[entry, payload]) as git:
                self.assertEqual(c.before(BASE, SAFE), payload)
                self.assertEqual(git.call_args_list, [mock.call("ls-tree", "-z", BASE, "--", SAFE), mock.call("cat-file", "blob", sha)])
            with mock.patch.object(c, "git", return_value=entry.replace(b"100644", b"120000")):
                with self.assertRaisesRegex(s.CollectorError, "UNSUPPORTED_TREE_ENTRY"):
                    c.before(BASE, SAFE)

    def test_local_file_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); c = s.GitCheckout(root)
            self.assertIsNone(c.after(SAFE))
            path = root / SAFE; path.parent.mkdir(); path.write_bytes(b"new")
            self.assertEqual(c.after(SAFE), b"new")
            path.unlink(); path.symlink_to(root / "absent")
            with self.assertRaisesRegex(s.CollectorError, "SYMLINK_OUTPUT"):
                c.after(SAFE)

    def test_staged_paths_are_nul_separated(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = s.GitCheckout(tmp)
            with mock.patch.object(c, "git", return_value=b"data/safecast_cy.json\0name with space\0"):
                self.assertEqual(c.staged(), {SAFE, "name with space"})

    def test_cli_writes_changed_only_after_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            env = {"GITHUB_REPOSITORY": s.REPOSITORY, "GITHUB_REF": "refs/heads/main",
                   "GITHUB_SHA": BASE, "GITHUB_WORKSPACE": tmp, "GITHUB_OUTPUT": str(output), "GITHUB_TOKEN": TOKEN}
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(s, "GitCheckout"), mock.patch.object(s, "GitHubTransport"):
                for outcome, expected, code in ((NEW, "changed=true\n", 0), (None, "changed=false\n", 0),
                                                (s.CollectorError("COMMIT_NOT_VERIFIED"), "", 1),
                                                (TimeoutError(TOKEN), "", 1)):
                    output.write_text("")
                    buf = io.StringIO()
                    kwargs = {"side_effect": outcome} if isinstance(outcome, BaseException) else {"return_value": outcome}
                    with self.subTest(expected=expected, code=code), mock.patch.object(s, "execute", **kwargs), contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                        self.assertEqual(s.main(["safecast"]), code)
                        self.assertEqual(output.read_text(), expected)
                        self.assertNotIn(TOKEN, buf.getvalue())

    def test_cli_non_main_rejected_before_transport(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": s.REPOSITORY, "GITHUB_REF": "refs/heads/dev"}, clear=True), mock.patch.object(s, "GitHubTransport") as transport, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(s.main(["safecast"]), 1)
            transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
