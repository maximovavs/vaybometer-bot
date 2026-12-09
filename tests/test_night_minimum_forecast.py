"""R5 offline only. Original public R4 body is byte-for-byte, not a live forecast."""
import ast
import copy
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import unittest
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools.night_minimum_probe.forecast_window import diagnose_capture

# Extract the exact pure integration entry point without importing transport or
# optional dependencies (the existing weather import can construct a socket).
node = next(n for n in ast.parse((ROOT/'weather.py').read_text(encoding='utf-8')).body
            if isinstance(n, ast.FunctionDef) and n.name == 'diagnose_cyprus_night_forecast')
namespace = {}
exec(compile(ast.Module(body=[node], type_ignores=[]), 'weather.py', 'exec'), namespace)
entry = namespace['diagnose_cyprus_night_forecast']
UTC = timezone.utc
TZ = ZoneInfo('Asia/Nicosia')
NIGHT = date(2026,12,10)
AS_OF = datetime.fromisoformat('2026-12-09T20:49:54.216521+00:00')
RETRIEVED = datetime.fromisoformat('2026-12-09T20:47:03.250519+00:00')
BODY = (ROOT/'tests/fixtures/night_minimum_troodos_r4.json').read_bytes()
ORIGINAL_SHA = '48893c09c0bcd29089188255b9780fe6fd3957a781a8e4221bd15f35a953162f'
# Exact R4 record fields consumed by the adapter; historical as_of only.
CAPTURE = dict(method='GET', status='CAPTURED', http_status=200, tls_connected=True,
    body_complete=True, credentials_used=False, get_invocations=1, retries=0,
    redirects_followed=0, content_encoding='identity', content_type='application/json; charset=utf-8',
    declared_content_length=None, capture_basis='http.client HTTP entity bytes, not packet trace',
    body_bytes=991, body_sha256=ORIGINAL_SHA,
    request_started_at_utc='2026-12-09T20:47:03.177240+00:00',
    headers_received_at_utc='2026-12-09T20:47:03.249679+00:00', retrieved_at_utc=RETRIEVED.isoformat(),
    url='https://api.open-meteo.com/v1/forecast?latitude=34.916&longitude=32.823&hourly=temperature_2m&timezone=GMT&timeformat=unixtime&temperature_unit=celsius&start_date=2026-12-10&end_date=2026-12-11')


def stamp(body, cap=None):
    return {**(CAPTURE if cap is None else cap), 'body_bytes':len(body),
            'body_sha256':hashlib.sha256(body).hexdigest()}


def serialized(obj):
    return json.dumps(obj, ensure_ascii=False).encode('utf-8')


def run(body=BODY, cap=None, *, night=NIGHT, as_of=AS_OF, max_age=900):
    return entry(body, capture=CAPTURE if cap is None else cap, night_date=night,
                 as_of=as_of, max_age_seconds=max_age)


def synthetic(night):
    start = datetime.combine(night,time(18),tzinfo=TZ).astimezone(UTC)
    end = datetime.combine(night+timedelta(days=1),time(9),tzinfo=TZ).astimezone(UTC)
    timestamps = list(range(int(start.timestamp()),int(end.timestamp()),3600))
    raw = json.loads(BODY)
    raw['hourly'] = {'time':timestamps,'temperature_2m':[2.0]*len(timestamps)}
    # Deliberately contradictory daily values; never used.
    raw['daily'] = {'temperature_2m_min':[-15]}
    body = serialized(raw)
    retrieved = start-timedelta(hours=1)
    q = dict(latitude='34.916',longitude='32.823',hourly='temperature_2m',timezone='GMT',
             timeformat='unixtime',temperature_unit='celsius',start_date=start.date().isoformat(),end_date=end.date().isoformat())
    cap = stamp(body,{**CAPTURE,'url':'https://api.open-meteo.com/v1/forecast?'+urlencode(q),
        'request_started_at_utc':(retrieved-timedelta(seconds=2)).isoformat(),
        'headers_received_at_utc':(retrieved-timedelta(seconds=1)).isoformat(),'retrieved_at_utc':retrieved.isoformat()})
    return body,cap,retrieved+timedelta(seconds=30)


class ForecastIntegrationTests(unittest.TestCase):
    def safe(self,result):
        self.assertIs(result['publication_eligible'],False)
        self.assertIsNone(result['night_minimum_c'])
        self.assertEqual(result['road_ice_status'],'UNKNOWN')
        self.assertEqual(result['frost_status'],'UNKNOWN')
        self.assertEqual(result['site_status'],'UNVERIFIED')
        self.assertEqual(result['model_run_status'],'UNVERIFIED')

    def reject(self,result,reason=None):
        self.safe(result)
        self.assertEqual(result['quality_status'],'UNQUALIFIED')
        self.assertIsNone(result['forecast_sample_min_c'])
        self.assertEqual(result['air_freezing_signal'],'UNKNOWN')
        self.assertIsNotNone(result['reason'])
        if reason is not None:self.assertEqual(result['reason'],reason)

    def altered(self,fn):
        raw=json.loads(BODY);fn(raw);b=serialized(raw);return run(b,stamp(b))

    def test_exact_original_replay(self):
        self.assertEqual(len(BODY),991)
        self.assertEqual(hashlib.sha256(BODY).hexdigest(),ORIGINAL_SHA)
        cap=copy.deepcopy(CAPTURE)
        result=run(cap=cap)
        self.safe(result)
        self.assertEqual(result['quality_status'],'DOCUMENTED_SCHEMA_CANDIDATE')
        self.assertEqual(result['forecast_sample_min_c'],4.3)
        self.assertEqual(result['sample_count'],15)
        self.assertEqual(result['expected_samples'],15)
        self.assertEqual(result['window_start_utc'],'2026-12-10T16:00:00+00:00')
        self.assertEqual(result['window_end_utc'],'2026-12-11T07:00:00+00:00')
        self.assertEqual(result['grid_elevation_m'],1165)
        self.assertEqual(result['source_body_sha256'],ORIGINAL_SHA)
        self.assertIsNone(result['model_run_time'])
        self.assertEqual(result['source_status'],'CALLER_CAPTURE_RECORD_ONLY')
        self.assertEqual(cap,CAPTURE)
        self.assertEqual(result,diagnose_capture(BODY,capture=cap,night_date=NIGHT,as_of=AS_OF,max_age_seconds=900))

    def test_dst_civil_window(self):
        for night, expected in ((date(2026,3,28),14),(date(2026,10,24),16),(NIGHT,15)):
            with self.subTest(night=night):
                b,c,a=synthetic(night);res=run(b,c,night=night,as_of=a)
                self.safe(res);self.assertEqual(res['sample_count'],expected)
                self.assertEqual(res['forecast_sample_min_c'],2.0)

    def test_daily_min_ignored(self):
        res=self.altered(lambda d:d.update(daily={'temperature_2m_min':[-40]}))
        self.safe(res);self.assertEqual(res['forecast_sample_min_c'],4.3)

    def test_air_freezing_does_not_clear_or_confirm_road_ice(self):
        def change(d):d['hourly']['temperature_2m'][16]=-2
        res=self.altered(change);self.safe(res)
        self.assertEqual(res['forecast_sample_min_c'],-2)
        self.assertEqual(res['air_freezing_signal'],'PRESENT_IN_SAMPLES')

    def test_raw_not_normalized(self):
        self.reject(self.altered(lambda d:d['hourly'].update(time=list(map(str,d['hourly']['time'])))), 'TIME_GRID_INVALID_OR_DUPLICATED')

    def test_no_hourly_daily_only(self):
        self.reject(self.altered(lambda d:(d.pop('hourly'),d.update(daily={'temperature_2m_min':[-20]}))), 'HOURLY_MISSING')

    def test_missing_hour(self):
        def change(d):
            for k in ('time','temperature_2m'):del d['hourly'][k][20]
        self.reject(self.altered(change),'WINDOW_COVERAGE_INCOMPLETE')

    def test_duplicate_hour(self):
        self.reject(self.altered(lambda d:d['hourly']['time'].__setitem__(20,d['hourly']['time'][19])), 'TIME_GRID_INVALID_OR_DUPLICATED')

    def test_mismatched_array(self):
        self.reject(self.altered(lambda d:d['hourly']['temperature_2m'].pop()),'ARRAY_SHAPE_INVALID')

    def test_invalid_temperature(self):
        for bad in (None,True,'4.3',-100,100):
            with self.subTest(bad=bad):
                self.reject(self.altered(lambda d:d['hourly']['temperature_2m'].__setitem__(20,bad)), 'TEMPERATURE_INVALID_OR_MISSING')

    def test_wrong_units(self):
        self.reject(self.altered(lambda d:d['hourly_units'].update(temperature_2m='°F')),'UNITS_UNVERIFIED')

    def test_non_utc(self):
        self.reject(self.altered(lambda d:d.update(utc_offset_seconds=7200)), 'UTC_RESPONSE_REQUIRED')

    def test_grid_metadata(self):
        self.reject(self.altered(lambda d:d.update(latitude=0)), 'GRID_OUTSIDE_CYPRUS_OR_INVALID')
        self.reject(self.altered(lambda d:d.pop('elevation')), 'GRID_METADATA_MISSING_OR_INVALID')

    def test_stale(self):
        self.reject(run(as_of=RETRIEVED+timedelta(seconds=901)),'CAPTURE_FRESHNESS_UNVERIFIED')
        self.reject(run(max_age=True),'CAPTURE_FRESHNESS_UNVERIFIED')

    def test_window_already_started(self):
        self.reject(run(as_of=datetime(2026,12,10,16,1,tzinfo=UTC),max_age=200000),'WINDOW_INVALID_OR_NOT_FUTURE')

    def test_naive_and_bad_date(self):
        self.reject(run(as_of=AS_OF.replace(tzinfo=None)))
        self.reject(run(night='2026-12-10'),'NIGHT_DATE_INVALID')

    def test_wrong_hash_and_size(self):
        self.reject(run(BODY+b' '),'CAPTURE_INTEGRITY_MISMATCH')
        self.reject(run(cap={**CAPTURE,'body_bytes':990}),'CAPTURE_INTEGRITY_MISMATCH')

    def test_transport(self):
        for field,value in (('http_status',302),('tls_connected',False),('body_complete',False),('retries',1),('get_invocations',2),('credentials_used',True),('content_encoding','gzip'),('redirects_followed',1),('declared_content_length',10)):
            with self.subTest(field=field): self.reject(run(cap={**CAPTURE,field:value}),'CAPTURE_TRANSPORT_UNVERIFIED')

    def test_url(self):
        for url in (CAPTURE['url'].replace('34.916','34.917'),CAPTURE['url']+'&apikey=abc',CAPTURE['url'].replace('https:','http:'),CAPTURE['url'].replace('2026-12-10','2026-12-09'),CAPTURE['url'].replace('api.open-meteo.com','example.org')):
            with self.subTest(url=url):self.reject(run(cap={**CAPTURE,'url':url}))

    def test_capture_time(self):
        for value in ('2026-12-09T20:47:03','2026-12-09T23:47:03+02:00','2026-12-09T20:46:03+00:00','2026-12-10T20:47:03+00:00'):
            with self.subTest(value=value):self.reject(run(cap={**CAPTURE,'retrieved_at_utc':value}),'CAPTURE_TIME_UNVERIFIED')

    def test_corrupt_json(self):
        for body in (b'{',b'\xff',b'{"latitude":1,"latitude":2}',b'{"latitude":NaN}',b'[]'):
            with self.subTest(body=body):self.reject(run(body,stamp(body)))

    def test_explicit_error_response(self):
        self.reject(self.altered(lambda d:d.update(reason='error')), 'RESPONSE_INVALID')


if __name__ == '__main__':unittest.main()
