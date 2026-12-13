"""Qualify saved R8.5 squash and canonical checkout evidence; offline only."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


class EvidenceError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise EvidenceError(reason)


def sha40(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}", value) is not None


def number(value):
    return type(value) is int and value > 0


def unique_pairs(items):
    result = {}
    for key, value in items:
        check(key not in result, "DUPLICATE_JSON_KEY")
        result[key] = value
    return result


CHECKOUT_STEP = "Run actions/checkout@v4"
GUARD_STEP = "Run R8.5 autonomous shadow pilot guards offline"
TIMESTAMP = r"\d{4}-\d{2}-\d{2}T[^ ]+ "
GIT_COMMAND = r"\[command\]/usr/bin/git "
GIT_LOG = re.compile(TIMESTAMP + GIT_COMMAND + r"log -1 --format=%H")
GIT_SHA = re.compile(TIMESTAMP + r"([a-f0-9]{40})")


def checkout_sha(log, pr_number):
    lines = re.sub(r"\x1b\[[0-9;]*m", "", log.decode("utf-8")).splitlines()
    ref = re.compile(TIMESTAMP + GIT_COMMAND + r"checkout --progress --force refs/remotes/pull/" + str(pr_number) + r"/merge")
    before = [i for i, line in enumerate(lines) if ref.fullmatch(line)]
    after = [i for i, line in enumerate(lines) if GIT_LOG.fullmatch(line)]
    check(len(before) == len(after) == 1 and before[0] < after[0] < len(lines) - 1, "CHECKOUT_LOG_AMBIGUOUS")
    sha = GIT_SHA.fullmatch(lines[after[0] + 1])
    check(sha is not None, "CHECKOUT_SHA_MISSING")
    return sha[1]


def verify(packet, log, *, expected_pr, expected_head, expected_ci, expected_main):
    check(number(expected_pr) and expected_pr not in (145, 147) and number(expected_ci)
          and sha40(expected_head) and sha40(expected_main), "EXPECTED_IDENTITY_INVALID")
    check(type(packet) is dict and set(packet) == {"pr", "main", "ci", "job", "checkout"},
          "EVIDENCE_SHAPE_INVALID")
    pr, main, ci, job, checkout = (packet[key] for key in ("pr", "main", "ci", "job", "checkout"))
    try:
        check(pr["number"] == expected_pr and pr["state"] == "closed" and pr["merged"] is True
              and pr["base"]["ref"] == "main" and pr["head"]["sha"] == expected_head
              and pr["merge_commit_sha"] == expected_main, "ADAPTER_SQUASH_MISMATCH")
        vm = main["commit"]["verification"]
        check(main["sha"] == expected_main and vm["verified"] is True and vm["reason"] == "valid"
              and sha40(main["commit"]["tree"]["sha"]), "SIGNED_ANCHOR_MISMATCH")
        parent = [p["sha"] for p in main["parents"]]
        check(len(parent) == 1 and sha40(parent[0]), "SQUASH_PARENT_MISMATCH")
        check(ci["id"] == expected_ci and ci["event"] == "pull_request" and ci["head_sha"] == expected_head
              and type(ci["run_attempt"]) is int and ci["run_attempt"] == 1 and ci["status"] == "completed"
              and ci["conclusion"] == "success" and ci["path"] == ".github/workflows/pr_checks.yml",
              "CANONICAL_CI_MISMATCH")
        check(number(job["id"]) and job["run_id"] == expected_ci and job["name"] == "Offline regressions"
              and job["status"] == "completed" and job["conclusion"] == "success", "CANONICAL_JOB_MISMATCH")
        for name in (CHECKOUT_STEP, GUARD_STEP):
            steps = [step for step in job["steps"] if step["name"] == name]
            check(len(steps) == 1 and steps[0]["status"] == "completed" and steps[0]["conclusion"] == "success",
                  "CANONICAL_STEP_MISMATCH")
        checked = checkout_sha(log, expected_pr)
        check(checkout["sha"] == checked, "CHECKOUT_OBJECT_MISMATCH")
        check([p["sha"] for p in checkout["parents"]] == [parent[0], expected_head],
              "CHECKOUT_PARENTS_MISMATCH")
        check(checkout["tree"]["sha"] == main["commit"]["tree"]["sha"], "CHECKOUT_TREE_MISMATCH")
    except (KeyError, TypeError, UnicodeDecodeError) as e:
        raise EvidenceError("EVIDENCE_SHAPE_INVALID") from e
    return {"offline_anchor_evidence": "PASS", "activation_authorized": False, "adapter_pr": expected_pr,
            "anchor": expected_main, "anchor_tree": checkout["tree"]["sha"], "adapter_head": expected_head,
            "adapter_ci": expected_ci, "job": job["id"], "checkout": checked,
            "job_log_sha256": hashlib.sha256(log).hexdigest()}


def entrypoint():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("job_log", type=Path)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--head", required=True)
    parser.add_argument("--ci", required=True, type=int)
    parser.add_argument("--main", required=True)
    args = parser.parse_args()
    try:
        result = verify(json.loads(args.snapshot.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs),
                        args.job_log.read_bytes(), expected_pr=args.pr, expected_head=args.head,
                        expected_ci=args.ci, expected_main=args.main)
    except (EvidenceError, OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        print(json.dumps({"offline_anchor_evidence": "STOP", "reason": str(e), "activation_authorized": False}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(entrypoint())
