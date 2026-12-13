"""R8.4 capture driver adapted only for R8.5 verified runner context.
No standalone live CLI. Use the gated scheduled adapter.
"""
from __future__ import annotations
import argparse, hashlib, json, multiprocessing as mp, os, re, signal, subprocess, sys, time, zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
CY = ZoneInfo('Asia/Nicosia')
DAY = MAIN = TREE = None
REPORT = None
BLOBS = {
    'tools/night_minimum_probe/shadow_capture.py': 'b48d25e2e44eda11f06d6091be1c20ecf59f7c6b',
    'tools/night_minimum_probe/shadow_evidence.py': '3762b59b0eaf32c90bbb4f0ce476b4ae82d183b4',
    'tools/night_minimum_probe/single_run.py': '3d55181c35bdd45293054dcaddac99e5d41bfd9b',
    'tools/night_minimum_probe/forecast_window.py': '0e1acefdc314afcc7c4449bd34463cfbe469764f',
    'tools/night_minimum_probe/probe.py': 'd33d5890dce88d9c56c9488211a57a51bd722a0e',
}
LIMIT = 30
SESSION_LIMIT = 5400
ACK = 'SEPARATELY_AUTHORIZED_NONCOMMERCIAL_SHADOW_PILOT'
SAFETY = dict(publication_eligible=False, source_approval='MISSING', night_minimum_c=None, frost_status='UNKNOWN', road_ice_status='UNKNOWN')
class Stop(RuntimeError): pass

def need(ok, reason):
    if not ok: raise Stop(reason)

def now(): return datetime.now(UTC)
def at(h, m): return datetime(DAY.year, DAY.month, DAY.day, h, m, tzinfo=CY).astimezone(UTC)
TARGETS = ()

def configure(report):
    # The adapter verifies the repository, exact authorization, live guards and
    # durable claim before calling this one-shot, process-local binding.
    global DAY, MAIN, TREE, REPORT, TARGETS
    need(REPORT is None, 'DRIVER_ALREADY_CONFIGURED')
    DAY = date.fromisoformat(report['date'])
    MAIN, TREE = report['checkout_sha'], report['checkout_tree']
    REPORT = json.loads(json.dumps(report, sort_keys=True))
    TARGETS = ((at(16,55), 'forecast', None), (at(18,3), 'observe', at(18,0)), (at(18,13), 'observe', at(18,10)))

def sha(raw): return hashlib.sha256(raw).hexdigest()
def blob(raw): return hashlib.sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()
def write(path, obj):
    with path.open('x', encoding='utf-8') as f:
        json.dump(obj, f, sort_keys=True, indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())

def local_files(repo):
    for path, digest in BLOBS.items():
        p = repo/path
        need(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(repo) and blob(p.read_bytes())==digest, 'MODULE_BLOB_MISMATCH')

def git_read(repo, *args):
    return subprocess.check_output(['git','-C',str(repo),*args], text=True, timeout=10).strip()

def local_guard(repo):
    need(git_read(repo,'rev-parse','--show-toplevel')==str(repo), 'NOT_REPO_ROOT')
    need(git_read(repo,'rev-parse','HEAD')==MAIN and git_read(repo,'rev-parse','HEAD^{tree}')==TREE, 'LOCAL_BASELINE_MISMATCH')
    need(not git_read(repo,'status','--porcelain','--untracked-files=all'), 'LOCAL_DIRTY')
    local_files(repo)

def validate_report(report, clock):
    need(REPORT is not None and report == REPORT, 'LIVE_GUARD_REPORT_MISMATCH')
    checked = datetime.fromisoformat(report['checked_at_utc'])
    need(checked.tzinfo is not None and timedelta(0)<=clock-checked<=timedelta(minutes=5), 'GUARD_REPORT_STALE')

def launch_window(clock):
    # Stricter than the harness forecast window. Never catch up a missed pilot.
    need(at(16,50)<=clock<at(16,55), 'LAUNCH_WINDOW_CLOSED')

def load_modules(repo):
    local_files(repo); sys.path.insert(0,str(repo))
    from tools.night_minimum_probe import shadow_capture as c, shadow_evidence as e, single_run, probe, forecast_window
    for mod in (c,e,single_run,probe,forecast_window):
        p=Path(mod.__file__).resolve(); need(p.is_relative_to(repo) and str(p.relative_to(repo)) in BLOBS, 'MODULE_ORIGIN_MISMATCH')
    return c,e

def verify_result(e, result):
    need(result.get('status')=='SHADOW_STRUCTURE_ONLY' and all(k in result and result[k]==v for k,v in SAFETY.items()), 'SAFETY_INVARIANT')
    if result['kind']=='DOM_OBSERVATION':
        for station in sorted(e.STATIONS):
            v=result['stations'].get(station)
            # Missing station is a smoke-pilot STOP. Unverified basis remains
            # unverified: the conversion below ONLY checks DST ambiguity.
            need(v is not None and v.get('source_time_text') is not None and v.get('source_time_utc') is None, 'STATION_TIME_MISSING')
            e.resolve_local_label(v['source_time_text'])

def worker(pipe, repo, root, mock=False, hang=False, fail=False):
    # Child main thread executes the original Session implementation.
    try:
        c,e=load_modules(repo); plan=c.Plan(DAY,2,1)
        if mock:
            def deny(event,args):
                if event.startswith(('socket.','subprocess.','os.exec','os.posix_spawn')) or event in ('os.system','os.fork','os.forkpty','urllib.Request'):
                    raise AssertionError('MOCK_OFFLINE_FORBIDDEN:'+event)
            sys.addaudithook(deny)
            sys.path.insert(0,str(repo/'tests'))
            from test_cyprus_shadow_capture_r83 import Clock, FakeTransport
            clock=Clock(at(16,54)); transport=FakeTransport()
            if hang:
                def blocked(*_): time.sleep(120); raise AssertionError('WATCHDOG_NOT_ENFORCED')
                transport.capture=blocked
            elif fail:
                def reject(*_): raise c.CaptureError('MOCK_TRANSPORT_FAILURE')
                transport.capture=reject
            session=c.Session(root,plan,transport=transport,clock=clock)
        else:
            session=c.Session.live(root,plan,acknowledgement=ACK,noncommercial_research=True)
        pipe.send(('OK', 'READY'))
        for target, action, slot in TARGETS:
            msg=pipe.recv()
            need(msg==(action,slot), 'COMMAND_SEQUENCE_MISMATCH')
            if mock: clock.value=target
            else: need(target<=now()<target+timedelta(seconds=5), 'TARGET_MISSED')
            result=session.forecast() if action=='forecast' else session.observe(slot)
            need(result.get('evidence_class')==('SYNTHETIC' if mock else 'SHADOW_CAPTURE'), 'EVIDENCE_CLASS_MISMATCH')
            verify_result(e,result)
            pipe.send(('OK',result['record_sha256']))
        pipe.send(('OK','DONE'))
    except BaseException as exc:
        reason=str(exc)
        if not re.fullmatch(r'[A-Z0-9_]{1,100}',reason): reason='WORKER_REJECTED'
        try: pipe.send(('STOP',reason))
        except Exception: pass
    finally: pipe.close()

class Watchdog:
    def __init__(self, repo, root, *, mock=False, hang=False, fail=False):
        ctx=mp.get_context('fork'); self.pipe, child=ctx.Pipe(); self.proc=ctx.Process(target=worker,args=(child,repo,root,mock,hang,fail),daemon=True)
        self.proc.start(); child.close()
    def receive(self, deadline):
        if not self.pipe.poll(max(0,deadline-time.monotonic())): self.kill(); raise Stop('WATCHDOG_TIMEOUT')
        try: status,payload=self.pipe.recv()
        except EOFError: raise Stop('WORKER_EXITED') from None
        if status!='OK': raise Stop(payload)
        need(time.monotonic()<=deadline,'WATCHDOG_TIMEOUT')
        return payload
    def call(self, cmd, deadline):
        self.pipe.send(cmd); return self.receive(deadline)
    def kill(self):
        if self.proc.is_alive(): self.proc.kill()
        self.proc.join(2)
        need(not self.proc.is_alive(),'WORKER_KILL_UNCONFIRMED')
    def close(self):
        self.kill(); self.pipe.close()

def wait_target(target, end):
    while True:
        need(time.monotonic()<end,'SESSION_DEADLINE')
        delta=(target-now()).total_seconds()
        if delta<=0:
            need(delta>-5,'TARGET_MISSED'); return
        time.sleep(min(delta,1,max(0,end-time.monotonic())))

def archive(outer, status, reason, completed, repo, *, synthetic=False):
    # Capture original envelopes as-is; raw bodies are inside lossless base64.
    # Never label a failed attempt as a successful GET.
    _,e=load_modules(repo)
    session=outer/'session'; entries={}; records=[]; attempts=[]; results=[]; integrity_errors=[]
    if session.exists():
        for p in sorted(session.iterdir()):
            if p.is_symlink() or not p.is_file(): integrity_errors.append('UNEXPECTED_ENTRY'); continue
            raw=p.read_bytes(); entries['session/'+p.name]=raw
            if p.name.endswith('.attempt.json'): attempts.append(p.name)
            if p.name.endswith('.result.json'):
                try: results.append(json.loads(raw))
                except ValueError: integrity_errors.append('RESULT_JSON_INVALID')
            if re.fullmatch('[0-9a-f]{64}\\.json',p.name):
                try:
                    value,body=e.checked_record(e.Record(p.stem,raw))
                    entries['raw/'+p.stem+'.bin']=body
                    records.append(dict(record_sha256=p.stem,body_sha256=sha(body),capture=value['capture'],evidence_class=value['evidence_class']))
                except Exception: integrity_errors.append('ENVELOPE_INVALID')
    if integrity_errors: status,reason='STOP','EVIDENCE_INTEGRITY_FAILURE'
    if status=='SHADOW_PILOT_COMPLETE':
        if len(completed)!=3 or len(records)!=3 or len(attempts)!=3 or len(results)!=3 or set(completed)!={r['record_sha256'] for r in records} or set(completed)!={r.get('record_sha256') for r in results}:
            status,reason='STOP','EVIDENCE_COUNT_MISMATCH'
        elif any(r['evidence_class']!=('SYNTHETIC' if synthetic else 'SHADOW_CAPTURE') for r in records):
            status,reason='STOP','EVIDENCE_CLASS_MISMATCH'
        elif synthetic: status='SYNTHETIC_TEST_COMPLETE'
    if (outer/'guard.json').exists(): entries['guard.json']=(outer/'guard.json').read_bytes()
    # Counts in retained complete transport records are lower bounds if a
    # failed/terminated operation lacks a record. No blind inference from markers.
    nconn=sum(x['capture'].get('connection_attempts',0) for x in records)
    nget=sum(x['capture'].get('get_invocations',0) for x in records)
    manifest=dict(status=status,reason=reason,completed=completed,attempt_markers=attempts,records=records,results=results,
        evidence_mode='SYNTHETIC_OFFLINE_TEST' if synthetic else 'SHADOW_CAPTURE',
        synthetic_recorded_connections=nconn if synthetic else None,synthetic_recorded_gets=nget if synthetic else None,
        confirmed_connection_attempts=0 if synthetic else nconn,confirmed_get_invocations=0 if synthetic else nget,unrecorded_attempts=max(0,len(attempts)-len(records)),
        actual_counts_exact=(synthetic or (len(attempts)==len(records) and not integrity_errors)),
        connection_attempts_upper_bound=0 if synthetic else (3 if integrity_errors else min(3,nconn+max(0,len(attempts)-len(records)))),
        get_invocations_upper_bound=0 if synthetic else (3 if integrity_errors else min(3,nget+max(0,len(attempts)-len(records)))),
        driver_sha256=sha(Path(__file__).read_bytes()),budget=3,ended_at_utc=now().isoformat(),
        integrity_errors=integrity_errors,attribution=['Cyprus Department of Meteorology — National Open Data Portal dataset 405 (CC BY 4.0)','Open-Meteo / ECMWF IFS — noncommercial diagnostic research only'],**SAFETY,
        files={k:dict(bytes=len(v),sha256=sha(v)) for k,v in entries.items()})
    write(outer/'manifest.json',manifest); entries['manifest.json']=(outer/'manifest.json').read_bytes()
    out=outer/'R84_Evidence.zip'
    with zipfile.ZipFile(out,'x',zipfile.ZIP_DEFLATED) as z:
        for k,v in entries.items(): z.writestr(k,v)
    (outer/'R84_Evidence.zip.sha256').write_text(sha(out.read_bytes())+'  R84_Evidence.zip\n')
    print(json.dumps({k:manifest[k] for k in ('status','reason','confirmed_connection_attempts','confirmed_get_invocations','actual_counts_exact','unrecorded_attempts')},sort_keys=True)); return manifest

def run_live(repo, outer, report_path):
    launch_window(now()); local_guard(repo); report=json.loads(report_path.read_bytes()); validate_report(report,now()); validate_report(report,TARGETS[0][0])
    need(not outer.is_relative_to(repo) and not repo.is_relative_to(outer),'OUTPUT_MUST_BE_OUTSIDE_REPO')
    # Require unique outer directory as well as unique session; never resume.
    launch_window(now()); outer.mkdir(mode=0o700,exist_ok=False); write(outer/'guard.json',report)
    end=time.monotonic()+SESSION_LIMIT; wd=None; completed=[]; status='STOP'; reason='NOT_STARTED'
    try:
        wd=Watchdog(repo,outer/'session'); need(wd.receive(min(end,time.monotonic()+LIMIT))=='READY','WORKER_INIT_FAILED')
        for target,action,slot in TARGETS:
            wait_target(target,end); need(time.monotonic()+LIMIT<=end,'SESSION_DEADLINE'); completed.append(wd.call((action,slot),min(end,time.monotonic()+LIMIT)))
        need(wd.receive(min(end,time.monotonic()+LIMIT))=='DONE','WORKER_INCOMPLETE'); status,reason='SHADOW_PILOT_COMPLETE',None
    except (Stop, KeyboardInterrupt) as exc: reason=str(exc) or 'INTERRUPTED'
    except Exception: reason='DRIVER_FAILURE'
    finally:
        if wd is not None: wd.close()
    return archive(outer,status,reason,completed,repo)
