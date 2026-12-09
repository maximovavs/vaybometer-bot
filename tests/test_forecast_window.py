import copy
import datetime as dt
import unittest
from zoneinfo import ZoneInfo
from forecast_window import diagnose

UTC=dt.timezone.utc
CY=ZoneInfo('Asia/Nicosia')

class ForecastWindowTests(unittest.TestCase):
    def setUp(self):
        self.s=dt.datetime(2026,12,10,18,tzinfo=CY)
        self.e=dt.datetime(2026,12,11,9,tzinfo=CY)
        self.a=self.s-dt.timedelta(hours=1)
        self.r=self.a-dt.timedelta(minutes=5)
        self.raw=self.fixture(self.s,self.e)

    @staticmethod
    def fixture(s,e):
        ts=list(range(int(s.timestamp())-3600,int(e.timestamp())+3600,3600))
        return {'timezone':'GMT','utc_offset_seconds':0,'latitude':34.9,'longitude':32.8,'elevation':1500,
                'hourly_units':{'time':'unixtime','temperature_2m':'°C'},
                'hourly':{'time':ts,'temperature_2m':[-20]+[2]*(len(ts)-2)+[-30]},
                'daily':{'temperature_2m_min':[-50]}}

    def call(self, raw=None, **kw):
        args=dict(start=self.s,end=self.e,as_of=self.a,retrieved_at=self.r,max_age_seconds=900)
        args.update(kw)
        out=diagnose(self.raw if raw is None else raw,**args)
        self.assertIsNone(out['night_minimum_c'])
        self.assertFalse(out['publication_eligible'])
        self.assertEqual(out['road_ice_status'],'UNKNOWN')
        self.assertEqual(out['frost_status'],'UNKNOWN')
        return out

    def blocked(self, raw=None, **kw):
        out=self.call(raw,**kw)
        self.assertIsNone(out['forecast_sample_min_c'])
        self.assertEqual(out['quality_status'],'UNQUALIFIED')
        self.assertEqual(out['air_freezing_signal'],'UNKNOWN')

    def test_exact_cross_midnight_half_open(self):
        out=self.call()
        self.assertEqual(out['forecast_sample_min_c'],2)
        self.assertEqual(out['sample_count'],15)
        self.assertEqual(out['air_freezing_signal'],'NOT_SEEN_IN_SAMPLES')
        self.assertEqual(out['site_status'],'UNVERIFIED')

    def test_freezing_positive_signal_not_road_ice(self):
        self.raw['hourly']['temperature_2m'][3]=0
        self.assertEqual(self.call()['air_freezing_signal'],'PRESENT_IN_SAMPLES')

    def test_negative_temperature(self):
        self.raw['hourly']['temperature_2m'][4]=-3.2
        self.assertEqual(self.call()['forecast_sample_min_c'],-3.2)

    def test_missing_hour(self):
        self.raw['hourly']['time'].pop(3)
        self.raw['hourly']['temperature_2m'].pop(3)
        self.blocked()

    def test_duplicate_hour(self):
        self.raw['hourly']['time'][3]=self.raw['hourly']['time'][2]
        self.blocked()

    def test_reversed_time(self):
        t=self.raw['hourly']['time'];t[2],t[3]=t[3],t[2]
        self.blocked()

    def test_missing_value(self):
        self.raw['hourly']['temperature_2m'][3]=None;self.blocked()

    def test_nan_bool_out_of_range(self):
        for v in (float('nan'),float('inf'),True,'0',-91,66):
            with self.subTest(v=v):
                raw=copy.deepcopy(self.raw);raw['hourly']['temperature_2m'][3]=v;self.blocked(raw)

    def test_units(self):
        self.raw['hourly_units']['temperature_2m']='°F';self.blocked()

    def test_local_time_rejected(self):
        self.raw['timezone']='Asia/Nicosia';self.raw['utc_offset_seconds']=7200;self.blocked()

    def test_timestamp_strings_rejected(self):
        self.raw['hourly']['time']=[str(t) for t in self.raw['hourly']['time']];self.blocked()

    def test_shape_mismatch(self):
        self.raw['hourly']['temperature_2m'].pop();self.blocked()

    def test_daily_only(self):
        del self.raw['hourly'];self.blocked()

    def test_stale(self): self.blocked(retrieved_at=self.a-dt.timedelta(hours=1))
    def test_future_capture(self): self.blocked(retrieved_at=self.a+dt.timedelta(seconds=1))
    def test_started_night(self): self.blocked(as_of=self.s+dt.timedelta(hours=1),retrieved_at=self.s)
    def test_naive_window(self): self.blocked(start=self.s.replace(tzinfo=None))
    def test_invalid_freshness_policy(self): self.blocked(max_age_seconds=True)
    def test_missing_elevation(self): del self.raw['elevation'];self.blocked()

    def test_spring_dst_14_hours(self):
        s=dt.datetime(2026,3,28,18,tzinfo=CY);e=dt.datetime(2026,3,29,9,tzinfo=CY)
        a=s-dt.timedelta(hours=1)
        out=self.call(self.fixture(s,e),start=s,end=e,as_of=a,retrieved_at=a)
        self.assertEqual(out['sample_count'],14)

    def test_autumn_dst_16_hours(self):
        s=dt.datetime(2026,10,24,18,tzinfo=CY);e=dt.datetime(2026,10,25,9,tzinfo=CY)
        a=s-dt.timedelta(hours=1)
        out=self.call(self.fixture(s,e),start=s,end=e,as_of=a,retrieved_at=a)
        self.assertEqual(out['sample_count'],16)

if __name__=='__main__': unittest.main(verbosity=2)
