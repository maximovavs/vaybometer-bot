"""R8.5 targeted offline gates; real R8.3 fake transport, no live calls."""
from __future__ import annotations

import copy
import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/night_minimum_probe'))
import r85_autonomous as a
import r85_driver as d

DAY = date(2026,12,12)
ANCHOR, ANCHOR_TREE = 'a'*40, 'b'*40
NEW, NEW_TREE = 'c'*40, 'd'*40
HEAD = 'e'*40
PR = {'number':148,'head':'f'*40,'draft':True}
CHECKED = a.at(DAY,16,50)+timedelta(seconds=5)
CLOCK = a.at(DAY,16,52)


def auth(**kw):
    return dict(schema=a.SCHEMA,date=DAY.isoformat(),anchor=ANCHOR,anchor_tree=ANCHOR_TREE,adapter_pr=999,adapter_head=HEAD,adapter_ci=9001,open_prs=[PR.copy()],authorized_at_utc=a.at(DAY,9,0).isoformat(),license_reviewed_at_utc=a.at(DAY,8,0).isoformat(),noncommercial_research=True,public_evidence_ok=True,allow_signed_collectors=True,budget_eur=0) | kw


def env(**kw):
    return {'GITHUB_ACTIONS':'true','GITHUB_REPOSITORY':a.REPO,'GITHUB_REF':'refs/heads/main','GITHUB_EVENT_NAME':'schedule','R85_EVENT_SCHEDULE':a.CRON,'GITHUB_RUN_ATTEMPT':'1','GITHUB_WORKFLOW_REF':a.REPO+'/'+a.WORKFLOW+'@refs/heads/main','RUNNER_ENVIRONMENT':'github-hosted','RUNNER_OS':'Linux','GITHUB_RUN_ID':'123','GITHUB_SHA':ANCHOR} | kw


def commit(sha, tree, parent=None, files=()):
    return {'sha':sha,'commit':{'tree':{'sha':tree},'verification':{'verified':True,'reason':'valid'},'committer':{'date':a.at(DAY,12,0).isoformat()}},'parents':[] if parent is None else [{'sha':parent}],'files':[{'filename':x,'status':'modified'} for x in files],'author':{'login':'github-actions[bot]'}}


def ci(i,h,path='.github/workflows/pr_checks.yml'):
    return dict(id=i,head_sha=h,run_attempt=1,status='completed',conclusion='success',path=path)


class FakeAPI:
    """In-memory transport; no GitHub or weather connections."""
    def __init__(self, *, drift=False):
        self.gets=[]; self.posts=[]; self.logs=[]; self.claimed=False
        self.data={'':{'full_name':a.REPO,'private':False,'visibility':'public','default_branch':'main'},'/actions/runs/123':dict(id=123,event='schedule',path=a.WORKFLOW,head_sha=ANCHOR,head_branch='main',run_attempt=1,status='in_progress',created_at=a.at(DAY,14,17).isoformat()),'/commits/'+ANCHOR:commit(ANCHOR,ANCHOR_TREE),'/pulls?state=open&per_page=100':[{'number':148,'head':{'sha':PR['head']},'draft':True,'state':'open'}]}
        self.data['/branches/main']={'commit':commit(NEW,NEW_TREE) if drift else commit(ANCHOR,ANCHOR_TREE)}
        for n,(h,m,r) in ((145,a.PR145),(147,a.PR147),(999,(HEAD,ANCHOR,9001))):
            self.data['/pulls/'+str(n)]={'number':n,'merged':True,'state':'closed','merge_commit_sha':m,'head':{'sha':h},'base':{'ref':'main'}}
            self.data['/actions/runs/'+str(r)]=ci(r,h)
        if drift:
            path='.github/workflows/collect_safecast.yml'
            self.data['/commits/'+NEW]=commit(NEW,NEW_TREE,ANCHOR,['data/safecast_cy.json'])
            self.data['/actions/runs?head_sha='+ANCHOR+'&per_page=100']={'total_count':1,'workflow_runs':[dict(id=567,head_sha=ANCHOR,path=path,head_branch='main',event='schedule',run_attempt=1,status='completed',conclusion='success',created_at=a.at(DAY,11,59).isoformat(),updated_at=a.at(DAY,12,1).isoformat())]}
            self.data['/actions/runs/567/jobs?per_page=100']={'total_count':1,'jobs':[{'id':789,'conclusion':'success','steps':[{'name':'Commit & push if changed','conclusion':'success'}]}]}
        self.log=f'2026-12-12T10:00:02.000Z Signed collector commit verified: {NEW}\n'.encode()
    def get(self,path):
        self.gets.append(path); return copy.deepcopy(self.data[path])
    def job_log(self,job):
        self.logs.append(job); return self.log
    def claim(self,sha):
        self.posts.append(sha)
        if self.claimed: raise d.Stop('GITHUB_HTTP_REJECTED')
        self.claimed=True
        return {'ref':a.CLAIM,'object':{'type':'commit','sha':sha}}


class R85Tests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)
        self.config=auth(); self.ctx=a.context(env(),self.config,DAY,CLOCK)
    def run_guard(self,api=None):
        return a.guard(api or FakeAPI(),self.config,DAY,self.ctx,CHECKED)
    def ready(self,api=None):
        api=api or FakeAPI(); report=self.run_guard(api)
        a.acquire(api,self.root,report,self.config,DAY,clock=lambda:CLOCK)
        receipt=a.loads((self.root/'claim_receipt.json').read_bytes())
        a.write(self.root/'ready.json',{'receipt_sha256':a.digest(receipt),'report_sha256':a.digest(report),'post_claim_checked_at_utc':CLOCK.isoformat()})
        return report,api
    def assert_rejected(self,fn,reason=None):
        with self.assertRaises((d.Stop,ValueError,TypeError,KeyError,FileNotFoundError)) as cm: fn()
        if reason:self.assertIn(reason,str(cm.exception))
    def test_exact_authorization_and_license(self):
        cfg,day=a.parse_auth(json.dumps(self.config),CLOCK)
        self.assertEqual((cfg,day),(self.config,DAY))
        for changes in ({'date':'2026-12-11'},{'budget_eur':False},{'budget_eur':1},{'noncommercial_research':False},{'public_evidence_ok':False},{'allow_signed_collectors':False},{'license_reviewed_at_utc':(CLOCK-timedelta(days=3)).isoformat()},{'authorized_at_utc':(CLOCK+timedelta(minutes=1)).isoformat()},{'adapter_pr':148},{'extra':True},{'open_prs':[PR,PR]},{'anchor':'bad'},{'adapter_ci':True}):
            with self.subTest(changes=changes):self.assert_rejected(lambda:a.parse_auth(json.dumps(auth(**changes)),CLOCK))
        self.assert_rejected(lambda:a.parse_auth('{"date":"2026-12-12","date":"2026-12-12"}',CLOCK),'DUPLICATE_JSON_KEY')
        self.assert_rejected(lambda:a.parse_auth('',CLOCK))
    def test_schedule_only_first_attempt_and_correct_repo(self):
        for k,v in [('GITHUB_ACTIONS','false'),('GITHUB_REPOSITORY','fork/vaybometer-bot'),('GITHUB_REF','refs/heads/other'),('GITHUB_EVENT_NAME','workflow_dispatch'),('GITHUB_RUN_ATTEMPT','2'),('R85_EVENT_SCHEDULE','0 0 * * *'),('RUNNER_ENVIRONMENT','self-hosted'),('RUNNER_OS','Windows'),('GITHUB_RUN_ID','0'),('GITHUB_WORKFLOW_REF','bad'),('GITHUB_SHA','x')]:
            with self.subTest(k=k):self.assert_rejected(lambda:a.context(env(**{k:v}),self.config,DAY,CLOCK))
        self.assert_rejected(lambda:a.context(env(),self.config,DAY,a.at(DAY,16,55)))
    def test_wait_early_and_hard_cutoff(self):
        clock=[a.at(DAY,14,17)]; waits=[]
        def sleep(s):waits.append(s);clock[0]+=timedelta(seconds=s)
        self.assertEqual(a.wait_preflight(DAY,clock=lambda:clock[0],sleep=sleep),a.at(DAY,16,50))
        self.assertTrue(waits and all(0<s<=15 for s in waits))
        for t in (a.at(DAY,16,54),a.at(DAY,17,0),a.at(DAY,14,17)+timedelta(days=1)):
            self.assert_rejected(lambda:a.wait_preflight(DAY,clock=lambda:t,sleep=lambda _:self.fail('late run must not wait')))
        self.assertLess((a.at(DAY,18,13)-a.at(DAY,16,50)).total_seconds()+d.LIMIT,d.SESSION_LIMIT)
        self.assertLess((a.at(DAY,18,13)-a.at(DAY,14,17)).total_seconds()+300,270*60)
    def test_exact_signed_main_and_historical_pr_merge_identities(self):
        api=FakeAPI(); r=self.run_guard(api)
        self.assertEqual((r['main'],r['tree'],r['checkout_tree']),(ANCHOR,ANCHOR_TREE,ANCHOR_TREE))
        self.assertEqual(r['collector_drift'],[]);self.assertEqual(r['merged_prs'][0]['merge'],a.PR145[1])
        self.assertEqual(api.posts,[])
        self.assertEqual({k:r[k] for k in a.SAFETY},a.SAFETY)
    def test_reject_repository_ci_pr_and_run_drift(self):
        cases=[('', 'private', True),('', 'visibility','private'),('', 'default_branch','other'),('/actions/runs/123','run_attempt',2),('/actions/runs/123','path','other'),('/actions/runs/9001','conclusion','failure'),('/actions/runs/'+str(a.PR145[2]),'head_sha',HEAD),('/pulls/145','merge_commit_sha',ANCHOR),('/pulls/999','merged',False)]
        for endpoint,key,val in cases:
            with self.subTest(endpoint=endpoint,key=key):
                api=FakeAPI();api.data[endpoint][key]=val;self.assert_rejected(lambda:self.run_guard(api));self.assertFalse(api.posts)
        for changes in ('signature','pr_status','pr_head','unknown_pr','anchor_tree','checkout'):
            with self.subTest(changes=changes):
                api=FakeAPI();cfg=copy.deepcopy(self.config);ctx=self.ctx.copy()
                if changes=='signature':api.data['/branches/main']['commit']['commit']['verification']['verified']=False
                if changes=='pr_status':api.data['/pulls?state=open&per_page=100'][0]['draft']=False
                if changes=='pr_head':api.data['/pulls?state=open&per_page=100'][0]['head']['sha']='1'*40
                if changes=='unknown_pr':api.data['/pulls?state=open&per_page=100'].append({'number':149,'head':{'sha':'1'*40},'draft':True,'state':'open'})
                if changes=='anchor_tree':cfg['anchor_tree']='1'*40
                if changes=='checkout':ctx['checkout_sha']='1'*40;api.data['/actions/runs/123']['head_sha']='1'*40
                self.assert_rejected(lambda:a.guard(api,cfg,DAY,ctx,CHECKED));self.assertFalse(api.posts)
    def test_qualified_signed_collector_delta(self):
        api=FakeAPI(drift=True);r=self.run_guard(api)
        self.assertEqual((r['main'],r['tree'],r['checkout_tree']),(NEW,NEW_TREE,ANCHOR_TREE))
        self.assertEqual(r['collector_drift'][0]['sha'],NEW);self.assertEqual(r['collector_drift'][0]['run_id'],567);self.assertEqual(api.logs,[789]);self.assertFalse(api.posts)
        # Checkout may itself be the qualified later collector commit.
        ctx=a.context(env(GITHUB_SHA=NEW),self.config,DAY,CLOCK);api.data['/actions/runs/123']['head_sha']=NEW
        self.assertEqual(a.guard(api,self.config,DAY,ctx,CHECKED)['checkout_tree'],NEW_TREE)
    def test_reject_unqualified_collector_delta(self):
        for change in ('scope','unsigned','author','merge','failed_run','run_attempt','run_time','log','truncated','job','mixed_paths','rename','chain'):
            with self.subTest(change=change):
                api=FakeAPI(drift=True);c=api.data['/commits/'+NEW];runs=api.data['/actions/runs?head_sha='+ANCHOR+'&per_page=100'];run=runs['workflow_runs'][0]
                if change=='scope':c['files'][0]['filename']='weather.py'
                if change=='unsigned':c['commit']['verification']['reason']='unsigned'
                if change=='author':c['author']['login']='other'
                if change=='merge':c['parents'].append({'sha':'1'*40})
                if change=='failed_run':run['conclusion']='failure'
                if change=='run_attempt':run['run_attempt']=2
                if change=='run_time':run['created_at']=a.at(DAY,12,1).isoformat()
                if change=='log':api.log=b'no exact commit marker'
                if change=='truncated':runs['total_count']=101
                if change=='job':api.data['/actions/runs/567/jobs?per_page=100']['jobs'][0]['steps'][0]['conclusion']='failure'
                if change=='mixed_paths':c['files'].append({'filename':'schumann_hourly.json','status':'modified'})
                if change=='rename':c['files'][0]['previous_filename']='old.json'
                if change=='chain':c['parents']=[{'sha':NEW}]
                self.assert_rejected(lambda:self.run_guard(api));self.assertFalse(api.posts)
    def test_mid_guard_drift(self):
        api=FakeAPI(); real=api.get
        def get(p):
            value=real(p)
            if p=='/branches/main' and api.gets.count(p)>1:value={'commit':commit(NEW,NEW_TREE)}
            return value
        api.get=get;self.assert_rejected(lambda:self.run_guard(api),'GUARD_DRIFT_DURING_CHECK');self.assertFalse(api.posts)
    def test_atomic_claim_and_replay_is_never_success(self):
        report,api=self.ready(); self.assertEqual(api.posts,[ANCHOR]);self.assertEqual(a.verify_claim(self.root,self.config,DAY,self.ctx,CLOCK),report)
        self.assert_rejected(lambda:a.acquire(api,self.root,report,self.config,DAY,clock=lambda:CLOCK))
        self.assertEqual(api.posts,[ANCHOR])
        other=self.root/'second';other.mkdir()
        self.assert_rejected(lambda:a.acquire(api,other,report,self.config,DAY,clock=lambda:CLOCK),'GITHUB_HTTP_REJECTED')
        self.assertEqual(api.posts,[ANCHOR,ANCHOR]);self.assertFalse((other/'claim_receipt.json').exists())
        self.assert_rejected(lambda:a.verify_claim(other,self.config,DAY,self.ctx,CLOCK))
    def test_ambiguous_claim_or_missing_post_claim_check(self):
        for mode in ('transport','bad_sha','no_ready'):
            with self.subTest(mode=mode):
                sub=self.root/mode;sub.mkdir();api=FakeAPI();r=self.run_guard(api)
                if mode=='transport':api.claim=Mock(side_effect=d.Stop('GITHUB_TRANSPORT_FAILURE'))
                if mode=='bad_sha':api.claim=Mock(return_value={'ref':a.CLAIM,'object':{'type':'commit','sha':NEW}})
                if mode=='no_ready':a.acquire(api,sub,r,self.config,DAY,clock=lambda:CLOCK)
                else:
                    self.assert_rejected(lambda:a.acquire(api,sub,r,self.config,DAY,clock=lambda:CLOCK));self.assertEqual(api.claim.call_count,1)
                    self.assertFalse((sub/'claim_receipt.json').exists())
                self.assertTrue((sub/'claim_attempt.json').is_file());self.assert_rejected(lambda:a.verify_claim(sub,self.config,DAY,self.ctx,CLOCK))
    def test_claim_receipt_context_and_staleness(self):
        r,_=self.ready()
        for config,ctx,clock in ((auth(budget_eur=1),self.ctx,CLOCK),(self.config,self.ctx|{'run_id':124},CLOCK),(self.config,self.ctx,a.at(DAY,16,55))):
            self.assert_rejected(lambda:a.verify_claim(self.root,config,DAY,ctx,clock))
        p=self.root/'guard.json';modified=r|{'main':NEW};p.write_text(json.dumps(modified));self.assert_rejected(lambda:a.verify_claim(self.root,self.config,DAY,self.ctx,CLOCK))
    def test_guard_fresh_requires_beginning_of_checks(self):
        r=self.run_guard();a.guard_fresh(r,CLOCK,DAY)
        for t in (a.at(DAY,16,49),CLOCK+timedelta(seconds=1),a.at(DAY,16,55)):
            self.assert_rejected(lambda:a.guard_fresh(r|{'checked_at_utc':t.isoformat()},CLOCK,DAY))
        api=FakeAPI(); self.assert_rejected(lambda:a.acquire(api,self.root,r,self.config,DAY,clock=lambda:a.at(DAY,16,54)),'CLAIM_WINDOW_CLOSED');self.assertFalse(api.posts)
    def test_no_token_forwarded_on_log_redirect(self):
        api=a.GitHub('fixture-token',a.at(DAY,16,54),clock=lambda:CLOCK)
        api._request=Mock(side_effect=[(302,b'', 'https://x.blob.core.windows.net/signed?fixture=1'),(200,b'log',None)])
        self.assertEqual(api.job_log(789),b'log');self.assertEqual(api._request.call_count,2);self.assertIs(api._request.call_args.kwargs['token'],False)
        for target in ('http://x.blob.core.windows.net/x','https://evil.example/x','https://name:password@x.blob.core.windows.net/x','https://x.blob.core.windows.net:444/x','https://x.blob.core.windows.net.evil.example/x'):
            with self.subTest(target=target):
                api._request=Mock(return_value=(302,b'',target));self.assert_rejected(lambda:api.job_log(789),'LOG_REDIRECT_INVALID');self.assertEqual(api._request.call_count,1)
    def test_claim_transport_is_one_post_only(self):
        api=a.GitHub('fixture-token',a.at(DAY,16,54),clock=lambda:CLOCK)
        api._request=Mock(return_value=(201,json.dumps({'ref':a.CLAIM,'object':{'type':'commit','sha':ANCHOR}}).encode(),None))
        api.claim(ANCHOR);self.assertEqual(api._request.call_count,1)
        self.assertEqual(api._request.call_args.kwargs,{'method':'POST','body':{'ref':a.CLAIM,'sha':ANCHOR},'statuses':(201,)})
        api._request=Mock(side_effect=d.Stop('GITHUB_HTTP_REJECTED'));self.assert_rejected(lambda:api.claim(ANCHOR));self.assertEqual(api._request.call_count,1)
    def test_capture_requires_native_isolated_runtime_and_claim(self):
        e=env(R85_AUTHORIZATION=json.dumps(self.config),GH_TOKEN='forbidden')
        with patch.object(a.sys,'version_info',(3,11,18)),patch.object(a.sys,'flags',Mock(isolated=1,dont_write_bytecode=True)),patch.object(a,'now',return_value=CLOCK),patch.object(d,'run_live') as run:
            self.assert_rejected(lambda:a.capture(ROOT,self.root,e),'CAPTURE_CREDENTIALS_PRESENT');run.assert_not_called()
            self.assert_rejected(lambda:a.capture(ROOT,self.root,env(R85_AUTHORIZATION=json.dumps(self.config))));run.assert_not_called()
    def test_prepare_post_claim_drift_never_ready(self):
        api=FakeAPI(); report=self.run_guard(api);e=env(R85_AUTHORIZATION=json.dumps(self.config),GH_TOKEN='fixture')
        with patch.object(a,'now',return_value=CLOCK),patch.object(a,'wait_preflight',return_value=CHECKED),patch.object(a,'GitHub',return_value=api),patch.object(a,'guard',return_value=report),patch.object(a,'local_guard'),patch.object(a,'current_prs',return_value=self.config['open_prs']),patch.object(a,'current_main',side_effect=[(ANCHOR,ANCHOR_TREE),(NEW,NEW_TREE)]):
            self.assert_rejected(lambda:a.prepare(ROOT,self.root,e),'POST_CLAIM_DRIFT')
        self.assertTrue((self.root/'claim_receipt.json').is_file());self.assertFalse((self.root/'ready.json').exists());self.assertEqual(api.posts,[ANCHOR])
    def test_capture_uses_same_authorization_and_exclusive_start_marker(self):
        r,_=self.ready();e=env(R85_AUTHORIZATION=json.dumps(self.config))
        with patch.object(a.sys,'version_info',(3,11,18)),patch.object(a.sys,'flags',Mock(isolated=1,dont_write_bytecode=True)),patch.object(a,'now',return_value=CLOCK),patch.object(a,'local_guard'),patch.object(d,'configure') as cfg,patch.object(d,'run_live',return_value={'status':'STOP','reason':'FIXTURE_STOP'}) as run:
            self.assertEqual(a.capture(ROOT,self.root,e),2);cfg.assert_called_once_with(r);run.assert_called_once()
            self.assert_rejected(lambda:a.capture(ROOT,self.root,e));self.assertEqual(run.call_count,1)
        self.assertTrue((self.root/'capture_started.json').exists())
    def test_preflight_stop_archive_and_ambiguous_claim(self):
        a.write(self.root/'prepare_stop.json',{'reason':'GITHUB_HTTP_REJECTED'});a.write(self.root/'claim_attempt.json',{'ref':a.CLAIM})
        dest=self.root.parent/(self.root.name+'-stop.zip');self.addCleanup(dest.unlink,missing_ok=True);self.addCleanup(dest.with_suffix('.zip.sha256').unlink,missing_ok=True)
        m=a.finalize(self.root,dest);self.assertEqual((m['status'],m['reason'],m['claim_state'],m['get_invocations_upper_bound']),('STOP','GITHUB_HTTP_REJECTED','ATTEMPTED_UNCONFIRMED',0));self.assertTrue(m['actual_counts_exact']);self.assertEqual({k:m[k] for k in a.SAFETY},a.SAFETY)
        with zipfile.ZipFile(dest) as z:self.assertIsNone(z.testzip());self.assertEqual(z.read('claim_attempt.json'),(self.root/'claim_attempt.json').read_bytes())
    def test_killed_capture_archive_never_claims_zero_exact(self):
        a.write(self.root/'capture_started.json',{'run_id':123});session=self.root/'pilot/session';session.mkdir(parents=True);(session/'raw.partial').write_bytes(b'exact partial fixture')
        dest=self.root.parent/(self.root.name+'-partial.zip');self.addCleanup(dest.unlink,missing_ok=True);self.addCleanup(dest.with_suffix('.zip.sha256').unlink,missing_ok=True)
        m=a.finalize(self.root,dest);self.assertEqual((m['status'],m['confirmed_get_invocations'],m['get_invocations_upper_bound']),('STOP',0,3));self.assertFalse(m['actual_counts_exact'])
        with zipfile.ZipFile(dest) as z:self.assertEqual(z.read('pilot/session/raw.partial'),b'exact partial fixture')
    def test_real_dynamic_driver_with_fake_transport(self):
        # New date, real parent/child watchdog, original exact capture modules.
        report=self.run_guard();root=self.root/'pilot';root.mkdir()
        with patch.multiple(d,REPORT=None,DAY=None,MAIN=None,TREE=None,TARGETS=()):
            d.configure(report)
            self.assertEqual([x[0].isoformat() for x in d.TARGETS],['2026-12-12T14:55:00+00:00','2026-12-12T16:03:00+00:00','2026-12-12T16:13:00+00:00'])
            self.assertEqual([x[2].isoformat() for x in d.TARGETS[1:]],['2026-12-12T16:00:00+00:00','2026-12-12T16:10:00+00:00'])
            d.validate_report(report,CLOCK);d.validate_report(report,a.at(DAY,16,55))
            self.assert_rejected(lambda:d.configure(report),'DRIVER_ALREADY_CONFIGURED')
            self.assert_rejected(lambda:d.validate_report(report|{'main':NEW},CLOCK),'LIVE_GUARD_REPORT_MISMATCH')
            d.local_files(ROOT)
            watchdog=d.Watchdog(ROOT,root/'session',mock=True)
            try:
                self.assertEqual(watchdog.receive(time.monotonic()+5),'READY')
                completed=[watchdog.call((cmd,slot),time.monotonic()+5) for _,cmd,slot in d.TARGETS]
                self.assertEqual(watchdog.receive(time.monotonic()+5),'DONE')
            finally:watchdog.close()
            m=d.archive(root,'SHADOW_PILOT_COMPLETE',None,completed,ROOT,synthetic=True)
            self.assertEqual((m['status'],len(m['records']),m['synthetic_recorded_gets'],m['confirmed_get_invocations']),('SYNTHETIC_TEST_COMPLETE',3,3,0))
            self.assertTrue(all(x['publication_eligible'] is False for x in m['results']))
        a.write(self.root/'capture_started.json',{'run_id':123});a.write(self.root/'ready.json',{});a.write(self.root/'capture_terminal.json',{'status':m['status'],'reason':m['reason']})
        dest=self.root.parent/(self.root.name+'-synthetic.zip');self.addCleanup(dest.unlink,missing_ok=True);self.addCleanup(dest.with_suffix('.zip.sha256').unlink,missing_ok=True)
        wrapped=a.finalize(self.root,dest);self.assertEqual((wrapped['status'],wrapped['reason']),('STOP','DRIVER_EVIDENCE_INVALID'));self.assertFalse(wrapped['actual_counts_exact'])
    def test_dynamic_summer_date_preserves_civil_targets(self):
        day=date(2027,6,20)
        r=self.run_guard()|{'date':day.isoformat()}
        with patch.multiple(d,REPORT=None,DAY=None,MAIN=None,TREE=None,TARGETS=()):
            d.configure(r)
            self.assertEqual([x[0].isoformat() for x in d.TARGETS],['2027-06-20T13:55:00+00:00','2027-06-20T15:03:00+00:00','2027-06-20T15:13:00+00:00'])
    def test_local_checkout_and_module_guards(self):
        report=self.run_guard()
        def git(repo,*args):
            if args==('rev-parse','--show-toplevel'):return str(ROOT)
            if args==('rev-parse','HEAD'):return ANCHOR
            if args==('rev-parse','HEAD^{tree}'):return ANCHOR_TREE
            if args==('status','--porcelain','--untracked-files=all'):return ''
            if args[0]=='rev-parse' and args[1].startswith('HEAD:'):return d.blob((ROOT/args[1][5:]).read_bytes())
            raise AssertionError(args)
        with patch.object(d,'git_read',side_effect=git): a.local_guard(ROOT,report)
        for mode in ('dirty','tree','blob'):
            def wrong(repo,*args):
                result=git(repo,*args)
                if mode=='dirty' and args[0]=='status':return ' M weather.py'
                if mode=='tree' and args==('rev-parse','HEAD^{tree}'):return NEW_TREE
                if mode=='blob' and args[0]=='rev-parse' and args[1].startswith('HEAD:'):return NEW
                return result
            with self.subTest(mode=mode),patch.object(d,'git_read',side_effect=wrong):self.assert_rejected(lambda:a.local_guard(ROOT,report))
    def test_driver_archive_wrapper_positive_and_corrupted_fixture(self):
        # Synthetic metadata for the wrapper protocol ONLY; not weather evidence.
        for bad in (False,True):
            with self.subTest(bad=bad):
                root=self.root/str(bad);root.mkdir();pilot=root/'pilot';pilot.mkdir()
                for name in ('capture_started.json','ready.json','claim_receipt.json'):a.write(root/name,{})
                records=[{'evidence_class':'SHADOW_CAPTURE'} for _ in range(3)]
                raw=b'synthetic wrapper protocol fixture, not provider data'
                counts=dict(confirmed_get_invocations=3,confirmed_connection_attempts=3,get_invocations_upper_bound=3,connection_attempts_upper_bound=3,actual_counts_exact=True)
                manifest=dict(status='SHADOW_PILOT_COMPLETE',reason=None,evidence_mode='SHADOW_CAPTURE',records=records,completed=['a','b','c'],results=[{}, {}, {}],files={'raw/test.bin':{'bytes':len(raw),'sha256':d.sha(raw)}},**counts,**a.SAFETY)
                a.write(pilot/'manifest.json',manifest)
                a.write(root/'capture_terminal.json',{'status':'SHADOW_PILOT_COMPLETE','reason':None})
                zpath=pilot/'R84_Evidence.zip'
                with zipfile.ZipFile(zpath,'w') as z:
                    z.write(pilot/'manifest.json','manifest.json');z.writestr('raw/test.bin',raw if not bad else b'corrupted')
                (pilot/'R84_Evidence.zip.sha256').write_text(d.sha(zpath.read_bytes())+'  R84_Evidence.zip\n')
                dest=self.root/(str(bad)+'.zip')
                with contextlib.redirect_stdout(io.StringIO()):
                    result=a.finalize(root,dest)
                self.assertEqual(result['status'],'STOP' if bad else 'SHADOW_PILOT_COMPLETE')
                self.assertEqual(result['confirmed_get_invocations'],0 if bad else 3)
                self.assertEqual(result['actual_counts_exact'],not bad)
    def test_workflow_static_nonactivation_and_credential_contract(self):
        text=(ROOT/a.WORKFLOW).read_text()
        self.assertIn("vars.CY_NIGHT_R85_AUTHORIZATION != ''",text);self.assertIn("github.event.repository.visibility == 'public'",text)
        self.assertIn("github.run_attempt == '1'",text);self.assertIn("cron: '17 12 * * *'",text)
        self.assertNotIn('workflow_dispatch:',text);self.assertNotIn('push:',text);self.assertNotIn('pull_request:',text)
        self.assertIn('persist-credentials: false',text);self.assertIn('cancel-in-progress: false',text)
        capture=text.split('name: ONE foreground capture')[1].split('name: Package terminal')[0]
        self.assertIn('env -i ',capture);self.assertNotIn('GH_TOKEN',capture);self.assertNotIn('github.token',capture)
        self.assertIn('timeout --signal=KILL 5400s',capture);self.assertIn('retention-days: 30',text)
        self.assertIn('overwrite: false',text)


if __name__ == '__main__':
    # Audit actual calls, not mocked API objects. Fork/IPC for the accepted
    # worker test are intentional; no network or external subprocess allowed.
    print('R8.5 OFFLINE: all GitHub API responses, claim operations and weather transports are fixtures.', flush=True)
    attempts=[]
    def deny(event,args):
        if event in ('socket.connect','socket.getaddrinfo','socket.gethostbyname','socket.gethostbyaddr','socket.getnameinfo','socket.sendto','socket.sendmsg','socket.bind','socket.listen','urllib.Request','os.system','os.exec','os.posix_spawn') or event.startswith('subprocess.'):
            attempts.append(event); raise AssertionError('R85_OFFLINE_FORBIDDEN:'+event)
    sys.addaudithook(deny)
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(R85Tests))
    print('R85 parent network/subprocess audit attempts:',len(attempts))
    raise SystemExit(0 if result.wasSuccessful() and not attempts else 1)
