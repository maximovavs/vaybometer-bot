import datetime as dt
import hashlib
import tempfile
import importlib.util
import io
import json
import pathlib
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch, MagicMock

path=pathlib.Path(__file__).resolve().parents[1]/'tools/night_minimum_probe/probe.py'
spec=importlib.util.spec_from_file_location('night_probe',path)
p=importlib.util.module_from_spec(spec);sys.modules[spec.name]=p;spec.loader.exec_module(p)

def j(v):return json.dumps(v).encode()
START='2026-12-06T16:00:00Z'; END='2026-12-07T04:00:00Z'
W=p.Window(p.timestamp(START),p.timestamp(END),p.timestamp('2026-12-07T06:00:00Z'))
TIMES=[p.iso(W.start+dt.timedelta(hours=i)) for i in range(13)]
class Fake:
    def __init__(self, replies): self.replies=iter(replies);self.calls=0;self.targets=[]
    def get(self,host,path,*,key=None):
        self.calls+=1;self.targets.append((host,path,key)); x=next(self.replies)
        if isinstance(x,Exception):raise x
        return x

def summarize(rows,w=W,unit='C'):
    return p.summarize(rows,w,3600,source='mock',station='fixture',height_m=None,parameter='air_temperature',unit=unit)

def fixture_coverage(vals=None):
    k='air_temperature:fixture'; return {'type':'Coverage','domain':{'axes':{'t':{'values':TIMES},'z':{'values':[2]}}},'parameters':{k:{'unit':{'symbol':{'value':'K'}}}},'ranges':{k:{'axisNames':['t'],'shape':[13],'values':vals if vals is not None else [273.15]*13}}}

def fixture_locations():
    return {'type':'FeatureCollection','features':[{'id':'0-20000-0-00001','geometry':{'type':'Point','coordinates':[32.9,34.9,1700]},'properties':{'name':'TROODOS mock'}},{'id':'0-20000-0-00002','geometry':{'type':'Point','coordinates':[33.1,34.7]},'properties':{'name':'coastal mock'}},{'id':'outside','geometry':{'type':'Point','coordinates':[0,0]},'properties':{}},{'id':'../evil','geometry':{'type':'Point','coordinates':[33,35]},'properties':{}}], 'links':[{'rel':'next','href':'https://evil.invalid'}]}

class Tests(unittest.TestCase):
    def test_default_no_network(self):
        with patch.object(p,'Transport',side_effect=AssertionError),redirect_stdout(io.StringIO()) as f:
            self.assertEqual(p.main([]),0); self.assertIn('OFFLINE_NO_NETWORK',f.getvalue())
    def test_ack_required(self):
        with patch.object(p,'Transport',side_effect=AssertionError),redirect_stdout(io.StringIO()): self.assertEqual(p.main(['--mode','public']),2)
    def test_timestamp_naive(self):
        with self.assertRaises(ValueError):p.timestamp('2026-12-07T04:00:00')
    def test_offset(self): self.assertEqual(p.timestamp('2026-12-06T18:00:00+02:00'),W.start)
    def test_invalid_window(self):
        with self.assertRaises(ValueError):p.Window(W.start,W.start,W.as_of)
    def test_retention(self):
        with self.assertRaises(ValueError):p.Window(W.start,W.end,W.as_of+dt.timedelta(days=1))
    def test_sample_min_not_night_min(self):
        r=summarize(zip(TIMES,[1]*6+[-2]+[3]*6));self.assertEqual(r['sample_min_c'],-2);self.assertIsNone(r['night_minimum_c']);self.assertEqual(r['quality_status'],'COVERAGE_CANDIDATE');self.assertEqual(r['road_ice_status'],'UNKNOWN')
    def test_partial(self):self.assertEqual(summarize([(TIMES[5],-4)])['quality_status'],'PARTIAL')
    def test_gap(self):self.assertEqual(summarize([(t,1) for i,t in enumerate(TIMES) if i!=6])['max_gap_seconds'],7200)
    def test_duplicate(self):self.assertEqual(summarize([(TIMES[0],1)]*10)['sample_count'],1)
    def test_conflict(self):
        r=summarize([(TIMES[0],1),(TIMES[0],-1)]);self.assertEqual(r['quality_status'],'CONFLICTING_SAMPLES');self.assertIsNone(r['sample_min_c'])
    def test_incomplete(self):
        w=p.Window(W.start,W.end,W.start+dt.timedelta(hours=6));r=summarize(zip(TIMES,[1]*13),w);self.assertFalse(r['window']['window_complete']);self.assertEqual(r['sample_count'],7);self.assertEqual(r['quality_status'],'PARTIAL')
    def test_future_and_outside(self):
        r=summarize([('2026-12-06T15:00:00Z',-99),('2026-12-07T05:00:00Z',-99)]);self.assertIsNone(r['sample_min_c'])
    def test_bad_values(self):
        for v in (None,True,float('nan'),float('inf'),'-2',9999):
            with self.subTest(v=v): self.assertEqual(summarize([(TIMES[0],v)])['invalid_samples'],1)
    def test_kelvin(self):self.assertEqual(summarize([(TIMES[0],273.15)],unit='K')['sample_min_c'],0)
    def test_unknown_unit(self):self.assertIsNone(summarize([(TIMES[0],32)],unit='F')['sample_min_c'])
    def test_classification(self):
        for status,expected in [(204,'EMPTY'),(401,'UNAUTHORIZED'),(403,'FORBIDDEN'),(429,'RATE_LIMITED'),(503,'UPSTREAM_ERROR'),(301,'REDIRECT_BLOCKED'),(404,'HTTP_ERROR')]:
            with self.subTest(status=status):self.assertEqual(p.classify(status,b'private'),expected)
        self.assertEqual(p.classify(200,b' '),'EMPTY')
    def test_no_retry_or_error_body(self):
        t=Fake([(429,b'SECRET')]);r=p.request(t,p.ESOH,p.BASE,p.metadata);self.assertEqual(t.calls,1);self.assertNotIn('SECRET',str(r))
    def test_untrusted_exception(self):
        t=Fake([p.ProbeError('SECRET')]);self.assertEqual(p.request(t,p.ESOH,p.BASE,p.metadata),{'transport_status':'PROBE_ERROR'})
    def test_metadata(self):
        r=p.metadata(j({'id':'observations','parameter_names':{'air_temperature:foo':{},'relative_humidity:foo':{},'SECRET':{}}}));self.assertEqual(r['relevant_parameter_prefixes'],['air_temperature','relative_humidity']);self.assertNotIn('SECRET',str(r))
    def test_wrong_schema(self):self.assertEqual(p.request(Fake([(200,b'{"error":"SECRET"}')]),p.ESOH,p.BASE,p.metadata)['transport_status'],'SCHEMA_UNRECOGNIZED')
    def test_locations(self):
        r=p.locations(j(fixture_locations()));self.assertEqual(r['candidate_count'],2);self.assertTrue(r['pagination_unresolved']);self.assertTrue(r['cyprus_bbox_candidates'][0]['name_matches_mountain'])
    def test_coverage(self):
        r=p.coverage(j(fixture_coverage()),'mock',W)['series'][0];self.assertEqual(r['sample_min_c'],0);self.assertIsNone(r['sensor_height_m']);self.assertEqual(r['reported_z'],2);self.assertIsNone(r['night_minimum_c'])
    def test_wrong_shape(self):
        r=p.coverage(j(fixture_coverage([1])),'mock',W);self.assertEqual(r['series'],[]);self.assertEqual(r['unsupported_series'],1)
    def test_dom_snapshot(self):
        r=p.dom_snapshot(b'<root><station station_code="TROODOS"><o observation_name="Extreme Day Min. Temp.">-5</o><o observation_name="Air Temperature (5cm)">-2</o></station></root>');self.assertEqual(r['stations_found'],['TROODOS']);self.assertIsNone(r['night_minimum_c']);self.assertEqual(r['daily_minimum_interval'],'UNVERIFIED')
    def test_dom_dtd(self):
        with self.assertRaises(ValueError):p.dom_snapshot(b'<!DOCTYPE x [<!ENTITY x "a">]><x>&x;</x>')
    def test_dom_unknown_schema(self):self.assertEqual(p.dom_snapshot(b'<root/>')['schema_status'],'SCHEMA_UNRECOGNIZED')
    def test_metar_station(self):
        rows=[{'icaoId':'UMKK','lat':54.9,'lon':20.5,'elev':13,'obsTime':p.timestamp(t).timestamp(),'temp':-1} for t in TIMES];rows.append({**rows[0],'icaoId':'XXXX','temp':-30});r=p.metar(j(rows),W);self.assertEqual(r['sample_min_c'],-1);self.assertEqual(r['unmatched_or_invalid_rows'],1);self.assertIsNone(r['night_minimum_c'])
    def test_metar_wrong_geo(self):self.assertIsNone(p.metar(j([{'icaoId':'UMKK','lat':0,'lon':0,'obsTime':W.start.timestamp(),'temp':-10}]),W)['sample_min_c'])
    def test_public_cyprus_budget(self):
        f=Fake([(200,j({'id':'observations'})),(200,j(fixture_locations())),(200,j(fixture_coverage())),(200,j(fixture_coverage())),(200,b'<root/>')]);r=p.public_probe('cyprus',W,f);self.assertEqual(f.calls,5);self.assertTrue(all(x[2] is None for x in f.targets));self.assertFalse(r['publication_eligible']);self.assertNotIn('evil.invalid',str(f.targets))
    def test_provider_rate_limit_stops_same_provider(self):
        f=Fake([(429,b'private'),(200,b'<root/>')]);r=p.public_probe('cyprus',W,f);self.assertEqual(f.calls,2);self.assertEqual(r['esoh_locations']['transport_status'],'SKIPPED_PROVIDER_BLOCKED');self.assertEqual(f.targets[1][0],p.DOM)
    def test_public_kld_budget(self):
        f=Fake([(204,b'')]);r=p.public_probe('kld',W,f);self.assertEqual(f.calls,1);self.assertIsNone(r['ghcnh']['ghcnh_id'])
    def test_ghcnh_local_explicit_mapping(self):
        m={'station_column':'id','time_column':'time','temperature_column':'temp','qc_column':'qc','station_id':'FIXTURE0001','temperature_unit':'C','accepted_qc':['OK'],'delimiter':'|'}
        b=('id|time|temp|qc\nFIXTURE0001|'+TIMES[0]+'|-3|OK\nFIXTURE0001|'+TIMES[1]+'|-99|BAD\nOTHER000001|'+TIMES[1]+'|-50|OK').encode()
        r=p.ghcnh_local(b,m,W);self.assertEqual(r['sample_min_c'],-3);self.assertEqual(r['rejected_qc_or_value_rows'],1);self.assertEqual(r['other_station_rows'],1);self.assertIsNone(r['night_minimum_c']);self.assertFalse(r['publication_eligible'])
    def test_ghcnh_no_mapping(self):
        with self.assertRaises(ValueError):p.ghcnh_local(b'',{},W)
    def test_key_preflight(self):
        with patch.object(p,'Transport',side_effect=AssertionError),redirect_stdout(io.StringIO()) as f:
            self.assertEqual(p.main(['--mode','key-preflight']),2);self.assertIn('GATEWAY_ROUTE_NOT_REVIEWED',f.getvalue())
    def test_key_route_block_before_secret(self):
        class NoRead(dict):
            def get(self,*a):raise AssertionError('secret read')
        r=p.key_probe(Fake([]),NoRead());self.assertEqual(r['requests_attempted'],0);self.assertEqual(r['reason'],'GATEWAY_ROUTE_NOT_REVIEWED')
    def test_key_200_unconfirmed(self):
        with patch.object(p,'REVIEWED_GATEWAY_PATH','/fixture'):
            f=Fake([(200,b'SECRET')]);r=p.key_probe(f,{'METEOGATE_API_KEY':'SECRET','GITHUB_ACTIONS':'true','GITHUB_REPOSITORY':'maximovavs/vaybometer-bot','GITHUB_EVENT_NAME':'workflow_dispatch'});self.assertEqual(r['key_status'],'KEY_VALIDITY_UNCONFIRMED');self.assertNotIn('SECRET',str(r))
    def test_key_no_local_context(self):
        with patch.object(p,'REVIEWED_GATEWAY_PATH','/fixture'):
            r=p.key_probe(Fake([]),{'METEOGATE_API_KEY':'dummy'});self.assertEqual(r['reason'],'RUNNER_CONTEXT_BLOCKED')
    def test_key_wrong_host(self):
        with patch.object(p.http.client,'HTTPSConnection',side_effect=AssertionError):
            with self.assertRaises(p.ProbeError):p.Transport().get(p.ESOH,p.BASE,key='fake')
    def test_transport_budget(self):
        t=p.Transport();t.calls=p.LIMIT
        with patch.object(p.http.client,'HTTPSConnection',side_effect=AssertionError):
            with self.assertRaises(p.ProbeError):t.get(p.ESOH,p.BASE)
    def test_transport_no_redirect(self):
        conn=MagicMock();res=conn.getresponse.return_value.__enter__.return_value;res.status=302
        with patch.object(p.http.client,'HTTPSConnection',return_value=conn) as ctor:
            self.assertEqual(p.Transport().get(p.ESOH,p.BASE),(302,b''));ctor.assert_called_once();conn.request.assert_called_once();res.read.assert_not_called()
    def test_transport_header_only(self):
        conn=MagicMock();res=conn.getresponse.return_value.__enter__.return_value;res.status=403
        with patch.object(p,'REVIEWED_GATEWAY_PATH','/fixture'),patch.object(p.http.client,'HTTPSConnection',return_value=conn):
            self.assertEqual(p.Transport().get(p.GATEWAY,'/fixture',key='dummy'),(403,b''));args,kw=conn.request.call_args;self.assertEqual(args,('GET','/fixture'));self.assertEqual(kw['headers']['apikey'],'dummy')
    def test_transport_size(self):
        conn=MagicMock();res=conn.getresponse.return_value.__enter__.return_value;res.status=200;res.getheader.return_value='identity';res.read.return_value=b'1234'
        with patch.object(p,'MAX_BODY',3),patch.object(p.http.client,'HTTPSConnection',return_value=conn):
            with self.assertRaises(p.ProbeError):p.Transport().get(p.ESOH,p.BASE)
    def test_transport_timeout(self):
        with patch.object(p.http.client,'HTTPSConnection',side_effect=TimeoutError('SECRET')):
            with self.assertRaisesRegex(p.ProbeError,'^TIMEOUT$'):p.Transport().get(p.ESOH,p.BASE)
    def test_transport_sanitizes_errors(self):
        with patch.object(p.http.client,'HTTPSConnection',side_effect=OSError('SECRET')):
            with self.assertRaisesRegex(p.ProbeError,'^TRANSPORT_ERROR$'):p.Transport().get(p.ESOH,p.BASE)

class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.evidence = p.EvidenceStore(self.root / 'capture', W)
        self.t = p.Transport(evidence=self.evidence)

    def reply(self, status, body=b'', headers=None):
        conn = MagicMock()
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = status
        response.read.return_value = body
        headers = headers or {}
        response.getheader.side_effect = lambda name, default=None: headers.get(name, default)
        return conn, response

    def record(self, number=1):
        return json.loads((self.evidence.directory / f'request-{number:02d}.json').read_text())

    def assert_no_bodies(self):
        self.assertEqual(list(self.evidence.directory.glob('*.body')), [])

    def test_exact_200_body_and_provenance(self):
        raw = b'{"id":"observations","note":"untrusted"}\n'
        c, r = self.reply(200, raw, {'Content-Type':'application/json; charset=utf-8', 'Set-Cookie':'DO_NOT_STORE'})
        with patch.object(p.http.client,'HTTPSConnection',return_value=c) as ctor:
            out = p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(out['http_status'],200)
        rec = self.record()
        self.assertEqual(rec['url'],'https://'+p.ESOH+p.BASE)
        self.assertEqual(rec['method'],'GET')
        self.assertEqual(rec['body_sha256'],hashlib.sha256(raw).hexdigest())
        self.assertEqual(rec['body_bytes'],len(raw))
        self.assertEqual((self.evidence.directory/rec['body_file']).read_bytes(),raw)
        self.assertEqual(rec['content_type'],'application/json')
        self.assertEqual(rec['capture_status'],'FULL_HTTP_ENTITY_BYTES')
        self.assertLessEqual(rec['attempt_started_at_utc'],rec['request_call_started_at_utc'])
        self.assertLessEqual(rec['request_call_started_at_utc'],rec['response_headers_at_utc'])
        self.assertNotIn('DO_NOT_STORE',str(rec))
        self.assertNotIn('apikey',c.request.call_args.kwargs['headers'])
        ctor.assert_called_once(); c.request.assert_called_once(); r.read.assert_called_once_with(p.MAX_BODY+1)

    def test_404_is_retained_not_parsed(self):
        raw=b'{"error":"fixture missing series"}'
        path=p.BASE+'/locations/0-826-0-289?'+p.u.urlencode({'parameter-name':'air_temperature:*:*:*','level':'1.5/2.0','datetime':START+'/'+END})
        c,r=self.reply(404,raw,{'Content-Type':'application/problem+json'})
        with patch.object(p.http.client,'HTTPSConnection',return_value=c):
            out=p.request(self.t,p.ESOH,path,lambda _:self.fail('error body parsed'))
        self.assertEqual(out['transport_status'],'HTTP_ERROR')
        rec=self.record();self.assertEqual(rec['url'],'https://'+p.ESOH+path)
        self.assertEqual(rec['http_status'],404)
        self.assertEqual((self.evidence.directory/rec['body_file']).read_bytes(),raw)
        self.assertEqual(rec['body_sha256'],hashlib.sha256(raw).hexdigest())
        self.assertNotIn('fixture missing series',str(out))

    def test_redirect_auth_rate_limit_never_read(self):
        for i,status in enumerate((302,401,403,407,429),1):
            c,r=self.reply(status,b'UNTRUSTED',{'Location':'https://example.invalid/SECRET','WWW-Authenticate':'secret'})
            with patch.object(p.http.client,'HTTPSConnection',return_value=c):
                self.assertEqual(self.t.get(p.ESOH,p.BASE),(status,b''))
            r.read.assert_not_called();c.request.assert_called_once()
            rec=self.record(i);self.assertEqual(rec['http_status'],status);self.assertIsNone(rec['body_sha256'])
            self.assertNotIn('SECRET',str(rec))
        self.assert_no_bodies()

    def test_auth_challenge_on_200_blocked(self):
        c,r=self.reply(200,b'UNTRUSTED',{'WWW-Authenticate':'fixture'})
        with patch.object(p.http.client,'HTTPSConnection',return_value=c):
            out=p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(out['transport_status'],'AUTH_CHALLENGE_BLOCKED')
        self.assertEqual(self.record()['capture_status'],'AUTH_CHALLENGE_NOT_CAPTURED')
        r.read.assert_not_called();self.assert_no_bodies()

    def test_oversize_not_retained(self):
        c,r=self.reply(200,b'1234')
        with patch.object(p,'MAX_BODY',3),patch.object(p.http.client,'HTTPSConnection',return_value=c):
            out=p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(out['transport_status'],'BODY_LIMIT');r.read.assert_called_once_with(4)
        self.assertEqual(self.record()['http_status'],200);self.assertEqual(self.record()['capture_status'],'BODY_LIMIT')
        self.assert_no_bodies()

    def test_declared_oversize_not_read(self):
        c,r=self.reply(200,b'fixture');r.length=p.MAX_BODY+1
        with patch.object(p.http.client,'HTTPSConnection',return_value=c):
            out=p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(out['transport_status'],'BODY_LIMIT');r.read.assert_not_called();self.assert_no_bodies()

    def test_short_eof_not_complete_evidence(self):
        c,r=self.reply(200,b'123');r.length=4
        with patch.object(p.http.client,'HTTPSConnection',return_value=c):
            out=p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(out['transport_status'],'INCOMPLETE_BODY')
        self.assertEqual(self.record()['declared_content_length'],4);self.assert_no_bodies()

    def test_exact_content_length_is_accepted(self):
        c,r=self.reply(200,b'123');r.length=3
        with patch.object(p.http.client,'HTTPSConnection',return_value=c):
            self.assertEqual(self.t.get(p.ESOH,p.BASE),(200,b'123'))
        self.assertEqual(self.record()['capture_status'],'FULL_HTTP_ENTITY_BYTES')
        self.assertEqual(self.record()['declared_content_length'],3)

    def test_real_httpresponse_short_eof(self):
        fake_socket=MagicMock();fake_socket.makefile.return_value=io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nabc')
        response=p.http.client.HTTPResponse(fake_socket);response.begin()
        conn=MagicMock();conn.getresponse.return_value=response
        with patch.object(p.http.client,'HTTPSConnection',return_value=conn):
            out=p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(out['transport_status'],'INCOMPLETE_BODY');self.assert_no_bodies()

    def test_real_httpresponse_chunked_entity(self):
        fake_socket=MagicMock();fake_socket.makefile.return_value=io.BytesIO(b'HTTP/1.1 404 Not Found\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n')
        response=p.http.client.HTTPResponse(fake_socket);response.begin()
        conn=MagicMock();conn.getresponse.return_value=response
        with patch.object(p.http.client,'HTTPSConnection',return_value=conn):
            self.assertEqual(self.t.get(p.ESOH,p.BASE),(404,b''))
        rec=self.record();self.assertEqual((self.evidence.directory/rec['body_file']).read_bytes(),b'abcde')
        self.assertEqual(rec['body_sha256'],hashlib.sha256(b'abcde').hexdigest());self.assertIsNone(rec['declared_content_length'])

    def test_encoded_body_not_retained(self):
        c,r=self.reply(404,b'xyz',{'Content-Encoding':'gzip'})
        with patch.object(p.http.client,'HTTPSConnection',return_value=c):
            out=p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(out['transport_status'],'ENCODING_UNSUPPORTED');r.read.assert_not_called()
        self.assertEqual(self.record()['content_encoding'],'UNSUPPORTED');self.assert_no_bodies()

    def test_timeout_preserves_attempt_not_response(self):
        with patch.object(p.http.client,'HTTPSConnection',side_effect=TimeoutError('SECRET')):
            out=p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(out['transport_status'],'TIMEOUT')
        rec=self.record();self.assertIsNone(rec['http_status']);self.assertIsNone(rec['request_call_started_at_utc'])
        self.assertEqual(rec['transport_status'],'TIMEOUT');self.assertNotIn('SECRET',str(rec));self.assert_no_bodies()

    def test_body_read_failure_preserves_headers(self):
        c,r=self.reply(200);r.read.side_effect=p.http.client.IncompleteRead(b'untrusted')
        with patch.object(p.http.client,'HTTPSConnection',return_value=c):
            out=p.request(self.t,p.DOM,'/AWS/OpenData/CyDoM.xml',p.dom_snapshot)
        self.assertEqual(out['transport_status'],'TRANSPORT_ERROR');self.assertEqual(self.record()['http_status'],200)
        self.assert_no_bodies()

    def test_capture_blocks_other_targets_and_keys(self):
        cases=[(p.GATEWAY,p.BASE,None),(p.AWC,p.BASE,None),(p.ESOH,p.BASE+'?apikey=fixture',None),
               (p.ESOH,p.BASE+'/locations/../bad',None),(p.DOM,'/other',None),(p.ESOH,p.BASE,'fixture')]
        with patch.object(p.http.client,'HTTPSConnection',side_effect=AssertionError),patch.object(p,'REVIEWED_GATEWAY_PATH',p.BASE):
            cases.append((p.GATEWAY,p.BASE,'fixture'))
            for host,path,key in cases:
                with self.subTest(host=host,path=path),self.assertRaises(p.ProbeError):self.t.get(host,path,key=key)
        self.assertEqual(self.t.calls,0);self.assert_no_bodies();self.assertEqual(list(self.evidence.directory.glob('request-*.json')),[])

    def test_capture_limit_five(self):
        self.t.calls=5
        with patch.object(p.http.client,'HTTPSConnection',side_effect=AssertionError):
            with self.assertRaisesRegex(p.ProbeError,'^BUDGET_EXHAUSTED$'):self.t.get(p.ESOH,p.BASE)
        self.assertEqual(self.t.calls,5)

    def test_capture_directory_not_reused(self):
        with self.assertRaises(FileExistsError):p.EvidenceStore(self.evidence.directory,W)

    def test_io_failure_not_provider_error(self):
        c,r=self.reply(200,b'fixture')
        with patch.object(p.http.client,'HTTPSConnection',return_value=c),patch.object(self.evidence,'body',side_effect=OSError('fixture')):
            with self.assertRaises(OSError):p.request(self.t,p.ESOH,p.BASE,p.metadata)
        self.assertEqual(self.t.calls,1);self.assert_no_bodies()

    def test_cli_capture_other_modes_blocked(self):
        for mode,region in [('offline','cyprus'),('key','cyprus'),('key-preflight','cyprus'),('public','kld'),('ghcnh-local','kld')]:
            with patch.object(p,'Transport',side_effect=AssertionError),redirect_stdout(io.StringIO()) as out:
                self.assertEqual(p.main(['--mode',mode,'--region',region,'--ack','--evidence-dir',str(self.root/'blocked')]),2)
                self.assertIn('EVIDENCE_MODE_BLOCKED',out.getvalue())
        self.assertFalse((self.root/'blocked').exists())

    def test_cli_cyprus_public_without_evidence_blocked(self):
        with patch.object(p,'Transport',side_effect=AssertionError),redirect_stdout(io.StringIO()) as out:
            self.assertEqual(p.main(['--mode','public','--ack']),2)
            self.assertIn('EVIDENCE_DIRECTORY_REQUIRED',out.getvalue())

    def test_cli_full_r1_failure_replay_no_provider_content_in_stdout(self):
        # Synthetic fixtures reproducing statuses, not recovered real response bytes.
        replies=[self.reply(200,j({'id':'observations','parameter_names':{'air_temperature:fixture':{}}})),
                 self.reply(200,j({'type':'FeatureCollection','features':[{'id':'0-826-0-289','geometry':{'type':'Point','coordinates':[32.9831,34.583]},'properties':{'name':'coastal'}}]})),
                 self.reply(404,b'UNTRUSTED_404'),self.reply(200,b'<root>UNTRUSTED_DOM</root>')]
        outdir=self.root/'replay';now=dt.datetime.now(p.UTC)
        with patch.object(p.http.client,'HTTPSConnection',side_effect=[c for c,r in replies]) as ctor,redirect_stdout(io.StringIO()) as out:
            code=p.main(['--mode','public','--ack','--start',p.iso(now-dt.timedelta(hours=2)),
                         '--end',p.iso(now+dt.timedelta(hours=7)),'--evidence-dir',str(outdir)])
        self.assertEqual(code,0);self.assertEqual(ctor.call_count,4)
        summary=json.loads(out.getvalue());self.assertEqual(summary['requests_attempted'],4);self.assertFalse(summary['publication_eligible'])
        self.assertNotIn('UNTRUSTED',out.getvalue());self.assertNotIn('0-826-0-289',out.getvalue())
        result=json.loads((outdir/'result.json').read_text());self.assertFalse(result['window']['window_complete'])
        self.assertEqual(result['esoh_series']['0-826-0-289']['http_status'],404)
        self.assertEqual(result['dom']['data']['schema_status'],'SCHEMA_UNRECOGNIZED');self.assertIsNone(result['dom']['data']['night_minimum_c'])
        for i in range(1,5):
            rec=json.loads((outdir/f'request-{i:02d}.json').read_text())
            self.assertEqual(rec['body_sha256'],hashlib.sha256((outdir/rec['body_file']).read_bytes()).hexdigest())

    def test_workflow_public_artifact_scope(self):
        wf=(pathlib.Path(__file__).resolve().parents[1]/'.github/workflows/night_minimum_source_probe.yml').read_text()
        self.assertIn('id: public_probe',wf);self.assertIn('--evidence-dir="${RUNNER_TEMP}/night-minimum-public-evidence"',wf)
        self.assertIn("inputs.mode == 'public' && steps.public_probe.outcome == 'success'",wf)
        self.assertIn('actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02',wf)
        self.assertIn('night-minimum-public-evidence/*.json',wf);self.assertIn('night-minimum-public-evidence/*.body',wf)
        self.assertIn('retention-days: 3',wf);self.assertIn('if-no-files-found: error',wf)
        self.assertEqual(wf.count('secrets.METEOGATE_API_KEY'),1)
        self.assertIn('python-version: "3.11"',wf);self.assertIn('contents: read',wf)


# Exact synthetic fixture from accepted DoM schema evidence (not real observations).
# Structure adapted from Cyprus Department of Meteorology, CC BY 4.0.
# Dataset: https://www.data.gov.cy/en/dataset/405
# License: https://creativecommons.org/licenses/by/4.0/
DOM_ELEMENT_FIXTURE = b'''<?xml version="1.0" encoding="UTF-8"?>
<meteorology>
  <copyright>Synthetic values and identity. Structure adapted from Cyprus Department of Meteorology, CC BY 4.0.</copyright>
  <stations>
    <station><station_code>FIXTURE_A</station_code><station_latitude>35.0</station_latitude><station_longitude>33.0</station_longitude></station>
  </stations>
  <observations>
    <station_code>FIXTURE_A</station_code><date_time>2000-01-01 10:00 (Local Time)</date_time>
    <observation><observation_name>Air Temperature (1.2m)</observation_name><observation_value>12.5</observation_value><observation_unit>Celcius</observation_unit></observation>
    <observation><observation_name>Air Temperature (5cm)</observation_name><observation_value>10.2</observation_value><observation_unit>Celcius</observation_unit></observation>
  </observations>
</meteorology>
'''


class DoMElementTests(unittest.TestCase):
    """Observed schema, synthetic values; never requires a live DoM response."""

    def root(self):
        return p.ET.fromstring(DOM_ELEMENT_FIXTURE)

    def parse(self, root=None):
        body = DOM_ELEMENT_FIXTURE if root is None else p.ET.tostring(root, encoding='utf-8')
        # Only the test identity is synthetic; do not extend the runtime station allowlist.
        with patch.object(p, 'DOM_STATIONS', ('FIXTURE_A', 'TROODOS')):
            return p.dom_snapshot(body)

    def group(self, root):
        return root.find('observations')

    def observation(self, root, index=0):
        return self.group(root).findall('observation')[index]

    def test_exact_fixture_and_snapshot_contract(self):
        self.assertEqual(hashlib.sha256(DOM_ELEMENT_FIXTURE).hexdigest(),
                         '870c6f3b556bd2d7f31a47902b7df32dec19a60ed96f03ce57c8ed8058716ebb')
        r = self.parse()
        self.assertEqual(r['schema_variant'], 'DOM_AWS_ELEMENT_BASED')
        self.assertEqual(r['schema_status'], 'STRUCTURE_CANDIDATE')
        self.assertEqual(r['stations_found'], ['FIXTURE_A'])
        self.assertEqual(r['catalog_station_count'], 1)
        self.assertEqual(r['matched_observation_group_count'], 1)
        self.assertEqual(r['catalog_without_observations_count'], 0)
        self.assertEqual(r['station_identity_status'], 'CATALOG_CODE_MATCH_ONLY')
        self.assertEqual(r['documented_fields_by_station']['FIXTURE_A'],
                         ['Air Temperature (1.2m)', 'Air Temperature (5cm)'])
        self.assertEqual(r['documented_sensor_heights_m']['Air Temperature (1.2m)'], 1.2)
        self.assertEqual(r['documented_sensor_heights_m']['Air Temperature (5cm)'], .05)
        self.assertEqual(r['missing_temperature_fields_by_station']['FIXTURE_A'], [])
        for field in ('Air Temperature (1.2m)', 'Air Temperature (5cm)'):
            self.assertEqual(r['unit_candidates']['FIXTURE_A'][field], 'MATCHES_DOCUMENTATION')
            self.assertEqual(r['value_candidates']['FIXTURE_A'][field], 'FINITE_NUMERIC_CANDIDATE')
        self.assertTrue(r['snapshot_only'])
        self.assertFalse(r['publication_eligible'])
        self.assertIsNone(r['night_minimum_c'])
        self.assertEqual(r['road_ice_status'], 'UNKNOWN')
        self.assertEqual(r['qc_status'], 'PRELIMINARY')
        self.assertEqual(r['daily_minimum_interval'], 'UNVERIFIED')
        self.assertEqual(r['unit_and_height_status'], 'DOCUMENTATION_ONLY')
        self.assertNotIn('12.5', json.dumps(r)); self.assertNotIn('10.2', json.dumps(r))

    def test_unlisted_station_only_structural_match(self):
        r = p.dom_snapshot(DOM_ELEMENT_FIXTURE)
        self.assertEqual(r['schema_status'], 'STRUCTURE_CANDIDATE')
        self.assertEqual(r['matched_observation_group_count'], 1)
        self.assertEqual(r['stations_found'], [])
        self.assertEqual(r['value_candidates'], {})

    def test_documented_station_exact_join(self):
        root = self.root()
        root.find('stations/station/station_code').text = 'TROODOS'
        self.group(root).find('station_code').text = 'TROODOS'
        r = p.dom_snapshot(p.ET.tostring(root))
        self.assertEqual(r['stations_found'], ['TROODOS'])
        self.assertEqual(r['missing_temperature_fields_by_station']['TROODOS'], [])

    def test_six_mountain_groups_keep_distinct_local_times_and_missing_height(self):
        root = self.root(); catalog = root.find('stations'); station = catalog[0]; group = self.group(root)
        catalog.remove(station); root.remove(group)
        for index, code in enumerate(('AGROS', 'KYPEROUNTA', 'PLATANIA', 'PRODROMOS', 'SAITTAS', 'TROODOS')):
            record = p.ET.fromstring(p.ET.tostring(station)); record.find('station_code').text = code
            catalog.append(record)
            observed = p.ET.fromstring(p.ET.tostring(group)); observed.find('station_code').text = code
            observed.find('date_time').text = f'2000-01-01 10:0{index} (Local Time)'
            observed.remove(observed.findall('observation')[1]); root.append(observed)
        r = p.dom_snapshot(p.ET.tostring(root))
        self.assertEqual(r['catalog_station_count'], 6)
        self.assertEqual(r['matched_observation_group_count'], 6)
        self.assertEqual(len(r['stations_found']), 6)
        for index, code in enumerate(('AGROS', 'KYPEROUNTA', 'PLATANIA', 'PRODROMOS', 'SAITTAS', 'TROODOS')):
            self.assertEqual(r['missing_temperature_fields_by_station'][code], ['Air Temperature (5cm)'])
            self.assertEqual(r['observation_time_by_station'][code]['source_text'], f'2000-01-01 10:0{index} (Local Time)')
            self.assertIsNone(r['observation_time_by_station'][code]['observation_time_utc'])
        self.assertIsNone(r['night_minimum_c']); self.assertFalse(r['publication_eligible'])

    def test_duplicate_catalog_code(self):
        root = self.root(); catalog = root.find('stations')
        catalog.append(p.ET.fromstring(p.ET.tostring(catalog[0])))
        with self.assertRaisesRegex(ValueError, 'DOM_AMBIGUOUS_STATION_ID'):
            self.parse(root)

    def test_case_collision_in_catalog(self):
        root = self.root(); catalog = root.find('stations')
        other = p.ET.fromstring(p.ET.tostring(catalog[0]))
        other.find('station_code').text = 'fixture_a'; catalog.append(other)
        with self.assertRaisesRegex(ValueError, 'DOM_AMBIGUOUS_STATION_ID'):
            self.parse(root)

    def test_duplicate_catalog_container(self):
        root = self.root(); root.append(p.ET.fromstring(p.ET.tostring(root.find('stations'))))
        with self.assertRaisesRegex(ValueError, 'DOM_AMBIGUOUS_CATALOG'):
            self.parse(root)

    def test_duplicate_observation_group(self):
        root = self.root(); root.append(p.ET.fromstring(p.ET.tostring(self.group(root))))
        with self.assertRaisesRegex(ValueError, 'DOM_UNMATCHED_OR_DUPLICATE_GROUP'):
            self.parse(root)

    def test_unmatched_and_case_mismatched_groups(self):
        for code in ('NOT_IN_CATALOG', 'fixture_a'):
            with self.subTest(code=code):
                root = self.root(); self.group(root).find('station_code').text = code
                with self.assertRaisesRegex(ValueError, 'DOM_UNMATCHED_OR_DUPLICATE_GROUP'):
                    self.parse(root)

    def test_ambiguous_scalar_station_code(self):
        root = self.root(); p.ET.SubElement(self.group(root), 'station_code').text = 'TROODOS'
        with self.assertRaisesRegex(ValueError, 'DOM_AMBIGUOUS_SCALAR'):
            self.parse(root)

    def test_missing_station_code_and_catalog(self):
        for missing in ('station_code', 'stations'):
            with self.subTest(missing=missing):
                root = self.root()
                if missing == 'stations': root.remove(root.find('stations'))
                else: self.group(root).remove(self.group(root).find('station_code'))
                with self.assertRaises(ValueError): self.parse(root)

    def test_invalid_catalog_coordinates(self):
        for value in ('NaN', '91', 'not_numeric'):
            with self.subTest(value=value):
                root = self.root(); root.find('stations/station/station_latitude').text = value
                with self.assertRaises(ValueError): self.parse(root)

    def test_catalog_station_without_group(self):
        root = self.root(); catalog = root.find('stations')
        extra = p.ET.fromstring(p.ET.tostring(catalog[0]))
        extra.find('station_code').text = 'TROODOS'; catalog.append(extra)
        r = self.parse(root)
        self.assertEqual(r['catalog_station_count'], 2)
        self.assertEqual(r['matched_observation_group_count'], 1)
        self.assertEqual(r['catalog_without_observations_count'], 1)
        self.assertEqual(r['documented_catalog_stations_without_observations'], ['TROODOS'])
        self.assertNotIn('TROODOS', r['value_candidates'])

    def test_no_groups_unrecognized(self):
        root = self.root(); root.remove(self.group(root)); r = self.parse(root)
        self.assertEqual(r['schema_status'], 'SCHEMA_UNRECOGNIZED')
        self.assertEqual(r['catalog_without_observations_count'], 1)
        self.assertIsNone(r['night_minimum_c'])

    def test_duplicate_observation_name(self):
        root = self.root(); self.group(root).append(p.ET.fromstring(p.ET.tostring(self.observation(root))))
        with self.assertRaisesRegex(ValueError, 'DOM_DUPLICATE_OBSERVATION'):
            self.parse(root)

    def test_duplicate_observation_scalar(self):
        for tag in ('observation_name', 'observation_unit', 'observation_value'):
            with self.subTest(tag=tag):
                root = self.root(); p.ET.SubElement(self.observation(root), tag).text = 'synthetic'
                with self.assertRaisesRegex(ValueError, 'DOM_AMBIGUOUS_SCALAR'):
                    self.parse(root)

    def test_missing_observation_name_rejected(self):
        root = self.root(); obs = self.observation(root); obs.remove(obs.find('observation_name'))
        with self.assertRaisesRegex(ValueError, 'DOM_REQUIRED_SCALAR_MISSING'):
            self.parse(root)

    def test_missing_height_not_inferred(self):
        root = self.root(); self.group(root).remove(self.observation(root, 1)); r = self.parse(root)
        self.assertEqual(r['missing_temperature_fields_by_station']['FIXTURE_A'], ['Air Temperature (5cm)'])
        self.assertNotIn('Air Temperature (5cm)', r['value_candidates']['FIXTURE_A'])
        self.assertEqual(r['road_ice_status'], 'UNKNOWN')

    def test_missing_value_and_unit(self):
        root = self.root(); obs = self.observation(root)
        obs.remove(obs.find('observation_value')); obs.remove(obs.find('observation_unit'))
        r = self.parse(root)
        self.assertEqual(r['value_candidates']['FIXTURE_A']['Air Temperature (1.2m)'], 'MISSING_OR_INVALID')
        self.assertEqual(r['unit_candidates']['FIXTURE_A']['Air Temperature (1.2m)'], 'MISSING_OR_UNVERIFIED')
        self.assertEqual(r['missing_temperature_fields_by_station']['FIXTURE_A'], [])

    def test_nonfinite_invalid_and_out_of_range(self):
        for value in ('NaN', 'Infinity', '-91', '66', 'bad', ''):
            with self.subTest(value=value):
                root = self.root(); self.observation(root).find('observation_value').text = value
                self.assertEqual(self.parse(root)['value_candidates']['FIXTURE_A']['Air Temperature (1.2m)'],
                                 'MISSING_OR_INVALID')

    def test_unit_alias_scoped_and_unknown_unit(self):
        with self.assertRaises(ValueError): p.temp_c(12.5, 'Celcius')
        root = self.root(); self.observation(root).find('observation_unit').text = 'K'
        self.observation(root, 1).find('observation_name').text = 'Relative Humidity (1.2m)'
        r = self.parse(root)
        for field in ('Air Temperature (1.2m)', 'Relative Humidity (1.2m)'):
            self.assertEqual(r['unit_candidates']['FIXTURE_A'][field], 'MISSING_OR_UNVERIFIED')
        self.assertFalse(r['publication_eligible'])

    def test_local_time_literal_unresolved(self):
        r = self.parse(); t = r['observation_time_by_station']['FIXTURE_A']
        self.assertEqual(r['timestamp_element_candidates'], 1)
        self.assertEqual(r['timestamp_attribute_candidates'], 0)
        self.assertEqual(t['source_text'], '2000-01-01 10:00 (Local Time)')
        self.assertIsNone(t['observation_time_utc'])
        self.assertEqual(t['time_status'], 'LOCAL_TIME_OFFSET_UNVERIFIED')
        self.assertEqual(t['dst_status'], 'UNRESOLVED')

    def test_potential_dst_fold_not_resolved(self):
        root = self.root(); self.group(root).find('date_time').text = '2026-10-25 03:30 (Local Time)'
        t = self.parse(root)['observation_time_by_station']['FIXTURE_A']
        self.assertEqual(t['source_text'], '2026-10-25 03:30 (Local Time)')
        self.assertIsNone(t['observation_time_utc']); self.assertEqual(t['dst_status'], 'UNRESOLVED')

    def test_missing_and_invalid_time(self):
        for value in (None, '', '2026-02-30 10:00 (Local Time)', '2026-12-09 25:00 (Local Time)',
                      '2026-12-09T10:00:00Z', 'UNTRUSTED_TIMESTAMP'):
            with self.subTest(value=value):
                root = self.root(); group = self.group(root)
                if value is None: group.remove(group.find('date_time'))
                else: group.find('date_time').text = value
                t = self.parse(root)['observation_time_by_station']['FIXTURE_A']
                self.assertIsNone(t['source_text']); self.assertIsNone(t['observation_time_utc'])
                self.assertEqual(t['time_status'], 'MISSING_OR_INVALID')

    def test_duplicate_timestamp_rejected(self):
        root = self.root(); p.ET.SubElement(self.group(root), 'date_time').text = '2000-01-01 11:00 (Local Time)'
        with self.assertRaisesRegex(ValueError, 'DOM_AMBIGUOUS_SCALAR'):
            self.parse(root)

    def test_daily_extreme_not_night_minimum(self):
        root = self.root(); self.observation(root).find('observation_name').text = 'Extreme Day Min. Temp.'
        self.observation(root).find('observation_value').text = '-5.0'
        r = self.parse(root)
        self.assertEqual(r['unit_candidates']['FIXTURE_A']['Extreme Day Min. Temp.'], 'MATCHES_DOCUMENTATION')
        self.assertEqual(r['daily_minimum_interval'], 'UNVERIFIED')
        self.assertIsNone(r['night_minimum_c']); self.assertEqual(r['road_ice_status'], 'UNKNOWN')
        self.assertFalse(r['publication_eligible'])

    def test_mixed_schema_namespace_nested_and_malformed_rejected(self):
        bodies = [DOM_ELEMENT_FIXTURE.replace(b'<meteorology>', b'<meteorology xmlns="urn:unknown">'),
                  DOM_ELEMENT_FIXTURE.replace(b'<observations>', b'<observations station_code="TROODOS">'),
                  DOM_ELEMENT_FIXTURE.replace(b'<observation_value>12.5</observation_value>', b'<observation_value><value>12.5</value></observation_value>'),
                  DOM_ELEMENT_FIXTURE.replace(b'<observation>', b'<unreviewed><observation>', 1).replace(
                      b'</observation>', b'</observation></unreviewed>', 1),
                  DOM_ELEMENT_FIXTURE[:-20]]
        for body in bodies:
            with self.subTest(body=body[:90]):
                with self.assertRaises((ValueError, p.ET.ParseError)): p.dom_snapshot(body)

    def test_transport_parser_failure_classification(self):
        root = self.root(); self.group(root).find('station_code').text = 'UNKNOWN'
        r = p.request(Fake([(200, p.ET.tostring(root))]), p.DOM, '/AWS/OpenData/CyDoM.xml', p.dom_snapshot)
        self.assertEqual(r['http_status'], 200)
        self.assertEqual(r['transport_status'], 'SCHEMA_UNRECOGNIZED')
        self.assertNotIn('data', r)

    def test_unknown_field_not_emitted(self):
        root = self.root(); self.observation(root).find('observation_name').text = 'UNREVIEWED_FIELD'
        self.observation(root).find('observation_value').text = 'UNREVIEWED_VALUE'
        r = self.parse(root)
        self.assertNotIn('UNREVIEWED', json.dumps(r))
        self.assertEqual(r['missing_temperature_fields_by_station']['FIXTURE_A'], ['Air Temperature (1.2m)'])

    def test_oversize_body_rejected(self):
        with patch.object(p, 'MAX_BODY', 10), self.assertRaisesRegex(ValueError, 'BODY_LIMIT'):
            p.dom_snapshot(DOM_ELEMENT_FIXTURE)


if __name__=='__main__':unittest.main()
