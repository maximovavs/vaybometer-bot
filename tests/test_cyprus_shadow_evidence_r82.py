"""R8.2 Golden Set. All generated records are synthetic, never source approval.

This name intentionally does not match the existing 136-test R5/R7.5 runner.
Run explicitly alongside the unchanged baseline suites; no mocks in integration.
"""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from tools.night_minimum_probe import shadow_evidence as s

UTC = timezone.utc
CY = ZoneInfo("Asia/Nicosia")
DAY = date(2026, 12, 12)
COORDS = (34.924542, 32.881496)
OTHER_COORDS = (34.9499, 32.8306)
R8_NEGATIVE_DAY = date(2026, 12, 9)


def time_grid(day=DAY, minutes=10):
    start = datetime(day.year, day.month, day.day, 18, tzinfo=CY).astimezone(UTC)
    following = day + timedelta(days=1)
    end = datetime(following.year, following.month, following.day, 9, tzinfo=CY).astimezone(UTC)
    step = timedelta(minutes=minutes)
    return [start + k * step for k in range((end-start)//step)]


def make_capture(body, url, t, **extra):
    return dict(url=url, method="GET", status="CAPTURED", http_status=200,
                request_started_at_utc=(t-timedelta(seconds=2)).isoformat(),
                headers_received_at_utc=(t-timedelta(seconds=1)).isoformat(),
                retrieved_at_utc=t.isoformat(), finished_at_utc=t.isoformat(),
                connection_attempts=1, get_invocations=1, retries=0, redirects_followed=0,
                credentials_used=False, tls_connected=True, tls_version="TLSv1.3",
                peer_certificate_sha256="1"*64, body_complete=True,
                content_encoding="identity", content_type="application/xml",
                declared_content_length=len(body), body_bytes=len(body), body_sha256=sha256(body).hexdigest(),
                capture_basis="http.client HTTP entity bytes, not packet trace",
                source_production_eligible=False, **extra)


def record(kind, body, cap, cls="SYNTHETIC", at=None):
    return s.Record(*s.make_record(kind, cls, body, cap,
                         recorded_at=at or cap["finished_at_utc"]))


def xml_at(t, value=1.0, prod=2.0, surface=None, coords=COORDS, unit="C", label=None,
           missing_air=False):
    label = label or t.astimezone(CY).strftime("%Y-%m-%d %H:%M (Local Time)")
    def measurement(name, val, unit):
        return (f"<observation><observation_name>{name}</observation_name>"
                f"<observation_value>{val}</observation_value><observation_unit>{unit}</observation_unit></observation>")
    def station(code, coords):
        return (f"<station><station_code>{code}</station_code><station_latitude>{coords[0]}</station_latitude>"
                f"<station_longitude>{coords[1]}</station_longitude></station>")
    def group(code, data):
        return f"<observations><station_code>{code}</station_code><date_time>{label}</date_time>{data}</observations>"
    air = "" if missing_air else measurement(s.AIR, value, unit)
    if surface is not None:
        air += measurement(s.SURFACE, surface, "Celcius")
    return ("<meteorology><stations>" + station("TROODOS", coords) + station("PRODROMOS", OTHER_COORDS)
            + "</stations>" + group("TROODOS", air) + group("PRODROMOS", measurement(s.AIR,prod,"C"))
            + "</meteorology>").encode()


def observation(t, value=1.0, *, cls="SYNTHETIC", delay=60, mutation=None, **kwargs):
    body=xml_at(t,value,**kwargs)
    if mutation:
        body=mutation(body)
    cap=make_capture(body,s.DOM_URL,t+timedelta(seconds=delay))
    return record("DOM_OBSERVATION",body,cap,cls)


def forecast(day=DAY, value=2.0, cls="SYNTHETIC", *, late=False, body_mutation=None):
    hours=time_grid(day,60)
    start,end=hours[0],hours[-1]+timedelta(hours=1)
    run=datetime(day.year,day.month,day.day,6,tzinfo=UTC)
    received=start+timedelta(seconds=1) if late else start-timedelta(hours=2,seconds=30)
    times=list(range(int(run.timestamp()),int(end.timestamp()),3600))
    raw=dict(latitude=34.90334,longitude=32.893402,elevation=1735.0,generationtime_ms=0.1,
             utc_offset_seconds=0,timezone="GMT",timezone_abbreviation="GMT",
             hourly_units={"time":"unixtime","temperature_2m":"°C"},
             hourly={"time":times,"temperature_2m":[value if t>=start.timestamp() else -8 for t in times]})
    if body_mutation:
        body_mutation(raw)
    body=json.dumps(raw,separators=(",",":"),ensure_ascii=False).encode()
    params={"latitude":"34.924542","longitude":"32.881496","models":"ecmwf_ifs",
            "run":run.strftime("%Y-%m-%dT%H:%M"),"hourly":"temperature_2m","timezone":"GMT",
            "timeformat":"unixtime","temperature_unit":"celsius","cell_selection":"land",
            "forecast_hours":str(len(times))}
    cap=make_capture(body,"https://single-runs-api.open-meteo.com/v1/forecast?"+urlencode(params),received,
                     model_id_requested="ecmwf_ifs",model_run_requested_utc=run.isoformat())
    cap["content_type"]="application/json"
    return record("SINGLE_RUN_FORECAST",body,cap,cls)


def review(**kwargs):
    v=s.ComparisonReview("TROODOS",COORDS,"ASIA_NICOSIA_EXPLICIT_REVIEW",
                         "synthetic:clock","synthetic:site",300,900,43200)
    return replace(v,**kwargs)


class Safety(unittest.TestCase):
    def safety(self,result):
        self.assertIs(result["publication_eligible"],False)
        self.assertEqual(result["source_approval"],"MISSING")
        self.assertIsNone(result["night_minimum_c"])
        self.assertEqual(result["frost_status"],"UNKNOWN")
        self.assertEqual(result["road_ice_status"],"UNKNOWN")

    def reject(self,result,reason=None):
        self.safety(result)
        self.assertEqual(result["status"],"STOP",result)
        self.assertIsNone(result["metrics"])
        if reason:
            self.assertEqual(result["reason"],reason,result)


class Core(Safety):
    def test_roundtrip_exact_raw_and_metadata(self):
        b=b"\xef\xbb\xbf<meteorology/>\r\n"
        t=time_grid()[0]
        cap=make_capture(b,s.DOM_URL,t)
        rec=record("DOM_OBSERVATION",b,cap,"SHADOW_CAPTURE")
        meta,raw=s.checked_record(rec)
        self.assertEqual(raw,b);self.assertEqual(meta["capture"],cap)
        self.assertEqual(meta["body_sha256"],sha256(b).hexdigest())
        self.assertEqual(meta["evidence_class"],"SHADOW_CAPTURE")
        self.assertEqual(rec.record_sha256,sha256(rec.payload).hexdigest())

    def test_append_only_store_idempotence_and_conflict(self):
        rec=observation(time_grid()[0])
        with tempfile.TemporaryDirectory() as d:
            p=s.store_record(d,rec)
            self.assertEqual(s.store_record(d,rec),p)
            self.assertEqual(s.load_record(d,rec.record_sha256),rec)
            self.assertEqual(len(list(Path(d).iterdir())),1)
            p.write_bytes(b"corrupt")
            with self.assertRaises(s.EvidenceError):s.store_record(d,rec)
            with self.assertRaises(s.EvidenceError):s.load_record(d,rec.record_sha256)
            self.assertEqual(p.read_bytes(),b"corrupt")

    def test_storage_symlink_and_path_reject(self):
        rec=observation(time_grid()[0])
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"foreign";p.write_bytes(rec.payload)
            (Path(d)/(rec.record_sha256+".json")).symlink_to(p)
            with self.assertRaises(s.EvidenceError):s.store_record(d,rec)
            with self.assertRaises(s.EvidenceError):s.load_record(d,rec.record_sha256)
            with self.assertRaises(s.EvidenceError):s.load_record(d,"../foreign")

    def test_tamper_outer_or_inner(self):
        rec=observation(time_grid()[0])
        with self.assertRaises(s.EvidenceError):s.checked_record(replace(rec,payload=rec.payload+b" "))
        v=json.loads(rec.payload);v["body_sha256"]="0"*64
        raw=s.canonical(v)
        with self.assertRaises(s.EvidenceError):s.checked_record(s.Record(sha256(raw).hexdigest(),raw))

    def test_invalid_capture_metadata(self):
        rec=observation(time_grid()[0]);v,b=s.checked_record(rec);cap=v["capture"]
        for change in ({"body_sha256":"0"*64},{"body_bytes":True},{"credentials_used":True},
                       {"source_production_eligible":True},{"api_key":"never-store"},
                       {"url":s.DOM_URL+"?apikey=secret"},{"url":"https://wrong.example/foo"},
                       {"retrieved_at_utc":"2026-12-13T23:59:59+00:00"}):
            with self.subTest(change=change),self.assertRaises((s.EvidenceError,ValueError)):
                record("DOM_OBSERVATION",b,{**cap,**change})

    def test_class_and_kind_validation(self):
        v,b=s.checked_record(observation(time_grid()[0]))
        with self.assertRaises(s.EvidenceError):record("DOM_OBSERVATION",b,v["capture"],"APPROVED")
        with self.assertRaises(s.EvidenceError):record("SINGLE_RUN_FORECAST",b,v["capture"])

    def test_duplicate_json_and_nonfinite(self):
        for raw in (b'{"a":1,"a":2}',b'{"a":NaN}'):
            with self.assertRaises(s.EvidenceError):s.parse_json(raw)

    def test_dst_window_sizes(self):
        for day,n in ((DAY,90),(date(2026,3,28),84),(date(2026,10,24),96)):
            with self.subTest(day=day):
                self.assertEqual(len(s.grid(*s.night_window(day),10)),n)
                self.assertEqual(len(s.grid(*s.night_window(day),60)),n//6)

    def test_dst_ambiguous_gap_and_naive_rejected(self):
        for label in ("2026-10-25 03:10 (Local Time)","2026-03-29 03:10 (Local Time)","2026-12-12 03:10"):
            with self.subTest(label=label),self.assertRaises(s.EvidenceError):s.resolve_local_label(label)
        self.assertEqual(s.resolve_local_label("2026-12-09 20:00 (Local Time)"),datetime(2026,12,9,18,tzinfo=UTC))
        with self.assertRaises(s.EvidenceError):s.utc(datetime(2026,12,9,18))

    def test_archive_negative_1_of_90(self):
        # R8.1 exact observation under explicit Asia/Nicosia hypothesis.
        t=datetime(2026,12,9,18,tzinfo=UTC)
        c=s.coverage_summary([(t,-1.2)],R8_NEGATIVE_DAY)
        self.assertEqual((c["observed_10min"],c["observed_hourly"],c["missing_10min"]),(1,1,89))
        self.assertFalse(c["complete"])

    def test_archive_best_34_of_90_not_qualified(self):
        # Synthetic mask with observed R8.1 best coverage count, not real timestamps.
        c=s.coverage_summary([(t,1.) for t in time_grid()[:34]],DAY)
        self.assertEqual(c["observed_10min"],34);self.assertFalse(c["complete"])

    def test_coverage_exact_missing_duplicate_conflict_offgrid(self):
        samples=[(t,1.) for t in time_grid()]
        c=s.coverage_summary(samples,DAY);self.assertTrue(c["complete"])
        self.assertFalse(s.coverage_summary(samples[:-1],DAY)["complete"])
        c=s.coverage_summary(samples+[samples[0]],DAY)
        self.assertTrue(c["complete"]);self.assertEqual(c["duplicates"],1)
        c=s.coverage_summary(samples+[(samples[0][0],-1.)],DAY)
        self.assertFalse(c["complete"]);self.assertEqual(c["conflicts"],1)
        c=s.coverage_summary(samples+[(samples[0][0]+timedelta(minutes=1),1.)],DAY)
        self.assertFalse(c["complete"]);self.assertEqual(c["off_grid"],1)

    def test_half_open_window_and_invalid_value(self):
        samples=[(t,1.) for t in time_grid()];start,end=s.night_window(DAY)
        c=s.coverage_summary(samples+[(start-timedelta(minutes=10),-30),(end,-30)],DAY)
        self.assertTrue(c["complete"]);self.assertEqual(min(c["values"].values()),1.)
        for v in (True,float("nan"),float("inf"),-99):
            with self.subTest(value=v),self.assertRaises(s.EvidenceError):s.coverage_summary([(start,v)],DAY)

    def test_historical_and_late_forecast_rejected_without_metrics(self):
        self.reject(s.evaluate_night(forecast(cls="HISTORICAL"),[],station="TROODOS",day=DAY,review=review()),
                    "HISTORICAL_NOT_POINT_IN_TIME")
        self.reject(s.evaluate_night(forecast(late=True),[],station="TROODOS",day=DAY,review=review()),
                    "FORECAST_NOT_AVAILABLE_BEFORE_NIGHT")

    def test_real_shadow_cannot_self_approve(self):
        self.reject(s.evaluate_night(forecast(cls="SHADOW_CAPTURE"),[],station="TROODOS",day=DAY,review=review()),
                    "INDEPENDENT_TIME_SITE_REVIEW_NOT_IMPLEMENTED")

    def test_prodromos_forecast_not_in_r75_contract(self):
        self.reject(s.evaluate_night(forecast(),[],station="PRODROMOS",day=DAY,review=review(station="PRODROMOS")),
                    "FORECAST_SITE_CONTRACT_MISSING")

    def test_review_validation(self):
        for changes in ({"time_basis":"UNKNOWN"},{"site_review_ref":""},{"site_review_ref":"real:fake"},
                        {"max_observation_lag_seconds":1801},{"max_capture_age_seconds":True},
                        {"max_model_age_seconds":172801},{"station_coordinates":(999,32.8)}):
            with self.subTest(changes=changes):
                self.reject(s.evaluate_night(forecast(),[],station="TROODOS",day=DAY,review=review(**changes)))


class Integration(Safety):
    """Runs against actual pinned R5/R7.5 code, no dependency doubles."""
    def run_night(self, observations=None, *, f=None, day=DAY, r=None):
        if observations is None:observations=[observation(t) for t in time_grid(day)]
        return s.evaluate_night(f or forecast(day),observations,station="TROODOS",day=day,review=r or review())

    def test_real_dom_records_both_stations_unqualified(self):
        rec=observation(time_grid()[0],value=-2.2,prod=3.0,surface=-3.0,cls="SHADOW_CAPTURE")
        x=s.dom_values(rec,"TROODOS");y=s.dom_values(rec,"PRODROMOS")
        self.assertEqual((x["air_c"],x["surface_5cm_c"],y["air_c"]),(-2.2,-3.0,3.0))
        self.assertIsNone(x["source_time_utc"]);self.assertEqual(x["qc_status"],"PRELIMINARY")
        self.assertEqual(x["coordinates"],COORDS);self.assertEqual(y["coordinates"],OTHER_COORDS)
        self.assertEqual(x["evidence_class"],"SHADOW_CAPTURE")

    def test_complete_comparison_and_exact_hourly_metrics(self):
        obs=[observation(t,1.0) for t in time_grid()]
        r=self.run_night(obs);self.safety(r)
        self.assertEqual(r["status"],"SYNTHETIC_DIAGNOSTIC_COMPARISON",r)
        self.assertEqual(r["coverage"]["observed_10min"],90)
        self.assertEqual(r["metrics"]["hourly_pairs"],15)
        self.assertEqual(r["metrics"]["mae_c"],1.0)
        self.assertEqual(r["metrics"]["bias_forecast_minus_observation_c"],1.0)
        self.assertEqual(r["metrics"]["hourly_min_error_c"],1.0)
        self.assertFalse(r["metrics"]["missed_10min_air_freezing"])
        self.assertEqual(len(r["observation_record_sha256"]),90)

    def test_missed_freezing_signals_different_cadence(self):
        obs=[observation(t,-1.0 if i==1 else 1.0) for i,t in enumerate(time_grid())]
        r=self.run_night(obs);self.safety(r)
        self.assertEqual(r["status"],"SYNTHETIC_DIAGNOSTIC_COMPARISON",r)
        self.assertFalse(r["metrics"]["missed_hourly_air_freezing"])
        self.assertTrue(r["metrics"]["missed_10min_air_freezing"])
        self.assertEqual(r["metrics"]["observation_10min_sample_min_c"],-1.0)
        obs=[observation(t,-1.0 if i==0 else 1.0) for i,t in enumerate(time_grid())]
        r=self.run_night(obs);self.safety(r)
        self.assertTrue(r["metrics"]["missed_hourly_air_freezing"])

    def test_incomplete_1_of_90_and_89_of_90(self):
        for count in (1,89):
            r=self.run_night([observation(t,-1.2) for t in time_grid()[:count]])
            self.reject(r,"OBSERVATION_WINDOW_INCOMPLETE_OR_CONFLICT")
            self.assertEqual(r["coverage"]["observed_10min"],count)

    def test_exact_duplicate_allowed_conflicting_duplicate_blocked(self):
        obs=[observation(t) for t in time_grid()]
        r=self.run_night(obs+[obs[0]]);self.safety(r)
        self.assertEqual(r["status"],"SYNTHETIC_DIAGNOSTIC_COMPARISON",r)
        self.assertEqual(r["coverage"]["duplicates"],1)
        self.reject(self.run_night(obs+[observation(time_grid()[0],-1.0)]),
                    "OBSERVATION_WINDOW_INCOMPLETE_OR_CONFLICT")

    def test_stale_future_and_mixed_records(self):
        first=time_grid()[0]
        for rec,reason in ((observation(first,delay=301),"OBSERVATION_WINDOW_INCOMPLETE_OR_CONFLICT"),
                           (observation(first,delay=-1),"OBSERVATION_FROM_FUTURE"),
                           (observation(first,cls="SHADOW_CAPTURE"),"MIXED_EVIDENCE_CLASSES")):
            with self.subTest(reason=reason):self.reject(self.run_night([rec]),reason)

    def test_dom_coordinate_unit_and_schema_mutations(self):
        first=time_grid()[0]
        self.reject(self.run_night([observation(first,coords=(34.9,32.8))]),"STATION_COORDINATES_DRIFT")
        self.reject(self.run_night([observation(first,unit="F")]),"DOM_PARAMETER_UNQUALIFIED")
        self.reject(self.run_night([observation(first,mutation=lambda b:b'<!DOCTYPE meteorology>'+b)]))
        self.reject(self.run_night([observation(first,mutation=lambda b:b.replace(b'<meteorology>',b'<wrong>'))]))

    def test_missing_air_and_offgrid_not_filled(self):
        r=self.run_night([observation(time_grid()[0],missing_air=True)])
        self.reject(r,"OBSERVATION_WINDOW_INCOMPLETE_OR_CONFLICT")
        self.assertEqual(r["coverage"]["no_air_records"],1)
        r=self.run_night([observation(time_grid()[0]+timedelta(minutes=1))])
        self.reject(r,"OBSERVATION_WINDOW_INCOMPLETE_OR_CONFLICT")
        self.assertEqual(r["coverage"]["off_grid"],1)

    def test_r75_forecast_contract_not_bypassed(self):
        f=forecast(body_mutation=lambda raw:raw["hourly"]["time"].pop())
        self.reject(self.run_night([],f=f),"R75_FORECAST_REJECTED")

    def test_spring_dst_complete_fall_fold_unresolved(self):
        spring=date(2026,3,28);fall=date(2026,10,24)
        r=self.run_night(day=spring);self.safety(r)
        self.assertEqual(r["status"],"SYNTHETIC_DIAGNOSTIC_COMPARISON",r)
        self.assertEqual(r["metrics"]["hourly_pairs"],14)
        self.reject(self.run_night(day=fall),"DOM_DST_UNRESOLVED")

    def test_existing_r74_capture_never_promoted(self):
        from tools.night_minimum_probe import single_run
        root=Path(__file__).parent/"fixtures"
        body=(root/"night_minimum_single_run_r74_r2.json").read_bytes()
        cap=json.loads((root/"night_minimum_single_run_r74_r2_capture.json").read_bytes())
        actual=single_run.replay_accepted_history(body,cap)
        self.assertEqual(actual["status"],"HISTORICAL_STRUCTURE_PASS",actual)
        self.assertEqual(actual["forecast_sample_min_c"],-2.7)
        rec=record("SINGLE_RUN_FORECAST",body,cap,"HISTORICAL")
        self.reject(self.run_night([],f=rec,day=R8_NEGATIVE_DAY),"HISTORICAL_NOT_POINT_IN_TIME")
        # Relabeling does not turn a late capture into a point-in-time forecast.
        rec=record("SINGLE_RUN_FORECAST",body,cap,"SYNTHETIC")
        self.reject(self.run_night([],f=rec,day=R8_NEGATIVE_DAY),"FORECAST_NOT_AVAILABLE_BEFORE_NIGHT")


if __name__ == "__main__":
    unittest.main()
