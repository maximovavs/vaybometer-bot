import datetime as dt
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

if __name__=='__main__':unittest.main()
