"""Offline preactivation evidence tests; no service or adapter import."""
import importlib.util
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "tools/night_minimum_probe/r85_anchor_review.py"
spec = importlib.util.spec_from_file_location("r85_anchor_review", SOURCE)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

PARENT, HEAD, MAIN, TREE, CHECKOUT = (letter * 40 for letter in "abcde")
PR, CI = 201, 202
TS = "2026-12-13T20:37:40.1234567Z "
LOG = (f"{TS}[command]/usr/bin/git checkout --progress --force refs/remotes/pull/{PR}/merge\n"
       f"{TS}[command]/usr/bin/git log -1 --format=%H\n{TS}{CHECKOUT}\n").encode()


def packet():
    return {
        "pr": {"number": PR, "state": "closed", "merged": True, "base": {"ref": "main"},
               "head": {"sha": HEAD}, "merge_commit_sha": MAIN},
        "main": {"sha": MAIN, "commit": {"verification": {"verified": True, "reason": "valid"},
                                       "tree": {"sha": TREE}}, "parents": [{"sha": PARENT}]},
        "ci": {"id": CI, "event": "pull_request", "head_sha": HEAD, "run_attempt": 1,
               "status": "completed", "conclusion": "success", "path": ".github/workflows/pr_checks.yml"},
        "job": {"id": 203, "run_id": CI, "name": "Offline regressions", "status": "completed",
                "conclusion": "success", "steps": [
                    {"name": name, "status": "completed", "conclusion": "success"}
                    for name in (guard.CHECKOUT_STEP, guard.GUARD_STEP)]},
        "checkout": {"sha": CHECKOUT, "tree": {"sha": TREE},
                     "parents": [{"sha": PARENT}, {"sha": HEAD}]},
    }


class AnchorEvidenceTests(unittest.TestCase):
    def verify(self, evidence, log=LOG, **kw):
        args = dict(expected_pr=PR, expected_head=HEAD, expected_ci=CI, expected_main=MAIN) | kw
        return guard.verify(evidence, log, **args)

    def test_exact_reviewed_squash_pass_never_authorizes_activation(self):
        result = self.verify(packet())
        self.assertEqual((result["anchor"], result["anchor_tree"], result["checkout"]), (MAIN, TREE, CHECKOUT))
        self.assertIs(result["activation_authorized"], False)

    def test_descendant_does_not_replace_adapter_squash_anchor(self):
        with self.assertRaisesRegex(guard.EvidenceError, "ADAPTER_SQUASH_MISMATCH"):
            self.verify(packet(), expected_main="f" * 40)

    def test_wrong_signature_non_squash_stale_ci_and_unrun_guard(self):
        cases = [
            (("main", "commit", "verification", "verified"), False, "SIGNED_ANCHOR_MISMATCH"),
            (("main", "parents"), [], "SQUASH_PARENT_MISMATCH"),
            (("ci", "head_sha"), "f" * 40, "CANONICAL_CI_MISMATCH"),
            (("ci", "run_attempt"), 2, "CANONICAL_CI_MISMATCH"),
            (("job", "run_id"), 1, "CANONICAL_JOB_MISMATCH"),
            (("job", "steps"), [], "CANONICAL_STEP_MISMATCH"),
        ]
        for fields, value, reason in cases:
            with self.subTest(fields=fields):
                subject = packet()
                cursor = subject
                for field in fields[:-1]:
                    cursor = cursor[field]
                cursor[fields[-1]] = value
                with self.assertRaisesRegex(guard.EvidenceError, reason):
                    self.verify(subject)

    def test_checkout_log_requires_single_expected_pr_and_checkout_sha(self):
        variants = [
            (LOG + LOG, "CHECKOUT_LOG_AMBIGUOUS"),
            (LOG.replace(b"/201/merge", b"/444/merge"), "CHECKOUT_LOG_AMBIGUOUS"),
            (LOG.replace(CHECKOUT.encode(), b"no-hash"), "CHECKOUT_SHA_MISSING"),
            (LOG.replace(CHECKOUT.encode(), b"f" * 40), "CHECKOUT_OBJECT_MISMATCH"),
        ]
        for log, reason in variants:
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(guard.EvidenceError, reason):
                    self.verify(packet(), log)

    def test_checkout_must_match_parent_order_and_tree(self):
        for field, value, reason in [
            ("parents", list(reversed(packet()["checkout"]["parents"])), "CHECKOUT_PARENTS_MISMATCH"),
            ("tree", {"sha": "f" * 40}, "CHECKOUT_TREE_MISMATCH"),
        ]:
            with self.subTest(field=field):
                subject = packet()
                subject["checkout"][field] = value
                with self.assertRaisesRegex(guard.EvidenceError, reason):
                    self.verify(subject)

    def test_duplicate_json_keys_and_malformed_evidence_stop(self):
        with self.assertRaisesRegex(guard.EvidenceError, "DUPLICATE_JSON_KEY"):
            guard.unique_pairs([("main", 1), ("main", 2)])
        subject = packet()
        subject["ci"] = {}
        with self.assertRaisesRegex(guard.EvidenceError, "EVIDENCE_SHAPE_INVALID"):
            self.verify(subject)


if __name__ == "__main__":
    unittest.main()
