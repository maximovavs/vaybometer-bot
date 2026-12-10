"""Offline R7.5 tests. Synthetic future records are not provider evidence.

Historical fixture: ECMWF IFS via Open-Meteo (https://open-meteo.com/),
CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Raw response
unchanged; capture metadata newline-normalized only. Replay computes an hourly
sample minimum; synthetic tests alter values/times for test purposes only.
"""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import unittest
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from tools.night_minimum_probe import single_run as s

FIX = Path(__file__).parent / "fixtures"
BODY = (FIX / "night_minimum_single_run_r74_r2.json").read_bytes()
CAPTURE = json.loads((FIX / "night_minimum_single_run_r74_r2_capture.json").read_bytes())
UTC = timezone.utc
CY = ZoneInfo("Asia/Nicosia")
DAY = date(2026, 12, 12)


def encoded(raw, capture):
    body = json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode()
    return body, {**capture, "body_bytes": len(body), "body_sha256": sha256(body).hexdigest()}


def synthetic(day=DAY, hour=6, value=-0.1):
    # Independent window construction; no use of adapter's request generator.
    start = datetime(day.year, day.month, day.day, 18, tzinfo=CY).astimezone(UTC)
    tomorrow = day + timedelta(days=1)
    end = datetime(tomorrow.year, tomorrow.month, tomorrow.day, 9, tzinfo=CY).astimezone(UTC)
    run = datetime(day.year, day.month, day.day, hour, tzinfo=UTC)
    now = max(run + timedelta(hours=2), start - timedelta(hours=2))
    if now > start:
        now = start
    retrieved = now - timedelta(seconds=30)
    times = list(range(int(run.timestamp()), int(end.timestamp()), 3600))
    raw = json.loads(BODY)
    raw["hourly"] = {"time": times, "temperature_2m": [value if t >= start.timestamp() else -8 for t in times]}
    q = {"latitude":"34.924542", "longitude":"32.881496", "models":"ecmwf_ifs",
         "run":run.strftime("%Y-%m-%dT%H:%M"), "hourly":"temperature_2m", "timezone":"GMT",
         "timeformat":"unixtime", "temperature_unit":"celsius", "cell_selection":"land",
         "forecast_hours":str(len(times))}
    cap = {**CAPTURE, "url":"https://single-runs-api.open-meteo.com/v1/forecast?"+urlencode(q),
           "model_run_requested_utc":run.isoformat(), "request_started_at_utc":(retrieved-timedelta(seconds=2)).isoformat(),
           "headers_received_at_utc":(retrieved-timedelta(seconds=1)).isoformat(),
           "retrieved_at_utc":retrieved.isoformat(), "finished_at_utc":retrieved.isoformat(),
           "http_date":None}
    body, cap = encoded(raw, cap)
    return body, cap, now


class SingleRun(unittest.TestCase):
    def run_fresh(self, body=None, cap=None, now=None, day=DAY, age=900, model_age=43200):
        b,c,n = synthetic(day)
        return s.diagnose_fresh_single_run(b if body is None else body, c if cap is None else cap,
                 night_date=day, as_of=n if now is None else now,
                 max_capture_age_seconds=age, max_model_age_seconds=model_age)

    def reject(self, r, reason=None):
        self.assertEqual(r["status"], "STOP", r)
        self.assertIsNone(r["forecast_sample_min_c"])
        self.assertEqual(r["air_freezing_signal"], "UNKNOWN")
        self.safety(r)
        if reason is not None:
            self.assertEqual(r["reason"], reason)

    def safety(self, r):
        self.assertIs(r["publication_eligible"], False)
        self.assertIsNone(r["night_minimum_c"])
        self.assertEqual(r["frost_status"], "UNKNOWN")
        self.assertEqual(r["road_ice_status"], "UNKNOWN")
        self.assertEqual(r["source_approval"], "MISSING")

    def test_exact_archive(self):
        r = s.replay_accepted_history(BODY, CAPTURE)
        self.assertEqual(r["status"], "HISTORICAL_STRUCTURE_PASS")
        self.assertEqual(r["forecast_sample_min_c"], -2.7)
        self.assertEqual(r["sample_count"], 15)
        self.assertEqual(r["retrieved_at_utc"], CAPTURE["retrieved_at_utc"])
        self.assertEqual(r["run_requested_utc"], "2026-12-09T06:00:00+00:00")
        self.assertEqual(r["window_start_utc"], "2026-12-09T16:00:00+00:00")
        self.assertEqual(r["window_end_utc"], "2026-12-10T07:00:00+00:00")
        self.assertEqual(r["real_clock_diagnostic_reason"], "WINDOW_INVALID_OR_NOT_FUTURE")
        self.safety(r)

    def test_archive_cannot_be_fresh_even_with_forged_clock(self):
        self.reject(self.run_fresh(BODY,CAPTURE,datetime(2026,12,9,15,tzinfo=UTC),day=date(2026,12,9)),"HISTORICAL_BODY_NOT_ELIGIBLE")

    def test_archive_metadata_pinned(self):
        self.reject(s.replay_accepted_history(BODY,{**CAPTURE,"retrieved_at_utc":"2026-12-09T15:00:00+00:00"}),"HISTORICAL_ARCHIVE_MISMATCH")
        self.reject(s.replay_accepted_history(BODY+b" ",CAPTURE),"HISTORICAL_ARCHIVE_MISMATCH")

    def test_fresh_is_never_approved(self):
        r=self.run_fresh(); self.assertEqual(r["status"],"FRESH_STRUCTURE_CANDIDATE",r)
        self.assertEqual(r["forecast_sample_min_c"],-0.1); self.assertEqual(r["sample_count"],15)
        self.assertEqual(r["model_run_provenance"],"REQUEST_CONTRACT_ONLY_NOT_INDEPENDENTLY_VERIFIED")
        self.assertNotIn("synthetic_kernel_clock_for_arithmetic_only",r); self.safety(r)

    def test_zero_and_positive_not_road_clearance(self):
        for val,signal in [(0,"PRESENT_IN_SAMPLES"),(0.01,"NOT_SEEN_IN_SAMPLES")]:
            with self.subTest(val=val):
                b,c,n=synthetic(value=val); r=self.run_fresh(b,c,n)
                self.assertEqual(r["status"],"FRESH_STRUCTURE_CANDIDATE"); self.assertEqual(r["air_freezing_signal"],signal); self.safety(r)

    def test_dst_windows(self):
        for d,count in [(date(2026,3,28),14),(date(2026,10,24),16)]:
            with self.subTest(day=d):
                b,c,n=synthetic(d); r=self.run_fresh(b,c,n,day=d)
                self.assertEqual(r["status"],"FRESH_STRUCTURE_CANDIDATE",r); self.assertEqual(r["sample_count"],count)

    def test_request_mutations(self):
        b,c,n=synthetic(); url=c["url"]
        for altered in [url.replace("single-runs-api","api"),url.replace("https:","http:"),url.replace("/v1/forecast","/v2/forecast"),
            url.replace("ecmwf_ifs","best_match"),url.replace("34.924542","34.916"),url.replace("32.881496","32.823"),
            url+"&elevation=1735",url+"&start_date=2026-12-12",url+"&end_date=2026-12-13",url+"&apikey=x",
            url+"&models=ecmwf_ifs",url+"#x",url.replace("forecast_hours=25","forecast_hours=24"),url.replace("cell_selection=land","cell_selection=sea"),
            url.replace("06%3A00","05%3A00"),"\n"+url,url.replace("timeformat=unixtime","timeformat=iso8601")]:
            with self.subTest(url=altered): self.reject(self.run_fresh(b,{**c,"url":altered},n))

    def test_model_metadata(self):
        b,c,n=synthetic()
        for k,v in [("model_id_requested","gfs"),("model_run_requested_utc","2026-12-12T00:00:00+00:00"),("model_run_requested_utc","2026-12-12T08:00:00+02:00")]:
            with self.subTest(k=k,v=v): self.reject(self.run_fresh(b,{**c,k:v},n))

    def test_transport(self):
        b,c,n=synthetic()
        for k,v in [("status","FAILED"),("method","POST"),("connection_attempts",2),("get_invocations",True),("retries",False),
            ("redirects_followed",1),("http_status",400),("tls_connected",False),("body_complete",False),("credentials_used",True),
            ("source_production_eligible",True),("capture_basis","packet trace"),("tls_version","TLSv1"),("peer_certificate_sha256","x"),
            ("content_encoding","gzip"),("content_type","text/html"),("declared_content_length",1),("body_bytes",True),("body_sha256","0"*64)]:
            with self.subTest(k=k): self.reject(self.run_fresh(b,{**c,k:v},n))

    def test_actual_capture_clock(self):
        b,c,n=synthetic()
        for k,v in [("request_started_at_utc","2026-12-12T05:00:00+00:00"),("headers_received_at_utc",n.isoformat()),
                    ("retrieved_at_utc","2026-12-12T10:00:00"),("finished_at_utc",(n+timedelta(seconds=1)).isoformat())]:
            with self.subTest(k=k): self.reject(self.run_fresh(b,{**c,k:v},n))

    def test_freshness_caps(self):
        b,c,n=synthetic()
        self.reject(self.run_fresh(b,c,n,age=29),"CAPTURE_FRESHNESS_UNVERIFIED")
        self.reject(self.run_fresh(b,c,n,model_age=1),"MODEL_AGE_EXCEEDED")
        for age in [0,-1,True,901]: self.reject(self.run_fresh(b,c,n,age=age),"DIAGNOSTIC_FRESHNESS_POLICY_INVALID")
        for age in [0,-1,True,172801]: self.reject(self.run_fresh(b,c,n,model_age=age),"DIAGNOSTIC_FRESHNESS_POLICY_INVALID")

    def test_night_and_clock_guard(self):
        b,c,n=synthetic()
        for now in [datetime(2026,12,12,16,0,1,tzinfo=UTC),datetime(2026,12,13,0,tzinfo=UTC),n.replace(tzinfo=None),n.astimezone(CY)]:
            with self.subTest(now=now): self.reject(self.run_fresh(b,c,now))

    def test_response_site_drift(self):
        b,c,n=synthetic()
        for k,v in [("latitude",34.90335),("longitude",32.893403),("elevation",1736),("elevation",True),("elevation",None)]:
            with self.subTest(k=k):
                raw=json.loads(b); raw[k]=v; bb,cc=encoded(raw,c); self.reject(self.run_fresh(bb,cc,n),"RESPONSE_SITE_DRIFT_OR_INVALID")

    def test_schema_mutations(self):
        b,c,n=synthetic()
        for k,v in [("timezone","Asia/Nicosia"),("utc_offset_seconds",True),("timezone_abbreviation","EET"),("hourly_units",{"time":"unixtime","temperature_2m":"°F"}),("generationtime_ms",-1),("model_run_time","unverified"),("error",True)]:
            with self.subTest(k=k):
                raw=json.loads(b); raw[k]=v; bb,cc=encoded(raw,c); self.reject(self.run_fresh(bb,cc,n))

    def test_full_series(self):
        b,c,n=synthetic()
        for case in ("short","extra","duplicate","shift","bad_pre_window","bad_inside","bool","shape"):
            raw=json.loads(b); ts=raw["hourly"]["time"]; vs=raw["hourly"]["temperature_2m"]
            if case=="short": ts.pop();vs.pop()
            if case=="extra": ts.append(ts[-1]+3600);vs.append(1)
            if case=="duplicate": ts[11]=ts[10]
            if case=="shift": raw["hourly"]["time"]=[t+3600 for t in ts]
            if case=="bad_pre_window": vs[0]=None
            if case=="bad_inside": vs[-1]=99
            if case=="bool": vs[-1]=True
            if case=="shape": vs.pop()
            with self.subTest(case=case):
                bb,cc=encoded(raw,c); self.reject(self.run_fresh(bb,cc,n))

    def test_invalid_json(self):
        b,c,n=synthetic()
        for bb in [b'{"latitude":1,"latitude":2}',b'{"x":NaN}',b'\xff',b'[]',b'']:
            with self.subTest(body=bb): self.reject(self.run_fresh(bb,{**c,"body_sha256":sha256(bb).hexdigest(),"body_bytes":len(bb)},n))

    def test_expiry_is_earliest_bound(self):
        b,c,n=synthetic(); r=self.run_fresh(b,c,n,age=60)
        self.assertEqual(r["status"],"FRESH_STRUCTURE_CANDIDATE")
        self.assertEqual(r["diagnostic_valid_until_utc"],(n+timedelta(seconds=30)).isoformat())
        self.safety(r)

    def test_archive_missing_and_malformed(self):
        for b,c in [(None,None),(BODY,[]),(BODY,{"x":float("nan")})]: self.reject(s.replay_accepted_history(b,c))


if __name__ == "__main__": unittest.main()
