"""One separately authorized Cyprus shadow pilot. No scheduled/remote writes by import.

The only live GitHub write is a create-only permanent claim after all guards.
Capture reuses R8.4/R8.3, and runs in a separate token-free process.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# python -I deliberately excludes the script directory; only trusted sibling.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import r85_driver as driver

REPO = 'maximovavs/vaybometer-bot'
WORKFLOW = '.github/workflows/cyprus_night_minimum_r85.yml'
SCHEMA = 'cy-night-r85-one-pilot-v1'
CRON = '17 12 * * *'
CLAIM = 'refs/tags/cy-night-r85-one-pilot'
UTC, CY = timezone.utc, ZoneInfo('Asia/Nicosia')
COLLECTORS = {
    '.github/workflows/collect_safecast.yml': frozenset({'data/safecast_cy.json'}),
    '.github/workflows/collect_schumann.yml': frozenset({'schumann_hourly.json', 'schumann_amp_48h.png', 'schumann_amp_7d.png'}),
}
PR145 = ('d23c4a1e953ed78aed50d38967fa227f3a7c47bb', '55a5ffda05b12e5fe6ac4fda0465e9d17585de51', 48653095358)
PR147 = ('75554df1e5a91f1955f90f1fc063c195f9349d7f', '5278bd68784281da63b81acd22983c45ab6e44e8', 48649255288)
TEST_BLOB = '534728ef10dcb9ccbdb67b362ff408bbb4944667'
AUTH_KEYS = frozenset(('schema', 'date', 'anchor', 'anchor_tree', 'adapter_pr', 'adapter_head', 'adapter_ci', 'open_prs', 'authorized_at_utc', 'license_reviewed_at_utc', 'noncommercial_research', 'public_evidence_ok', 'allow_signed_collectors', 'budget_eur'))
SAFETY = driver.SAFETY


def require(value, reason):
    if not value:
        raise driver.Stop(reason)


def now():
    return datetime.now(UTC)


def at(day, hour, minute):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=CY).astimezone(UTC)


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()


def sha40(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value) is not None


def positive(value):
    return type(value) is int and value > 0


def parse_utc(value):
    require(isinstance(value, str), 'UTC_REQUIRED')
    result = datetime.fromisoformat(value)
    require(result.utcoffset() == timedelta(0), 'UTC_REQUIRED')
    return result


def no_duplicate_pairs(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, 'DUPLICATE_JSON_KEY')
        obj[key] = value
    return obj


def loads(raw):
    return json.loads(raw, object_pairs_hook=no_duplicate_pairs)


def open_prs(value):
    require(type(value) is list and len(value) < 100, 'PR_LIST_INCOMPLETE')
    out = []
    for pr in value:
        require(type(pr) is dict and set(pr) == {'number', 'head', 'draft'} and positive(pr['number']) and sha40(pr['head']) and type(pr['draft']) is bool, 'PR_CONTRACT_INVALID')
        out.append(pr)
    require(len({x['number'] for x in out}) == len(out), 'PR_CONTRACT_INVALID')
    return sorted(out, key=lambda x: x['number'])


def parse_auth(raw, clock):
    auth = loads(raw)
    require(type(auth) is dict and set(auth) == AUTH_KEYS and auth['schema'] == SCHEMA, 'AUTH_SCHEMA_INVALID')
    day = date.fromisoformat(auth['date'])
    require(day.isoformat() == auth['date'] and day == clock.astimezone(CY).date(), 'AUTH_DATE_MISMATCH')
    require(all(sha40(auth[k]) for k in ('anchor', 'anchor_tree', 'adapter_head')) and positive(auth['adapter_pr']) and positive(auth['adapter_ci']), 'AUTH_BASELINE_INVALID')
    require(auth['adapter_pr'] not in (145, 147), 'AUTH_ADAPTER_PR_INVALID')
    require(all(auth[k] is True for k in ('noncommercial_research', 'public_evidence_ok', 'allow_signed_collectors')) and type(auth['budget_eur']) is int and auth['budget_eur'] == 0, 'AUTH_POLICY_INVALID')
    reviewed, approved = parse_utc(auth['license_reviewed_at_utc']), parse_utc(auth['authorized_at_utc'])
    require(reviewed <= approved <= clock and timedelta(0) <= at(day, 16, 55) - reviewed <= timedelta(hours=48), 'LICENSE_ATTESTATION_STALE')
    auth['open_prs'] = open_prs(auth['open_prs'])
    require(auth['adapter_pr'] not in {x['number'] for x in auth['open_prs']}, 'AUTH_ADAPTER_PR_OPEN')
    return auth, day


def context(env, auth, day, clock):
    required = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': REPO, 'GITHUB_REF': 'refs/heads/main',
                'GITHUB_EVENT_NAME': 'schedule', 'R85_EVENT_SCHEDULE': CRON, 'GITHUB_RUN_ATTEMPT': '1',
                'GITHUB_WORKFLOW_REF': REPO + '/' + WORKFLOW + '@refs/heads/main',
                'RUNNER_ENVIRONMENT': 'github-hosted', 'RUNNER_OS': 'Linux'}
    require(all(env.get(k) == v for k, v in required.items()), 'RUNNER_CONTEXT_INVALID')
    require(re.fullmatch(r'[1-9][0-9]{0,20}', env.get('GITHUB_RUN_ID', '')) is not None and sha40(env.get('GITHUB_SHA')), 'RUN_IDENTITY_INVALID')
    require(clock.astimezone(CY).date() == day and clock < at(day, 16, 55), 'LAUNCH_WINDOW_CLOSED')
    return {'run_id': int(env['GITHUB_RUN_ID']), 'checkout_sha': env['GITHUB_SHA'], 'auth_sha256': digest(auth)}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GitHub:
    """Fixed-repo API only; no retries, no token in redirected log requests."""
    def __init__(self, token, deadline, *, clock=now):
        require(isinstance(token, str) and bool(token), 'GITHUB_TOKEN_MISSING')
        self.token, self.deadline, self.clock = token, deadline, clock
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))

    def _request(self, url, *, method='GET', body=None, token=True, statuses=(200,), limit=4*1024*1024):
        require(self.clock() < self.deadline, 'GUARD_DEADLINE')
        headers = {'User-Agent': 'vaybometer-r85-guard', 'Accept': 'application/vnd.github+json'}
        if token:
            headers.update(Authorization='Bearer '+self.token, **{'X-GitHub-Api-Version': '2022-11-28'})
        if body is not None:
            headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers=headers, method=method)
        try:
            response = self.opener.open(request, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        except (OSError, ValueError):
            raise driver.Stop('GITHUB_TRANSPORT_FAILURE') from None
        with response:
            code = response.code
            require(code in statuses, 'GITHUB_HTTP_REJECTED')
            location = response.headers.get('Location')
            raw = response.read(limit+1) if code not in (302, 307) else b''
            require(len(raw) <= limit, 'GITHUB_RESPONSE_LIMIT')
        require(self.clock() < self.deadline, 'GUARD_DEADLINE')
        return code, raw, location

    def get(self, suffix):
        require(suffix == '' or suffix.startswith('/'), 'GITHUB_PATH_INVALID')
        _, raw, _ = self._request('https://api.github.com/repos/'+REPO+suffix)
        return loads(raw)

    def job_log(self, job):
        require(positive(job), 'JOB_ID_INVALID')
        code, raw, location = self._request(f'https://api.github.com/repos/{REPO}/actions/jobs/{job}/logs', statuses=(200,302,307))
        if code != 200:
            require(isinstance(location, str), 'LOG_REDIRECT_INVALID')
            p = urllib.parse.urlsplit(location)
            host = p.hostname or ''
            require(p.scheme == 'https' and p.username is None and p.password is None and p.port in (None,443) and not p.fragment and host.endswith(('.blob.core.windows.net', '.actions.githubusercontent.com', '.githubusercontent.com')), 'LOG_REDIRECT_INVALID')
            _, raw, _ = self._request(location, token=False)
        return raw

    def claim(self, sha):
        require(sha40(sha), 'CLAIM_SHA_INVALID')
        # Exactly one POST. 201 is the only success, no existing-ref recovery.
        _, raw, _ = self._request('https://api.github.com/repos/'+REPO+'/git/refs', method='POST', body={'ref': CLAIM, 'sha': sha}, statuses=(201,))
        return loads(raw)


def verified(commit):
    v = commit['commit']['verification']
    require(v.get('verified') is True and v.get('reason') == 'valid' and sha40(commit.get('sha')) and sha40(commit['commit']['tree']['sha']), 'SIGNATURE_INVALID')
    return commit


def exact_commit(api, sha):
    require(sha40(sha), 'COMMIT_SHA_INVALID')
    c = verified(api.get('/commits/'+sha))
    require(c['sha'] == sha, 'COMMIT_ID_MISMATCH')
    return c


def exact_ci(api, run_id, head, *, expected_path='.github/workflows/pr_checks.yml'):
    run = api.get('/actions/runs/'+str(run_id))
    require(run.get('id') == run_id and run.get('head_sha') == head and run.get('run_attempt') == 1 and run.get('status') == 'completed' and run.get('conclusion') == 'success' and run.get('path') == expected_path, 'CANONICAL_CI_MISMATCH')
    return {'id': run_id, 'head': head, 'attempt': 1, 'conclusion': 'success'}


def merged_pr(api, number, head, merge, ci_id):
    pr = api.get('/pulls/'+str(number))
    require(pr.get('number') == number and pr.get('merged') is True and pr.get('state') == 'closed' and pr.get('merge_commit_sha') == merge and pr['head']['sha'] == head and pr['base']['ref'] == 'main', 'MERGED_PR_MISMATCH')
    return {'number': number, 'merge': merge, 'head': head, 'ci': exact_ci(api, ci_id, head)}


def current_main(api):
    b = api.get('/branches/main')
    c = verified(b['commit'])
    return c['sha'], c['commit']['tree']['sha']


def current_prs(api):
    rows = api.get('/pulls?state=open&per_page=100')
    require(type(rows) is list and len(rows) < 100 and all(x.get('state') == 'open' for x in rows), 'PR_LIST_INCOMPLETE')
    return open_prs([{'number': x['number'], 'head': x['head']['sha'], 'draft': x['draft']} for x in rows])


def collector_proof(api, commit, parent):
    files = commit.get('files')
    require(type(files) is list and 0 < len(files) <= 3 and all(x.get('status') == 'modified' and 'previous_filename' not in x for x in files), 'COLLECTOR_SCOPE_INVALID')
    paths = {x['filename'] for x in files}
    matches = [path for path, allowed in COLLECTORS.items() if paths <= allowed]
    require(len(paths) == len(files) and len(matches) == 1 and (commit.get('author') or {}).get('login') == 'github-actions[bot]', 'COLLECTOR_SCOPE_INVALID')
    path = matches[0]
    stamp = parse_utc(commit['commit']['committer']['date'])
    runs = api.get('/actions/runs?head_sha='+parent+'&per_page=100')
    require(type(runs.get('total_count')) is int and runs['total_count'] <= 100 and len(runs['workflow_runs']) == runs['total_count'], 'COLLECTOR_RUN_LIST_INCOMPLETE')
    candidates = [r for r in runs['workflow_runs'] if r.get('head_sha') == parent and r.get('path') == path and r.get('head_branch') == 'main' and r.get('event') == 'schedule' and r.get('run_attempt') == 1 and r.get('status') == 'completed' and r.get('conclusion') == 'success' and parse_utc(r['created_at']) <= stamp <= parse_utc(r['updated_at'])]
    require(len(candidates) == 1 and positive(candidates[0]['id']), 'COLLECTOR_RUN_UNPROVEN')
    run = candidates[0]
    jobs = api.get(f"/actions/runs/{run['id']}/jobs?per_page=100")
    require(type(jobs.get('total_count')) is int and jobs['total_count'] <= 100 and len(jobs['jobs']) == jobs['total_count'], 'COLLECTOR_JOB_LIST_INCOMPLETE')
    valid = [j for j in jobs['jobs'] if j.get('conclusion') == 'success' and any(s.get('name','').startswith('Commit & push if changed') and s.get('conclusion') == 'success' for s in j.get('steps', []))]
    require(len(valid) == 1 and positive(valid[0]['id']), 'COLLECTOR_JOB_UNPROVEN')
    raw = api.job_log(valid[0]['id'])
    cleaned = re.sub(r'\x1b\[[0-9;]*m', '', raw.decode('utf-8', errors='strict'))
    marker = 'Signed collector commit verified: '+commit['sha']
    found = [line for line in cleaned.splitlines() if line.endswith(marker) and re.match(r'^\d{4}-\d{2}-\d{2}T[^ ]+ ', line)]
    require(len(found) == 1, 'COLLECTOR_COMMIT_LOG_UNPROVEN')
    return {'sha': commit['sha'], 'parent': parent, 'tree': commit['commit']['tree']['sha'], 'paths': sorted(paths), 'workflow': path, 'run_id': run['id'], 'job_id': valid[0]['id'], 'log_sha256': hashlib.sha256(raw).hexdigest(), 'verified_marker': marker}


def reconcile(api, auth, main, tree, checkout):
    anchor = exact_commit(api, auth['anchor'])
    require(anchor['commit']['tree']['sha'] == auth['anchor_tree'], 'ANCHOR_TREE_MISMATCH')
    chain, seen, cursor = [], {auth['anchor']: auth['anchor_tree']}, main
    while cursor != auth['anchor']:
        require(len(chain) < 8 and cursor not in seen, 'COLLECTOR_CHAIN_LIMIT')
        commit = exact_commit(api, cursor)
        parents = commit.get('parents')
        require(type(parents) is list and len(parents) == 1 and sha40(parents[0].get('sha')), 'COLLECTOR_PARENT_INVALID')
        parent = parents[0]['sha']
        chain.append(collector_proof(api, commit, parent))
        seen[cursor] = commit['commit']['tree']['sha']
        cursor = parent
    require(seen.get(main) == tree and checkout in seen, 'CHECKOUT_OR_MAIN_TREE_MISMATCH')
    return seen[checkout], list(reversed(chain))


def guard(api, auth, day, ctx, checked):
    repo = api.get('')
    require(repo.get('full_name') == REPO and repo.get('private') is False and repo.get('visibility') == 'public' and repo.get('default_branch') == 'main', 'REPO_OR_FREE_RUNNER_MISMATCH')
    run = api.get('/actions/runs/'+str(ctx['run_id']))
    require(run.get('id') == ctx['run_id'] and run.get('event') == 'schedule' and run.get('path') == WORKFLOW and run.get('head_sha') == ctx['checkout_sha'] and run.get('head_branch') == 'main' and run.get('run_attempt') == 1 and run.get('status') == 'in_progress' and parse_utc(run['created_at']).astimezone(CY).date() == day, 'LIVE_RUN_IDENTITY_MISMATCH')
    main, tree = current_main(api)
    require(current_prs(api) == auth['open_prs'], 'OPEN_PR_DRIFT')
    prs = [merged_pr(api, 145, *PR145), merged_pr(api, 147, *PR147), merged_pr(api, auth['adapter_pr'], auth['adapter_head'], auth['anchor'], auth['adapter_ci'])]
    checkout_tree, drift = reconcile(api, auth, main, tree, ctx['checkout_sha'])
    require(current_main(api) == (main, tree) and current_prs(api) == auth['open_prs'], 'GUARD_DRIFT_DURING_CHECK')
    return dict(repository=REPO, date=day.isoformat(), main=main, tree=tree, checkout_tree=checkout_tree, verified=True, reason='valid', open_prs=auth['open_prs'], merged_prs=prs, collector_drift=drift, checked_at_utc=checked.isoformat(), noncommercial_research=True, license_docs_checked=True, license_basis='OWNER_ATTESTATION_REVIEW_WITHIN_48H', license_reviewed_at_utc=auth['license_reviewed_at_utc'], budget_eur=0, **ctx, **SAFETY)


def guard_fresh(report, clock, day):
    checked = parse_utc(report['checked_at_utc'])
    require(at(day,16,50) <= checked <= clock < at(day,16,55), 'GUARD_OR_LAUNCH_WINDOW_CLOSED')
    require(at(day,16,55)-checked <= timedelta(minutes=5) and clock-checked <= timedelta(minutes=5), 'GUARD_REPORT_STALE')


def local_guard(repo, report):
    require(driver.git_read(repo,'rev-parse','--show-toplevel') == str(repo), 'NOT_REPO_ROOT')
    require(driver.git_read(repo,'rev-parse','HEAD') == report['checkout_sha'] and driver.git_read(repo,'rev-parse','HEAD^{tree}') == report['checkout_tree'], 'LOCAL_BASELINE_MISMATCH')
    require(not driver.git_read(repo,'status','--porcelain','--untracked-files=all'), 'LOCAL_DIRTY')
    driver.local_files(repo)
    require(driver.blob((repo/'tests/test_cyprus_shadow_capture_r83.py').read_bytes()) == TEST_BLOB, 'FIXTURE_BLOB_MISMATCH')
    for path in (WORKFLOW, 'tools/night_minimum_probe/r85_autonomous.py', 'tools/night_minimum_probe/r85_driver.py'):
        p = repo/path
        require(p.is_file() and not p.is_symlink() and driver.blob(p.read_bytes()) == driver.git_read(repo,'rev-parse','HEAD:'+path), 'ADAPTER_BLOB_MISMATCH')


def wait_preflight(day, *, clock=now, sleep=time.sleep):
    while True:
        t = clock()
        require(t.astimezone(CY).date() == day and t < at(day,16,54), 'PREFLIGHT_WINDOW_CLOSED')
        if t >= at(day,16,50):
            return t
        sleep(min(15, (at(day,16,50)-t).total_seconds()))


def write(path, obj):
    try:
        driver.write(path, obj)
    except FileExistsError:
        raise driver.Stop('EVIDENCE_ALREADY_EXISTS') from None


def acquire(api, root, report, auth, day, *, clock=now):
    guard_fresh(report, clock(), day)
    require(clock() < at(day,16,54), 'CLAIM_WINDOW_CLOSED')
    write(root/'guard.json', report)
    attempt = {'ref': CLAIM, 'sha': report['main'], 'run_id': report['run_id'], 'auth_sha256': digest(auth), 'report_sha256': digest(report), 'attempted_at_utc': clock().isoformat()}
    # Durable intent first. If the POST or receipt is ambiguous, never retry.
    write(root/'claim_attempt.json', attempt)
    created = api.claim(report['main'])
    require(created.get('ref') == CLAIM and created.get('object',{}).get('type') == 'commit' and created['object'].get('sha') == report['main'], 'CLAIM_RESPONSE_MISMATCH')
    write(root/'claim_receipt.json', {**attempt, 'status': 'CREATED_201', 'created_at_utc': clock().isoformat()})


def prepare(repo, root, env):
    auth, day = parse_auth(env.get('R85_AUTHORIZATION',''), now())
    ctx = context(env, auth, day, now())
    write(root/'authorization.json', auth)
    checked = wait_preflight(day)
    api = GitHub(env.get('GH_TOKEN',''), at(day,16,54))
    report = guard(api, auth, day, ctx, checked)
    local_guard(repo, report)
    # Recheck after local work, before the one authorized ref mutation.
    require(current_main(api) == (report['main'],report['tree']) and current_prs(api) == auth['open_prs'], 'GUARD_DRIFT_DURING_CHECK')
    acquire(api, root, report, auth, day, clock=now)
    # A main/PR change racing the ref creation consumes the claim but cannot
    # authorize capture. Keep the claim forever even on this STOP.
    require(current_main(api) == (report['main'],report['tree']) and current_prs(api) == auth['open_prs'], 'POST_CLAIM_DRIFT')
    guard_fresh(report, now(), day)
    receipt = loads((root/'claim_receipt.json').read_bytes())
    write(root/'ready.json', {'receipt_sha256':digest(receipt), 'report_sha256':digest(report), 'post_claim_checked_at_utc':now().isoformat()})


def verify_claim(root, auth, day, ctx, clock):
    report = loads((root/'guard.json').read_bytes())
    receipt = loads((root/'claim_receipt.json').read_bytes())
    attempt = loads((root/'claim_attempt.json').read_bytes())
    ready = loads((root/'ready.json').read_bytes())
    require(report.get('date') == day.isoformat() and all(report.get(k)==v for k,v in ctx.items()) and report.get('repository') == REPO and report.get('verified') is True and report.get('reason') == 'valid' and report.get('noncommercial_research') is True and report.get('license_docs_checked') is True and report.get('budget_eur') == 0 and all(report.get(k) == v for k,v in SAFETY.items()), 'CAPTURE_GUARD_MISMATCH')
    require(receipt == {**attempt, 'status':'CREATED_201', 'created_at_utc': receipt.get('created_at_utc')} and attempt.get('ref') == CLAIM and attempt.get('sha') == report['main'] and attempt.get('run_id') == ctx['run_id'] and attempt.get('auth_sha256') == digest(auth) and attempt.get('report_sha256') == digest(report), 'CLAIM_RECEIPT_MISMATCH')
    require(parse_utc(report['checked_at_utc']) <= parse_utc(attempt['attempted_at_utc']) <= parse_utc(receipt['created_at_utc']) <= clock, 'CLAIM_CLOCK_MISMATCH')
    require(ready.get('receipt_sha256') == digest(receipt) and ready.get('report_sha256') == digest(report) and parse_utc(receipt['created_at_utc']) <= parse_utc(ready['post_claim_checked_at_utc']) <= clock, 'POST_CLAIM_GUARD_MISMATCH')
    guard_fresh(report, clock, day)
    return report


def capture(repo, root, env):
    require(sys.platform.startswith('linux') and sys.version_info[:2] == (3,11) and sys.flags.isolated and sys.flags.dont_write_bytecode, 'LINUX_PY311_ISOLATED_REQUIRED')
    require(not any(k in env for k in ('GH_TOKEN','GITHUB_TOKEN','ACTIONS_RUNTIME_TOKEN','ACTIONS_ID_TOKEN_REQUEST_TOKEN')), 'CAPTURE_CREDENTIALS_PRESENT')
    auth, day = parse_auth(env.get('R85_AUTHORIZATION',''), now())
    ctx = context(env, auth, day, now())
    report = verify_claim(root, auth, day, ctx, now())
    local_guard(repo, report)
    driver.configure(report)
    guard_fresh(report, now(), day)
    # A local exclusive marker complements the permanent remote claim. Never resume.
    write(root/'capture_started.json', {'run_id':ctx['run_id'], 'report_sha256':digest(report), 'started_at_utc':now().isoformat()})
    result = driver.run_live(repo, root/'pilot', root/'guard.json')
    write(root/'capture_terminal.json', {'status':result['status'], 'reason':result['reason'], 'ended_at_utc':now().isoformat()})
    return 0 if result['status'] == 'SHADOW_PILOT_COMPLETE' else 2


def finalize(root, destination):
    # Preserve complete driver archive or partial raw envelopes after a killed
    # process. Do not infer request counts from an attempt marker.
    root = root.resolve()
    require(not destination.resolve().is_relative_to(root), 'ARCHIVE_PATH_INVALID')
    started = (root/'capture_started.json').exists()
    terminal = None
    if (root/'capture_terminal.json').is_file():
        terminal = loads((root/'capture_terminal.json').read_bytes())
    manifest_path = root/'pilot'/'manifest.json'
    driver_zip = root/'pilot'/'R84_Evidence.zip'
    driver_hash = root/'pilot'/'R84_Evidence.zip.sha256'
    status = 'STOP'
    reason = 'NO_VERIFIED_TERMINAL'
    counts = {'confirmed_get_invocations':0, 'confirmed_connection_attempts':0, 'get_invocations_upper_bound':3 if started else 0, 'connection_attempts_upper_bound':3 if started else 0, 'actual_counts_exact':not started}
    archive_valid = False
    if terminal and manifest_path.is_file() and driver_zip.is_file() and driver_hash.is_file():
        try:
            manifest = loads(manifest_path.read_bytes())
            require(driver_hash.read_text().split()[0] == driver.sha(driver_zip.read_bytes()), 'DRIVER_ARCHIVE_HASH_MISMATCH')
            with zipfile.ZipFile(driver_zip) as z:
                require(z.testzip() is None and z.read('manifest.json') == manifest_path.read_bytes(), 'DRIVER_ARCHIVE_INVALID')
                index = manifest['files']
                require(type(index) is dict and len(z.namelist()) == len(set(z.namelist())) and set(z.namelist()) == set(index)|{'manifest.json'}, 'DRIVER_ARCHIVE_COVERAGE_INVALID')
                for name, info in index.items():
                    data = z.read(name)
                    require(len(data) == info['bytes'] and driver.sha(data) == info['sha256'], 'DRIVER_ARCHIVE_MEMBER_INVALID')
            require(started and (root/'ready.json').is_file() and manifest.get('evidence_mode') == 'SHADOW_CAPTURE' and all(manifest.get(k)==v for k,v in SAFETY.items()) and manifest.get('status') == terminal.get('status') and manifest.get('reason') == terminal.get('reason'), 'DRIVER_TERMINAL_MISMATCH')
            verified_counts = {k:manifest[k] for k in counts}
            require(all(type(verified_counts[k]) is int and 0 <= verified_counts[k] <= 3 for k in counts if k!='actual_counts_exact') and type(verified_counts['actual_counts_exact']) is bool, 'DRIVER_COUNTS_INVALID')
            for low, high in (('confirmed_get_invocations','get_invocations_upper_bound'), ('confirmed_connection_attempts','connection_attempts_upper_bound')):
                require(verified_counts[low] <= verified_counts[high] and (not verified_counts['actual_counts_exact'] or verified_counts[low] == verified_counts[high]), 'DRIVER_COUNTS_INVALID')
            if manifest['status'] == 'SHADOW_PILOT_COMPLETE':
                require(verified_counts['actual_counts_exact'] is True and all(verified_counts[k] == 3 for k in counts if k!='actual_counts_exact') and len(manifest['records']) == len(manifest['completed']) == len(manifest['results']) == 3 and all(x['evidence_class'] == 'SHADOW_CAPTURE' for x in manifest['records']), 'DRIVER_COMPLETE_UNPROVEN')
                status = 'SHADOW_PILOT_COMPLETE'
            counts = verified_counts
            reason = terminal.get('reason')
            archive_valid = True
        except Exception:
            # Keep original bytes; an invalid/partial archive cannot upgrade counts.
            reason = 'DRIVER_EVIDENCE_INVALID'
    elif terminal:
        reason = 'DRIVER_EVIDENCE_INCOMPLETE'
    else:
        for name in ('capture_stop.json','prepare_stop.json','gate_stop.json'):
            stop_path = root/name
            if stop_path.is_file():
                try:
                    r = loads(stop_path.read_bytes()).get('reason')
                    if isinstance(r,str) and re.fullmatch(r'[A-Z0-9_]{1,100}', r):
                        reason = r; break
                except Exception:
                    pass
    entries = {}
    total = 0
    for p in sorted(root.rglob('*')):
        require(not p.is_symlink(), 'EVIDENCE_SYMLINK')
        if p.is_dir():
            continue
        require(p.is_file(), 'EVIDENCE_ENTRY_INVALID')
        # Completed driver ZIP already retains the unmodified envelopes/raw bytes.
        rel = p.relative_to(root).as_posix()
        if archive_valid and rel.startswith('pilot/session/'):
            continue
        size = p.stat().st_size
        total += size
        require(total <= 96*1024*1024, 'EVIDENCE_SIZE_LIMIT')
        entries[rel] = p.read_bytes()
    summary = dict(schema='cy-night-r85-evidence-v1',status=status,reason=reason, capture_started=started, claim_state=('CONFIRMED_CREATED' if (root/'claim_receipt.json').exists() else 'ATTEMPTED_UNCONFIRMED' if (root/'claim_attempt.json').exists() else 'NOT_ATTEMPTED'), budget_eur=0, max_provider_gets=3, ended_at_utc=now().isoformat(), attribution=['Cyprus Department of Meteorology — National Open Data Portal dataset 405 (CC BY 4.0)','Open-Meteo / ECMWF IFS — noncommercial diagnostic research only'], **counts, **SAFETY, files={k:{'bytes':len(v),'sha256':driver.sha(v)} for k,v in entries.items()})
    with zipfile.ZipFile(destination,'x',zipfile.ZIP_DEFLATED) as z:
        for name, raw in entries.items(): z.writestr(name,raw)
        z.writestr('R85_manifest.json',json.dumps(summary,indent=2,sort_keys=True)+'\n')
    destination.with_suffix('.zip.sha256').write_text(driver.sha(destination.read_bytes())+'  '+destination.name+'\n')
    print(json.dumps({k:summary[k] for k in ('status','reason','claim_state','capture_started','confirmed_get_invocations','get_invocations_upper_bound','actual_counts_exact')},sort_keys=True))
    return summary


def cli():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('phase',choices=('prepare','capture','finalize'))
    ap.add_argument('--repo',required=True,type=Path)
    ap.add_argument('--evidence',required=True,type=Path)
    args=ap.parse_args(); repo=args.repo.resolve(); root=args.evidence.resolve()
    require(root.is_dir() and not root.is_relative_to(repo) and not repo.is_relative_to(root), 'EVIDENCE_ROOT_INVALID')
    if args.phase == 'finalize':
        result = finalize(root,root.parent/'R85_Evidence.zip')
        return 0 if result['status'] == 'SHADOW_PILOT_COMPLETE' else 2
    try:
        if args.phase == 'prepare':
            require(sys.platform.startswith('linux') and sys.version_info[:2] == (3,11) and sys.flags.isolated and sys.flags.dont_write_bytecode, 'LINUX_PY311_ISOLATED_REQUIRED')
            prepare(repo,root,os.environ); return 0
        return capture(repo,root,os.environ)
    except (Exception, KeyboardInterrupt) as exc:
        reason = str(exc) if isinstance(exc, driver.Stop) and re.fullmatch(r'[A-Z0-9_]{1,100}',str(exc)) else 'ADAPTER_FAILURE'
        write(root/(args.phase+'_stop.json'), {'status':'STOP','reason':reason,'at_utc':now().isoformat(),**SAFETY})
        print('STOP: '+reason,file=sys.stderr); return 2


if __name__ == '__main__':
    raise SystemExit(cli())
