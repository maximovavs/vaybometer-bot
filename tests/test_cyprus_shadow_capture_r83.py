"""R8.3 offline transport and bounded-pilot tests. No real sockets or calls."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import http.client
import json
from pathlib import Path
import signal
import socket
import ssl
import tempfile
import unittest
from unittest.mock import Mock, patch

from tools.night_minimum_probe import shadow_capture as c, shadow_evidence as e, single_run
from test_cyprus_shadow_evidence_r82 import xml_at, forecast, make_capture, DAY


class Clock:
    def __init__(self, value):
        self.value = value
    def __call__(self):
        return self.value


class FakeTransport:
    def __init__(self):
        self.calls = []
        self.change = None
    def capture(self, plan, spec, clock, earliest, latest):
        t = clock()
        self.calls.append(spec)
        if spec.kind == "DOM_OBSERVATION":
            body = xml_at(t - timedelta(minutes=3))
            cap = make_capture(body, spec.url, t+timedelta(seconds=2))
        else:
            _, body = e.checked_record(forecast(plan.day))
            cap = make_capture(body, spec.url, t+timedelta(seconds=2),
                model_id_requested=single_run.MODEL, model_run_requested_utc=plan.run.isoformat())
            cap["content_type"] = "application/json"
        clock.value = t+timedelta(seconds=2)
        if self.change:
            return self.change(body, cap, clock)
        return body, cap


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "pilot"
        self.plan = c.Plan(DAY, 2, 1)
        self.start, self.end = self.plan.window
        self.clock = Clock(self.start-timedelta(hours=2)+timedelta(minutes=1))
        self.transport = FakeTransport()
        self.session = c.Session(self.root, self.plan, transport=self.transport, clock=self.clock)
    def safety(self, result):
        self.assertIs(result["publication_eligible"], False)
        self.assertEqual(result["source_approval"], "MISSING")
        self.assertEqual(result["frost_status"], "UNKNOWN")
        self.assertEqual(result["road_ice_status"], "UNKNOWN")
        self.assertIsNone(result["night_minimum_c"])
    def observe(self, slot=None):
        slot = slot or self.start
        self.clock.value = slot+timedelta(minutes=3)
        return self.session.observe(slot)
    def test_plan_bounds_and_dst(self):
        for day, expected in ((DAY,90),(date(2027,3,27),84),(date(2027,10,30),96)):
            with self.subTest(day=day):
                plan=c.Plan(day,expected,1)
                self.assertEqual(len(e.grid(*plan.window,10)),expected)
                with self.assertRaises(c.CaptureError): c.Plan(day,expected+1,1)
        for obs,fc in ((-1,1),(True,1),(0,0),(2,2),(2,True)):
            with self.subTest(budget=(obs,fc)), self.assertRaises(c.CaptureError): c.Plan(DAY,obs,fc)
    def test_init_has_no_network_and_stays_synthetic(self):
        self.assertEqual(self.transport.calls,[])
        plan=json.loads((self.root/"plan.json").read_bytes())
        self.assertEqual(plan["evidence_class"],"SYNTHETIC")
        self.assertFalse(plan["publication_eligible"])
    def test_forecast_contract_raw_bytes_and_metadata(self):
        result=self.session.forecast(); self.safety(result)
        self.assertEqual(result["evidence_class"],"SYNTHETIC")
        value,body=e.checked_record(e.load_record(self.root,result["record_sha256"]))
        _,original=e.checked_record(forecast(DAY))
        self.assertEqual(body,original)
        self.assertEqual(value["body_sha256"],sha256(original).hexdigest())
        self.assertEqual(value["capture"]["model_run_requested_utc"],self.plan.run.isoformat())
        self.assertEqual(value["capture"]["url"],self.plan.forecast_url)
        self.assertIn("latitude=34.924542&longitude=32.881496&models=ecmwf_ifs", self.plan.forecast_url)
        self.assertEqual(len(self.transport.calls),1)
    def test_both_stations_raw_time_no_inference(self):
        result=self.observe(); self.safety(result)
        self.assertEqual(set(result["stations"]),e.STATIONS)
        self.assertEqual(result["time_basis"],"UNVERIFIED")
        for item in result["stations"].values():
            self.assertIsNone(item["source_time_utc"])
            self.assertTrue(item["air_present"])
            self.assertEqual(item["qc_status"],"PRELIMINARY")
        self.assertEqual(len(self.transport.calls),1)
    def test_separate_budgets_and_no_retry(self):
        self.session.forecast()
        with self.assertRaisesRegex(c.CaptureError,"SLOT_ALREADY_ATTEMPTED"): self.session.forecast()
        self.observe()
        with self.assertRaisesRegex(c.CaptureError,"SLOT_ALREADY_ATTEMPTED"): self.session.observe(self.start)
        self.observe(self.start+timedelta(minutes=10))
        with self.assertRaisesRegex(c.CaptureError,"REQUEST_BUDGET_EXHAUSTED"): self.observe(self.start+timedelta(minutes=20))
        self.assertEqual(len(self.transport.calls),3)
    def test_late_early_and_invalid_observation_slots(self):
        for dt in (timedelta(minutes=-1),timedelta(minutes=1),timedelta(minutes=9),timedelta(hours=1)):
            self.clock.value=self.start+dt
            with self.assertRaisesRegex(c.CaptureError,"OBSERVATION_SLOT_MISSED"): self.session.observe(self.start)
        with self.assertRaisesRegex(c.CaptureError,"OBSERVATION_SLOT_INVALID"): self.session.observe(self.end)
        with self.assertRaisesRegex(c.CaptureError,"OBSERVATION_SLOT_INVALID"): self.session.observe(self.start+timedelta(minutes=1))
        self.assertEqual(self.transport.calls,[])
    def test_forecast_cannot_be_requested_after_cutoff(self):
        for delta in (timedelta(hours=-3),timedelta(hours=-1),timedelta(0),timedelta(hours=1)):
            self.clock.value=self.start+delta
            with self.assertRaisesRegex(c.CaptureError,"FORECAST_SLOT_MISSED"): self.session.forecast()
        self.assertEqual(self.transport.calls,[])
    def test_historical_late_capture_saved_but_rejected(self):
        def delay(body,cap,clock):
            clock.value=self.start+timedelta(seconds=1)
            cap["finished_at_utc"]=clock.value.isoformat()
            return body,cap
        self.transport.change=delay
        with self.assertRaisesRegex(c.CaptureError,"CAPTURE_AFTER_CUTOFF"): self.session.forecast()
        self.assertTrue((self.root/"STOP.json").exists())
        self.assertEqual(len(list(self.root.glob("[0-9a-f]"*64+".json"))),1)
        with self.assertRaisesRegex(c.CaptureError,"SESSION_STOPPED"): self.observe()
        self.assertEqual(len(self.transport.calls),1)
    def test_malformed_xml_raw_preserved_stop(self):
        def malformed(body,cap,clock):
            body=b"<not-a-reviewed-layout/>"
            cap.update(body_bytes=len(body),body_sha256=e.digest(body),declared_content_length=len(body))
            return body,cap
        self.transport.change=malformed
        with self.assertRaises(c.CaptureError): self.observe()
        records=list(self.root.glob("[0-9a-f]"*64+".json"))
        self.assertEqual(len(records),1)
        self.assertEqual(e.checked_record(e.load_record(self.root,records[0].stem))[1],b"<not-a-reviewed-layout/>")
        self.assertTrue((self.root/"STOP.json").exists())
    def test_missing_station_not_replaced(self):
        def missing(body,cap,clock):
            import re
            body=re.sub(rb"<observations><station_code>PRODROMOS</station_code>.*?</observations>",b"",body)
            cap.update(body_bytes=len(body),body_sha256=e.digest(body),declared_content_length=len(body))
            return body,cap
        self.transport.change=missing
        result=self.observe(); self.safety(result)
        self.assertIsNone(result["stations"]["PRODROMOS"])
    def test_ambiguous_dst_label_not_resolved(self):
        def ambiguous(body,cap,clock):
            body=xml_at(self.start,label="2026-10-25 03:10 (Local Time)")
            cap.update(body_bytes=len(body),body_sha256=e.digest(body),declared_content_length=len(body))
            return body,cap
        self.transport.change=ambiguous
        result=self.observe(); self.safety(result)
        self.assertIsNone(result["stations"]["TROODOS"]["source_time_utc"])
        self.assertIn("03:10",result["stations"]["TROODOS"]["source_time_text"])
    def test_capture_time_reversal_blocks(self):
        def reverse(body,cap,clock):
            cap["request_started_at_utc"]=(clock.value+timedelta(seconds=5)).isoformat()
            return body,cap
        self.transport.change=reverse
        with self.assertRaisesRegex(c.CaptureError,"CAPTURE_CLOCK_INVALID"): self.observe()
        self.assertTrue((self.root/"STOP.json").exists())
    def test_hash_tamper_blocks_and_no_record(self):
        def tamper(body,cap,clock): return body+b"x",cap
        self.transport.change=tamper
        with self.assertRaises(c.CaptureError): self.observe()
        self.assertEqual(list(self.root.glob("[0-9a-f]"*64+".json")),[])
    def test_wrong_grid_forecast_rejected(self):
        def wrong(body,cap,clock):
            raw=json.loads(body);raw["latitude"]=35
            body=json.dumps(raw).encode()
            cap.update(body_bytes=len(body),body_sha256=e.digest(body),declared_content_length=len(body))
            return body,cap
        self.transport.change=wrong
        with self.assertRaisesRegex(c.CaptureError,"R75_FORECAST_REJECTED"): self.session.forecast()
    def test_storage_budget_preflight(self):
        with patch.object(c,"STORAGE_LIMIT",100):
            with self.assertRaisesRegex(c.CaptureError,"STORAGE_BUDGET_EXHAUSTED"): self.observe()
        self.assertEqual(self.transport.calls,[])
    def test_disk_space_preflight(self):
        with patch.object(c.shutil,"disk_usage",return_value=type("D",(),{"free":0})()):
            with self.assertRaisesRegex(c.CaptureError,"STORAGE_BUDGET_EXHAUSTED"): self.observe()
        self.assertEqual(self.transport.calls,[])
    def test_terminal_failure_no_retry_even_new_slot(self):
        def failed(*_): raise c.CaptureError("HTTP_STATUS_429")
        self.transport.change=failed
        with self.assertRaisesRegex(c.CaptureError,"HTTP_STATUS_429"): self.observe()
        self.assertTrue((self.root/"STOP.json").exists())
        with self.assertRaisesRegex(c.CaptureError,"SESSION_STOPPED"): self.observe(self.start+timedelta(minutes=10))
        self.assertEqual(len(self.transport.calls),1)
    def test_zero_forecast_budget_no_provider(self):
        plan=c.Plan(DAY,1,0)
        session=c.Session(self.root.parent/"obs-only",plan,transport=self.transport,clock=self.clock)
        with self.assertRaisesRegex(c.CaptureError,"REQUEST_BUDGET_EXHAUSTED"): session.forecast()
        self.assertEqual(self.transport.calls,[])
    def test_marker_write_failure_stops_before_transport(self):
        original=c._write_once
        def fail(path,data):
            if path.name.endswith(".attempt.json"): raise OSError("disk write failed")
            return original(path,data)
        with patch.object(c,"_write_once",side_effect=fail):
            with self.assertRaisesRegex(c.CaptureError,"CAPTURE_OR_STORE_REJECTED"): self.observe()
        self.assertEqual(self.transport.calls,[])
        with self.assertRaisesRegex(c.CaptureError,"SESSION_STOPPED"): self.observe(self.start+timedelta(minutes=10))
    def test_record_store_failure_stops_after_one_attempt(self):
        with patch.object(e,"store_record",side_effect=OSError("disk write failed")):
            with self.assertRaisesRegex(c.CaptureError,"CAPTURE_OR_STORE_REJECTED"): self.observe()
        self.assertEqual(len(self.transport.calls),1)
        self.assertEqual(len(list(self.root.glob("*.attempt.json"))),1)
        with self.assertRaisesRegex(c.CaptureError,"SESSION_STOPPED"): self.observe()
        self.assertEqual(len(self.transport.calls),1)
    def test_slot_expires_after_marker_no_get(self):
        original=c._write_once
        def delay(path,data):
            original(path,data)
            if path.name.endswith(".attempt.json"): self.clock.value=self.start+timedelta(minutes=9)
        with patch.object(c,"_write_once",side_effect=delay):
            with self.assertRaisesRegex(c.CaptureError,"REQUEST_WINDOW_MISSED"): self.observe()
        self.assertEqual(self.transport.calls,[])
        self.assertEqual(len(list(self.root.glob("*.attempt.json"))),1)
    def test_existing_directory_no_resume(self):
        with self.assertRaises(FileExistsError): c.Session(self.root,self.plan,transport=self.transport,clock=self.clock)
    def test_live_requires_separate_noncommercial_ack(self):
        for ack,nc in (("",True),(c.LIVE_ACK,False),(c.LIVE_ACK,1)):
            with self.assertRaisesRegex(c.CaptureError,"LIVE_NOT_ACKNOWLEDGED"):
                c.Session.live(self.root.parent/"live",self.plan,acknowledgement=ack,noncommercial_research=nc)
        self.assertFalse((self.root.parent/"live").exists())
    def test_live_constructor_never_calls_transport(self):
        with patch.object(c._HTTPS,"capture",side_effect=AssertionError("unexpected")) as transport:
            session=c.Session.live(self.root.parent/"live",self.plan,acknowledgement=c.LIVE_ACK,noncommercial_research=True)
            transport.assert_not_called()
            self.assertEqual(json.loads((self.root.parent/"live"/"plan.json").read_text())["evidence_class"],"SHADOW_CAPTURE")


class Response:
    def __init__(self,body=b"<xml/>",status=200,headers=None):
        self.body=body;self.status=status;self.read_sizes=[]
        self.headers=headers if headers is not None else [("Content-Type","application/xml"),("Content-Length",str(len(body)))]
    def getheaders(self):return self.headers
    def __enter__(self):return self
    def __exit__(self,*_):return False
    def read(self,size):self.read_sizes.append(size);return self.body[:size]


class Socket:
    def version(self):return "TLSv1.3"
    def getpeercert(self,*,binary_form):return b"mock-cert"


class Connection:
    def __init__(self,response):self.response=response;self.sock=Socket();self.gets=[];self.connected=0;self.closed=0
    def connect(self):self.connected+=1
    def request(self,*args,**kwargs):self.gets.append((args,kwargs))
    def getresponse(self):return self.response
    def close(self):self.closed+=1


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.plan=c.Plan(DAY,1,1);self.start,self.end=self.plan.window
        self.clock=Clock(self.start+timedelta(minutes=3));self.spec=c.request_for(self.plan,"DOM_OBSERVATION")
        self.earliest=self.start+timedelta(minutes=2);self.latest=self.start+timedelta(minutes=9)
    def call(self,response,reason=None,modify=None,spec=None):
        conn=Connection(response)
        if modify:modify(conn)
        with patch.object(c.http.client,"HTTPSConnection",return_value=conn) as factory:
            if reason:
                with self.assertRaisesRegex(c.CaptureError,reason): c._HTTPS().capture(self.plan,spec or self.spec,self.clock,self.earliest,self.latest)
                result=None
            else:result=c._HTTPS().capture(self.plan,spec or self.spec,self.clock,self.earliest,self.latest)
        return conn,factory,result
    def test_fixed_tls_get_identity_and_hash(self):
        response=Response();conn,factory,result=self.call(response)
        body,meta=result
        self.assertEqual(body,response.body);self.assertEqual(meta["body_sha256"],sha256(body).hexdigest())
        self.assertEqual(meta["peer_certificate_sha256"],sha256(b"mock-cert").hexdigest())
        self.assertEqual(conn.gets[0][0],("GET","/AWS/OpenData/CyDoM.xml"))
        headers=conn.gets[0][1]["headers"];self.assertNotIn("Authorization",headers);self.assertEqual(headers["Accept-Encoding"],"identity")
        self.assertEqual(factory.call_args.args,("dom.org.cy",));kw=factory.call_args.kwargs
        self.assertEqual(kw["port"],443);self.assertEqual(kw["timeout"],12)
        self.assertTrue(kw["context"].check_hostname);self.assertEqual(kw["context"].verify_mode,ssl.CERT_REQUIRED)
        self.assertEqual(kw["context"].minimum_version,ssl.TLSVersion.TLSv1_2)
        self.assertEqual(response.read_sizes,[c.DOM_LIMIT+1]);self.assertEqual((conn.connected,conn.closed,len(conn.gets)),(1,1,1))
        self.assertIs(conn._create_connection,c._connect_one)
    def test_wrong_url_rejected_before_connection(self):
        conn,factory,_=self.call(Response(),"REQUEST_CONTRACT_MISMATCH",spec=replace(self.spec,url="https://evil.invalid/"))
        factory.assert_not_called();self.assertEqual(conn.gets,[])
    def test_status_errors_no_redirect_or_retry(self):
        for status in (301,302,401,403,429,500):
            with self.subTest(status=status):
                response=Response(status=status);conn,_,_=self.call(response,f"HTTP_STATUS_{status}")
                self.assertEqual(len(conn.gets),1);self.assertEqual(response.read_sizes,[]);self.assertEqual(conn.closed,1)
    def test_bad_content_type_encoding_and_auth(self):
        for headers,reason in [([("Content-Type","text/html")],"CONTENT_TYPE_BLOCKED"),([("Content-Type","text/xml"),("Content-Encoding","gzip")],"ENCODING_BLOCKED"),([("WWW-Authenticate","x")],"AUTH_CHALLENGE_BLOCKED")]:
            with self.subTest(reason=reason):
                r=Response(headers=headers);self.call(r,reason);self.assertEqual(r.read_sizes,[])
    def test_declared_size_and_short_body(self):
        for size,reason in ((str(c.DOM_LIMIT+1),"BODY_LIMIT"),("7","INCOMPLETE_BODY"),("-1","LENGTH_INVALID"),("0","BODY_LIMIT")):
            with self.subTest(size=size): self.call(Response(headers=[("Content-Type","text/xml"),("Content-Length",size)]),reason)
    def test_actual_size_bounded_without_content_length(self):
        self.call(Response(body=b"a"*(c.DOM_LIMIT+1),headers=[("Content-Type","text/xml")]),"BODY_LIMIT")
    def test_duplicate_and_ambiguous_framing(self):
        self.call(Response(headers=[("Content-Type","text/xml"),("Content-Length","6"),("content-length","6")]),"AMBIGUOUS_HTTP_HEADER")
        self.call(Response(headers=[("Content-Type","text/xml"),("Content-Length","6"),("Transfer-Encoding","chunked")]),"FRAMING_BLOCKED")
    def test_chunked_and_close_delimited_preserve_bytes(self):
        for extra in ([],[("Transfer-Encoding","chunked")]):
            _,_,result=self.call(Response(headers=[("Content-Type","text/xml")]+extra));self.assertEqual(result[0],b"<xml/>");self.assertIsNone(result[1]["declared_content_length"])
    def test_tls_missing_cert_and_no_get(self):
        conn,_,_=self.call(Response(),"TLS_EVIDENCE_MISSING",modify=lambda conn:setattr(conn.sock,"getpeercert",lambda **_:b""))
        self.assertEqual(conn.gets,[]);self.assertEqual(conn.closed,1)
    def test_timeout_no_retry(self):
        def fail(conn):
            def timeout():raise TimeoutError()
            conn.getresponse=timeout
        conn,_,_=self.call(Response(),"TRANSPORT_FAILED",modify=fail);self.assertEqual(len(conn.gets),1);self.assertEqual(conn.closed,1)
    def test_existing_alarm_blocks_before_connection(self):
        with patch.object(c.signal,"getitimer",return_value=(5.0,0.0)):
            _,factory,_=self.call(Response(),"DEADLINE_ALREADY_ACTIVE");factory.assert_not_called()
    def test_forecast_endpoint_and_separate_limit(self):
        spec=c.request_for(self.plan,"SINGLE_RUN_FORECAST")
        self.earliest=self.start-timedelta(hours=2); self.latest=self.start-timedelta(hours=1)
        self.clock.value=self.earliest+timedelta(minutes=1)
        body=b'{"mock":true}'
        response=Response(body=body,headers=[("Content-Type","application/json")])
        conn,factory,result=self.call(response,spec=spec)
        self.assertEqual(factory.call_args.args,("single-runs-api.open-meteo.com",))
        self.assertEqual(conn.gets[0][0],("GET",spec.url.split(".com",1)[1]))
        self.assertEqual(response.read_sizes,[c.FORECAST_LIMIT+1])
        self.assertEqual(result[1]["model_id_requested"],"ecmwf_ifs")
        self.assertEqual(result[1]["model_run_requested_utc"],self.plan.run.isoformat())
    def test_unreviewed_transport_window_no_connection(self):
        self.latest+=timedelta(hours=1)
        _,factory,_=self.call(Response(),"REQUEST_WINDOW_CONTRACT_MISMATCH")
        factory.assert_not_called()
    def test_single_address_failure_no_fallback(self):
        addresses=[(socket.AF_INET,socket.SOCK_STREAM,6,"",("192.0.2.1",443)),
                   (socket.AF_INET,socket.SOCK_STREAM,6,"",("192.0.2.2",443))]
        sock=Mock();sock.connect.side_effect=OSError("unreachable")
        with patch.object(c.socket,"getaddrinfo",return_value=addresses) as resolve, patch.object(c.socket,"socket",return_value=sock) as factory:
            with self.assertRaises(OSError): c._connect_one(("dom.org.cy",443),12)
        resolve.assert_called_once_with("dom.org.cy",443,type=socket.SOCK_STREAM)
        factory.assert_called_once_with(socket.AF_INET,socket.SOCK_STREAM,6)
        sock.connect.assert_called_once_with(("192.0.2.1",443));sock.close.assert_called_once()
    def test_deadline_handler_and_restore(self):
        previous=signal.getsignal(signal.SIGALRM)
        with self.assertRaisesRegex(c.CaptureError,"REQUEST_DEADLINE"):
            with c.wall_deadline():
                signal.getsignal(signal.SIGALRM)(None,None)
        self.assertEqual(signal.getsignal(signal.SIGALRM),previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL),(0.0,0.0))
    def test_clock_advances_during_connection_no_late_get(self):
        def delayed(conn):
            def connect():self.clock.value=self.latest
            conn.connect=connect
        conn,_,_=self.call(Response(),"REQUEST_WINDOW_MISSED",modify=delayed);self.assertEqual(conn.gets,[])


if __name__ == "__main__":
    unittest.main()
