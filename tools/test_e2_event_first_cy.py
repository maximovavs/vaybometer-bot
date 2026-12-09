#!/usr/bin/env python3
"""Focused E2-R1 Cyprus tests; offline, fixture only, no publisher imports."""
from __future__ import annotations

import ast
import copy
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from html.parser import HTMLParser
from pathlib import Path
import socket
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT,ROOT/"tools"):
    if str(p) not in sys.path:
        sys.path.insert(0,str(p))

ATTEMPTS = []

def _deny(*args, **kwargs):
    ATTEMPTS.append("socket-call")
    raise AssertionError("E2_OFFLINE_NETWORK_FORBIDDEN")

def _audit(name, args):
    if name.startswith("socket."):
        ATTEMPTS.append(name)
        raise AssertionError("E2_OFFLINE_NETWORK_FORBIDDEN")

sys.addaudithook(_audit)
for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
    setattr(socket,name,_deny)
for name in ("connect", "connect_ex", "send", "sendall", "sendto", "bind", "listen"):
    setattr(socket.socket,name,_deny)

from event_first import Event, EvidenceError, WATCHLIST, digest, iso, number, rank, select_state, stamp
from market_evidence import (Instrument, Profile, Quote, build_legacy_snapshot, build_snapshot,
                             inverse_pct, return_pct)
from e2_fx_preview_cy import FOOTER, TITLE, _finish, _pct, preview, read_json

CASES = {c["id"]: c for c in read_json(ROOT/"tools/fixtures/e2_fx_synthetic_cy.json")["cases"]}


def raw(id="CY-04"):
    return copy.deepcopy(CASES[id]["input"])


def slot(s, key="BTC/USD"):
    return next(x for x in s.slots if x.slot == key)


def qrow(x,key="BTC/USD"):
    return next(q for q in x["quotes"] if q["instrument"]["slot"] == key)


def crow(x,key="BTC/USD"):
    return next(c for c in x["comparisons"] if c["slot"] == key)


def prows(x,key="BTC/USD"):
    return [p for p in x["profiles"] if p["instrument_id"].startswith(key+":")]


def material(s,key=None):
    return [e.data for e in s.events if e.data["significance"]=="MATERIAL" and (key is None or e.data["subject"]==key)]


def safety(location="Limassol",kind="FORECAST_HAZARD",when="2026-12-09T08:00:00Z",qualified=False):
    return Event({"schema_version":"event-v1","rule_id":"fixture-existing-warning","policy_version":"fixture-safety-v1",
                  "type":kind,"subject":"wind_gust","significance":"SAFETY","fact_status":"QUALIFIED" if qualified else "CONFIRMED",
                  "evidence_kind":"OFFICIAL_WARNING" if kind=="WEATHER_WARNING" else "MODEL_FORECAST",
                  "value":{"metric_id":"gust_max","amount":"17","unit":"m/s"},
                  "scope":{"region":"cy","location_ids":[location]},
                  "window":{"kind":"forecast","start_utc":when,"end_utc":"2026-12-09T18:00:00Z","target_date_local":"2026-12-09"},
                  "source":{"provider":"fixture","product":"synthetic-weather-v1","instrument":"wind_gust","observed_at":"2026-12-09T06:00:00Z","effective_date":None,"retrieved_at":"2026-12-09T06:00:00Z","evidence_refs":["existing-warning:"+location],"official_warning_status":"QUALIFIED" if qualified else "ACTIVE"},
                  "freshness":{"status":"UNKNOWN" if qualified else "FRESH","rule_id":"fixture-weather-freshness","age_seconds":None,"reason":"unknown-age" if qualified else None},
                  "coverage":{"status":"COMPLETE","expected_count":1,"valid_count":1,"scope":"local","missing_refs":[],"conflicting_refs":[]},"practical_code":"EXISTING_SAFETY_WARNING"})


def flat_net_extreme(*, with_profile=True, local_day=False):
    """Derived synthetic fixture: +0.2% endpoint, +20% maximum; no inferred recovery."""
    x=raw("CY-07")
    template=raw("CY-05")
    s=copy.deepcopy(template["series"][0])
    q=qrow(x);c=crow(x)
    if local_day:
        start="2026-12-08T22:00:00Z"
        c.update(kind="LOCAL_DAY_TO_NOW",start_utc=start)
        c["baseline"].update(observed_at_utc=start,retrieved_at_utc=start)
        p=prows(x)[0];p.update(window_kind="LOCAL_DAY_TO_NOW",duration_seconds="32400",calendar_id="Asia/Nicosia")
        s.update(kind="LOCAL_DAY_TO_NOW",start_utc=start,granularity_seconds=10800)
        times=[start,"2026-12-09T01:00:00Z","2026-12-09T04:00:00Z","2026-12-09T07:00:00Z"]
    else:
        times=["2026-12-08T07:00:00Z","2026-12-08T13:00:00Z","2026-12-08T19:00:00Z","2026-12-09T01:00:00Z","2026-12-09T07:00:00Z"]
    bars=[]
    for i,(a,b) in enumerate(zip(times,times[1:])):
        o="100000" if i==0 else "120000" if i==1 else "100200"
        v="120000" if i==0 else "100200"
        h,l=max(Decimal(o),Decimal(v)),min(Decimal(o),Decimal(v))
        bars.append({"start_utc":a,"end_utc":b,"open":o,"close":v,"high":str(h),"low":str(l),
                     "high_at_utc":b if Decimal(v)==h else a,"low_at_utc":a if Decimal(o)==l else b,"ref":f"flat-net-bar:{i}"})
    s["bars"]=bars;s["ref"]="flat-net-series";x["series"]=[s]
    if with_profile:
        p=copy.deepcopy(prows(x)[0]);p.update(window_kind="INTRADAY_HIGH_LOW",profile_id="fixture-extrema-btc-v1")
        x["profiles"].append(p)
    return x


class ContractTests(unittest.TestCase):
    def test_strict_decimal(self):
        for v in (True,False,None,"NaN","Infinity","-Infinity",Decimal("sNaN"),1.0,"1e1000",""):
            with self.subTest(v=repr(v)),self.assertRaises(EvidenceError):
                number(v)
        for v in (0,-1,"0","-0","-1"):
            with self.subTest(v=v),self.assertRaises(EvidenceError):
                number(v,positive=True)
        self.assertEqual(number("0"),0)

    def test_strict_time(self):
        for t in ("2026-12-09", "2026-12-09T07:00:00", "2026-12-09T07:00:00-00:00", "2026-12-09T07:00:00+02:99", "2026-02-30T00:00:00Z", "2026-12-09T25:00:00Z",True,None):
            with self.subTest(t=t),self.assertRaises(EvidenceError):
                stamp(t)
        self.assertEqual(stamp("2026-12-09T09:00:00+02:00"),stamp("2026-12-09T07:00:00Z"))

    def test_input_scope_rejects_live_and_wrong_region(self):
        for k,v in (("origin","PRODUCTION"),("region","kld"),("schema_version","market-v2"),("edition_target","2026-12-08")):
            x=raw();x[k]=v
            with self.subTest(k=k),self.assertRaises(EvidenceError):build_snapshot(x)

    def test_unknown_asset_rejected(self):
        x=raw();qrow(x)["instrument"]["slot"]="DOGE/USD"
        with self.assertRaises(EvidenceError):build_snapshot(x)

    def test_fixture_policy_cannot_be_production(self):
        for target in ("profiles","freshness_rules"):
            x=raw();x[target][0]["mode"]="PRODUCTION"
            with self.subTest(target=target),self.assertRaises(EvidenceError):build_snapshot(x)

    def test_unregistered_source_method_and_product(self):
        for field,value in (("provider","CoinGecko"),("product","other"),("methodology","some-unreviewed-method")):
            x=raw();qrow(x)["source"][field]=value;s=build_snapshot(x)
            with self.subTest(field=field):
                self.assertIsNone(slot(s).quote);self.assertFalse(material(s,"BTC/USD"))

    def test_wrong_unit_and_orientation_and_nominal(self):
        for field,value in (("unit","kg"),("quote","EUR"),("base","ETH"),("nominal","0"),("nominal","100"),("contract","GC-202612")):
            x=raw();qrow(x)["instrument"][field]=value;s=build_snapshot(x)
            with self.subTest(field=field):self.assertIsNone(slot(s).quote)

    def test_invalid_prices_are_not_events(self):
        for v in (True,"NaN","Infinity","-2","0",None,"not-a-price"):
            x=raw();qrow(x)["amount"]=v;s=build_snapshot(x)
            with self.subTest(v=v):self.assertIsNone(slot(s).quote);self.assertFalse(material(s,"BTC/USD"))

    def test_future_and_post_fetch_times(self):
        for field,value in (("observed_at_utc","2026-12-09T08:00:00Z"),("retrieved_at_utc","2026-12-09T08:00:00Z"),("retrieved_at_utc","2026-12-09T06:59:59Z")):
            x=raw();qrow(x)[field]=value
            with self.subTest(field=field,value=value):self.assertIsNone(slot(build_snapshot(x)).quote)

    def test_missing_time_and_fetch_not_substitute(self):
        x=raw();qrow(x)["observed_at_utc"]=None;s=build_snapshot(x)
        self.assertEqual(slot(s).freshness.status,"UNKNOWN");self.assertFalse(material(s,"BTC/USD"))
        x=raw();qrow(x)["retrieved_at_utc"]=None;s=build_snapshot(x)
        self.assertEqual(slot(s).freshness.status,"UNKNOWN");self.assertFalse(material(s,"BTC/USD"))

    def test_stale_price_fresh_fetch(self):
        s=build_snapshot(raw("FX_STALE_FRESH_FETCH"));self.assertEqual(slot(s).freshness.status,"STALE")
        self.assertFalse(material(s));self.assertEqual(preview(raw("FX_STALE_FRESH_FETCH")).presentation.state,"LIMITED")

    def test_exact_duplicate_dedup(self):
        x=raw();base=build_snapshot(x);x["quotes"].append(copy.deepcopy(qrow(x)));x["comparisons"].append(copy.deepcopy(crow(x)))
        self.assertEqual(build_snapshot(x),base)

    def test_conflicting_duplicates_fail_closed(self):
        x=raw();q=copy.deepcopy(qrow(x));q["amount"]="110000";x["quotes"].append(q);s=build_snapshot(x)
        self.assertIsNone(slot(s).quote);self.assertIn("conflicting-current-quotes",slot(s).issues);self.assertFalse(material(s,"BTC/USD"))
        x=raw();c=copy.deepcopy(crow(x));c["baseline"]["amount"]="90001";x["comparisons"].append(c);s=build_snapshot(x)
        self.assertFalse(slot(s).comparisons);self.assertFalse(material(s,"BTC/USD"))

    def test_event_id_and_detached_payload(self):
        event=next(e for e in build_snapshot(raw()).events if e.data["significance"]=="MATERIAL");d=event.data
        self.assertEqual(Event(d),event);d["scope"]["region"]="kld";self.assertEqual(event.data["scope"]["region"],"cy")
        d=event.data;d["event_id"]="ev:wrong"
        with self.assertRaises(EvidenceError):Event(d)

    def test_event_comparison_arithmetic_rejected(self):
        e=next(e for e in build_snapshot(raw()).events if e.data["significance"]=="MATERIAL")
        d=e.data;d.pop("event_id");d["value"]["amount"]="-11";d["comparison"]["return_pct"]="-11"
        with self.assertRaises(EvidenceError):Event(d)

    def test_event_wrong_source_window_and_coverage(self):
        e=next(e for e in build_snapshot(raw()).events if e.data["significance"]=="MATERIAL")
        for path,val in ((["source","evidence_refs"],[]),(["source","retrieved_at"],None),(["comparison","end_utc"],"2026-12-09T06:00:00Z"),(["coverage","valid_count"],0),(["freshness","status"],"STALE"),(["value","direction"],"UP")):
            d=e.data;d.pop("event_id");d[path[0]][path[1]]=val
            with self.subTest(path=path),self.assertRaises(EvidenceError):Event(d)

    def test_strict_json_duplicate_and_nonfinite(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"input.json"
            for s in ('{"a":1,"a":2}','{"a":NaN}','{"a":Infinity}'):
                p.write_text(s)
                with self.subTest(s=s),self.assertRaises(EvidenceError):read_json(p)


class FinancialTests(unittest.TestCase):
    def test_btc_fall_and_eth_distinct_profile(self):
        s=build_snapshot(raw());b=slot(s);e=slot(s,"ETH/USD")
        self.assertEqual(b.comparisons[0].pct,Decimal("-10"));self.assertEqual(b.comparisons[0].delta,Decimal("-10000"))
        self.assertEqual(e.comparisons[0].pct,Decimal("-2"));self.assertEqual(e.classifications[0].significance,"ROUTINE")
        self.assertEqual(b.classifications[0].significance,"MATERIAL")
        self.assertTrue(preview(raw()).presentation.lead.startswith("📉 BTC: −10.0% за 24 ч"))

    def test_btc_rise(self):
        self.assertIn("+10.0%",preview(raw("FX_UP")).presentation.lead)

    def test_decimal_cancellation_not_false_zero(self):
        a="1000000000000000000000000000000000000000000000000000000000000000"
        b="1000000000000000000000000000000000000000000000000000000000000001"
        self.assertGreater(return_pct(a,b),0)
        self.assertLess(return_pct(b,a),0)

    def test_inverse_exact_not_negation(self):
        self.assertEqual(return_pct("1","2"),100);self.assertEqual(inverse_pct("1","2"),-50)
        self.assertEqual(return_pct("2","1"),-50);self.assertEqual(inverse_pct("2","1"),100)
        p=preview(raw("FX_SESSION_NOW"));self.assertIn("обратная котировка −5.00%",p.presentation.practical)

    def test_small_nonzero_never_exact_zero(self):
        self.assertEqual(_pct(Decimal("0")),"0.00%")
        self.assertEqual(_pct(Decimal("0.0001")),"+< 0.01%")
        self.assertEqual(_pct(Decimal("-0.0001")),"−< 0.01%")

    def test_wrong_rolling_window(self):
        x=raw();c=crow(x);c["start_utc"]="2026-12-08T06:00:00Z";c["baseline"]["observed_at_utc"]=c["start_utc"];c["baseline"]["retrieved_at_utc"]=c["start_utc"]
        self.assertFalse(slot(build_snapshot(x)).comparisons)

    def test_wrong_baseline_identity(self):
        for mode in ("slot","method","nominal","time","unit","ref"):
            x=raw();b=crow(x)["baseline"]
            if mode=="slot":b["instrument"].update(slot="ETH/USD",base="ETH")
            elif mode=="method":b["source"]["methodology"]="fixture-crypto-alt"
            elif mode=="nominal":b["instrument"]["nominal"]="100"
            elif mode=="time":b["observed_at_utc"]="2026-12-08T06:00:00Z"
            elif mode=="unit":b["instrument"]["unit"]="kg"
            else:b["source"]["ref"]=qrow(x)["source"]["ref"]
            with self.subTest(mode=mode):self.assertFalse(slot(build_snapshot(x)).comparisons)

    def test_spot_future_switch_and_contract_rollover(self):
        x=raw("CY-07");b=crow(x,"GOLD")["baseline"];b["instrument"].update(kind="future",contract="GC-202612");b["source"]["methodology"]="fixture-gold-future"
        self.assertFalse(slot(build_snapshot(x),"GOLD").comparisons)
        x=raw("CY-07");q=qrow(x,"GOLD");b=crow(x,"GOLD")["baseline"]
        for z,contract in ((q,"GC-202612"),(b,"GC-202702")):
            z["instrument"].update(kind="future",contract=contract);z["source"]["methodology"]="fixture-gold-future"
        r=next(r for r in x["freshness_rules"] if r["instrument_id"].startswith("XAU/USD:"));r.update(instrument_id=Instrument.parse(q["instrument"]).identity,methodology="fixture-gold-future")
        self.assertFalse(slot(build_snapshot(x),"GOLD").comparisons)
        b["instrument"]["contract"]="GC-202612"
        self.assertTrue(slot(build_snapshot(x),"GOLD").comparisons)

    def test_reference_dates_and_positive_nominal(self):
        x=raw("CY-07");s=build_snapshot(x);r=slot(s,"EUR/RUB");self.assertEqual(r.freshness.status,"LAST_EFFECTIVE");self.assertEqual(r.comparisons[0].delta,Decimal("0.02"))
        # Valid non-unit nominal is supported, not silently interpreted as 1.
        q=qrow(x,"EUR/RUB");b=crow(x,"EUR/RUB")["baseline"]
        for z,v in ((q,"9125"),(b,"9123")):
            z["instrument"]["nominal"]="100";z["amount"]=v
        ident=Instrument.parse(q["instrument"]).identity
        for z in x["freshness_rules"]+x["profiles"]:
            if z["instrument_id"].startswith("EUR/RUB:"):z["instrument_id"]=ident
        self.assertEqual(slot(build_snapshot(x),"EUR/RUB").comparisons[0].delta,Decimal("0.02"));self.assertIn("за 100 EUR",preview(x).canonical_body)
        b["instrument"]["nominal"]="1";self.assertFalse(slot(build_snapshot(x),"EUR/RUB").comparisons)

    def test_nonterminating_nominal_raw_ratio(self):
        x=raw("CY-07");q=qrow(x,"EUR/RUB");b=crow(x,"EUR/RUB")["baseline"]
        for z,v in ((q,"4"),(b,"1")):
            z["instrument"]["nominal"]="3";z["amount"]=v
        ident=Instrument.parse(q["instrument"]).identity
        for z in x["freshness_rules"]+x["profiles"]:
            if z["instrument_id"].startswith("EUR/RUB:"):z["instrument_id"]=ident
        c=slot(build_snapshot(x),"EUR/RUB").comparisons[0]
        self.assertEqual(c.pct,300);self.assertEqual(c.delta,1)
        self.assertIn("за 3 EUR",preview(x).canonical_body)

    def test_reference_previous_nominal_missing(self):
        x=raw("CY-07");crow(x,"USD/RUB")["baseline"]["instrument"]["nominal"]=None
        self.assertFalse(slot(build_snapshot(x),"USD/RUB").comparisons)

    def test_reference_gap_and_wrong_date(self):
        x=raw("CY-07");crow(x,"EUR/RUB")["baseline"]["effective"]["end_utc"]="2026-12-08T20:00:00Z"
        self.assertFalse(slot(build_snapshot(x),"EUR/RUB").comparisons)
        x=raw("CY-07");qrow(x,"EUR/RUB")["effective"]["date"]="2026-12-08"
        self.assertIsNone(slot(build_snapshot(x),"EUR/RUB").quote)

    def test_future_reference_not_current(self):
        x=raw("CY-07");qrow(x,"EUR/RUB")["effective"].update(date="2026-12-10",start_utc="2026-12-09T21:00:00Z",end_utc="2026-12-10T21:00:00Z")
        s=build_snapshot(x);self.assertEqual(slot(s,"EUR/RUB").freshness.reason,"future-effective")
        self.assertFalse(slot(s,"EUR/RUB").comparisons);self.assertIn("ещё не действует",preview(x).canonical_body)

    def test_weekend_reference_requires_calendar(self):
        x=raw("CY-07");q=qrow(x,"EUR/RUB");q["effective"].update(start_utc=None,end_utc=None,calendar_id=None,ref=None)
        s=build_snapshot(x);self.assertEqual(slot(s,"EUR/RUB").freshness.status,"UNKNOWN");self.assertFalse(slot(s,"EUR/RUB").comparisons)
        # Deliberately extended synthetic reference interval over three days.
        x=raw("CY-07");q=qrow(x,"EUR/RUB");q["effective"].update(date="2026-12-07",start_utc="2026-12-06T21:00:00Z",end_utc="2026-12-09T21:00:00Z")
        self.assertEqual(slot(build_snapshot(x),"EUR/RUB").freshness.status,"LAST_EFFECTIVE")

    def test_expired_reference_stale(self):
        x=raw("CY-07");qrow(x,"EUR/RUB")["effective"]["end_utc"]="2026-12-09T01:00:00Z"
        self.assertEqual(slot(build_snapshot(x),"EUR/RUB").freshness.status,"STALE")

    def test_session_close_and_closed_calendar(self):
        s=build_snapshot(raw("FX_CLOSED_SESSION"));r=slot(s,"GOLD")
        self.assertEqual(r.freshness.reason,"last-verified-close");self.assertEqual(r.comparisons[0].pct,Decimal("2.5"))
        self.assertIn("последнее закрытие",preview(raw("FX_CLOSED_SESSION")).presentation.lead)
        x=raw("FX_CLOSED_SESSION");qrow(x,"GOLD")["session"]["next_open_utc"]="2026-12-05T00:00:00Z"
        self.assertEqual(slot(build_snapshot(x),"GOLD").freshness.status,"STALE")

    def test_session_prior_close_mismatch(self):
        x=raw("CY-07");qrow(x,"GOLD")["session"]["prior_close_utc"]="2026-12-08T20:00:00Z"
        self.assertFalse(slot(build_snapshot(x),"GOLD").comparisons)

    def test_open_session_missing_and_unknown_market_state(self):
        x=raw("CY-07");qrow(x,"GOLD")["session"]=None
        self.assertEqual(slot(build_snapshot(x),"GOLD").freshness.status,"UNKNOWN")
        x=raw("CY-07");qrow(x,"GOLD")["market_state"]="UNKNOWN"
        self.assertEqual(slot(build_snapshot(x),"GOLD").freshness.status,"UNKNOWN")

    def test_previous_issue_exact_interval(self):
        s=build_snapshot(raw("FX_PREVIOUS_ISSUE"));c=slot(s).comparisons[0]
        self.assertEqual(c.kind,"PREVIOUS_ISSUE");self.assertEqual(c.duration,172800)
        self.assertIn("к выпуску 07.12.2026 10:00",preview(raw("FX_PREVIOUS_ISSUE")).presentation.lead)
        self.assertNotIn("за 24 ч",preview(raw("FX_PREVIOUS_ISSUE")).presentation.lead)

    def test_previous_issue_proof_rejected(self):
        for k,v in (("environment","TEST"),("message_id",0),("message_id",True),("region","kld"),("quote_sha256","bad"),("delivered_at_utc","2026-12-09T08:00:00Z"),("snapshot_as_of_utc","2026-12-07T06:00:00Z")):
            x=raw("FX_PREVIOUS_ISSUE");crow(x)["previous_issue"][k]=v
            with self.subTest(k=k,v=v):self.assertFalse(slot(build_snapshot(x)).comparisons)
        x=raw("FX_PREVIOUS_ISSUE");crow(x).pop("previous_issue");self.assertFalse(slot(build_snapshot(x)).comparisons)

    def test_previous_issue_stale_baseline(self):
        x=raw("FX_PREVIOUS_ISSUE");a=crow(x)["previous_issue"];a["snapshot_as_of_utc"]="2026-12-07T09:00:00Z";a["delivered_at_utc"]="2026-12-07T10:00:00Z"
        self.assertFalse(slot(build_snapshot(x)).comparisons)

    def test_session_now_and_local_day_distinct(self):
        for id,kind,text in (("FX_SESSION_NOW","SESSION_TO_NOW","с начала сессии"),("FX_LOCAL_DAY","LOCAL_DAY_TO_NOW","с начала локального дня")):
            x=raw(id);s=build_snapshot(x);r=next(r for r in s.slots if r.comparisons)
            with self.subTest(id=id):self.assertEqual(r.comparisons[0].kind,kind);self.assertIn(text,preview(x).presentation.lead)
        x=raw("FX_LOCAL_DAY");c=crow(x);c["start_utc"]="2026-12-09T00:00:00Z";c["baseline"]["observed_at_utc"]=c["start_utc"];c["baseline"]["retrieved_at_utc"]=c["start_utc"]
        self.assertFalse(slot(build_snapshot(x)).comparisons)

    def test_dst_local_day_boundary(self):
        x=raw("FX_LOCAL_DAY");x["as_of_utc"]="2026-07-01T07:00:00Z";x["edition_target"]="2026-07-01";q=qrow(x);q.update(observed_at_utc=x["as_of_utc"],retrieved_at_utc=x["as_of_utc"])
        c=crow(x);c.update(start_utc="2026-06-30T21:00:00Z",end_utc=x["as_of_utc"]);c["baseline"].update(observed_at_utc=c["start_utc"],retrieved_at_utc=c["start_utc"])
        x["profiles"][0].update(calibration_end_utc="2026-06-01T00:00:00Z",duration_seconds="36000")
        self.assertEqual(slot(build_snapshot(x)).comparisons[0].duration,36000);self.assertIn("UTC+03:00",preview(x).presentation.lead)

    def test_provider_return_valid_but_no_invented_baseline(self):
        s=build_snapshot(raw("FX_PROVIDER_RETURN"));c=slot(s).comparisons[0]
        self.assertIsNone(c.baseline);self.assertIsNone(c.delta);self.assertEqual(c.pct,-10)
        self.assertIn("исходная цена не передана",preview(raw("FX_PROVIDER_RETURN")).presentation.practical)

    def test_provider_return_invalid_window_or_change(self):
        for k,v in (("pct","-100"),("pct",True),("end_utc","2026-12-09T06:00:00Z"),("methodology","fixture-crypto-alt"),("start_utc","2026-12-08T08:00:00Z")):
            x=raw("FX_PROVIDER_RETURN");crow(x)["provider_return"][k]=v
            with self.subTest(k=k):self.assertFalse(slot(build_snapshot(x)).comparisons)


class SeriesProfileTests(unittest.TestCase):
    def test_recovery_exact_arithmetic(self):
        s=build_snapshot(raw("CY-05"));r=slot(s).series[0];self.assertTrue(r.complete);self.assertEqual((r.high,r.low),(100000,90000));self.assertEqual(r.expected,4)
        v=r.recovery;self.assertIsNotNone(v);self.assertEqual(v.decline_pct,-10);self.assertEqual(v.to_anchor_pct,-6);self.assertEqual(v.recovered_pct,40);self.assertEqual(_pct(v.from_low_pct),"+4.44%")
        p=preview(raw("CY-05"));self.assertIn("частично восстановился",p.presentation.lead);self.assertIn("Отыграно 40%",p.presentation.practical);self.assertIn("+4.44%",p.presentation.practical)

    def test_material_intraday_high_with_flat_endpoint(self):
        for local_day in (False,True):
            x=flat_net_extreme(local_day=local_day);s=build_snapshot(x);r=slot(s)
            with self.subTest(local_day=local_day):
                self.assertEqual(r.comparisons[0].pct,Decimal("0.2"));self.assertEqual(r.series[0].high,120000)
                self.assertEqual(r.series[0].low,100000);self.assertIsNone(r.series[0].recovery)
                m=material(s,"BTC/USD");self.assertEqual(len(m),1);self.assertEqual(m[0]["type"],"MARKET_EXTREME")
                self.assertEqual(Decimal(m[0]["comparison"]["return_pct"]),20)
                p=preview(x);self.assertIn("максимум 120 000 USD",p.presentation.lead);self.assertIn("+20.0%",p.presentation.lead)
                self.assertEqual(p.presentation.state,"EVENT");self.assertNotIn("восстановился",p.presentation.lead)
                if local_day:self.assertIn("с начала локального дня",p.presentation.lead)

    def test_session_extrema_with_explicit_cadence(self):
        x=raw("FX_SESSION_NOW");q=qrow(x,"EUR/USD");c=crow(x,"EUR/USD")
        start=stamp(c["start_utc"]);end=stamp(c["end_utc"])
        bars=[]
        for i in range(7):
            a=start+timedelta(hours=i);b=a+timedelta(hours=1)
            o=Decimal("1.14") if i==0 else Decimal("1.25") if i==1 else Decimal("1.2")
            v=Decimal("1.25") if i==0 else Decimal("1.2")
            hi,lo=max(o,v),min(o,v)
            bars.append({"start_utc":iso(a),"end_utc":iso(b),"open":str(o),"high":str(hi),"low":str(lo),"close":str(v),"low_at_utc":iso(a if o==lo else b),"high_at_utc":iso(b if v==hi else a),"ref":f"session-bar:{i}"})
        x["series"]=[{"slot":"EUR/USD","kind":"SESSION_TO_NOW","instrument_id":Instrument.parse(q["instrument"]).identity,"methodology":q["source"]["methodology"],"start_utc":c["start_utc"],"end_utc":c["end_utc"],"granularity_seconds":3600,"ref":"session-series","bars":bars}]
        p=copy.deepcopy(x["profiles"][0]);p.update(window_kind="INTRADAY_HIGH_LOW",profile_id="fixture-session-extrema")
        x["profiles"].append(p)
        s=build_snapshot(x);r=slot(s,"EUR/USD").series[0]
        self.assertTrue(r.complete);self.assertEqual((r.high,r.low),(Decimal("1.25"),Decimal("1.14")))
        self.assertEqual(r.expected,7);self.assertTrue(any(e["type"]=="MARKET_EXTREME" for e in material(s,"EUR/USD")))
        self.assertIn("с начала сессии",preview(x).canonical_body)

    def test_flat_endpoint_without_extrema_profile_not_calm(self):
        x=flat_net_extreme(with_profile=False);s=build_snapshot(x);r=slot(s)
        self.assertTrue(r.series[0].extrema_unclassified);self.assertIn("extrema-profile-unavailable",r.issues)
        self.assertFalse(material(s));p=preview(x);self.assertEqual(p.presentation.state,"LIMITED");self.assertNotIn("не выявлено",p.presentation.lead)
        self.assertIn("120 000 USD",p.canonical_body);self.assertIn("значимость не откалибрована",p.canonical_body)

    def test_sparse_series_qualified_not_recovery(self):
        s=build_snapshot(raw("FX_SPARSE"));r=slot(s).series[0];self.assertFalse(r.complete);self.assertIsNone(r.recovery)
        extremes=[e.data for e in s.events if e.data["type"]=="MARKET_EXTREME"]
        self.assertTrue(all(e["fact_status"]=="QUALIFIED" and e["coverage"]["valid_count"]==3 and e["coverage"]["expected_count"]==4 and len(e["coverage"]["missing_refs"])==1 for e in extremes))
        p=preview(raw("FX_SPARSE"));self.assertIn("среди доступных баров",p.canonical_body);self.assertNotIn("восстановился",p.presentation.lead)

    def test_unordered_duplicate_or_conflicting_bars(self):
        for mode in ("reverse","duplicate","conflict","cadence","anchor","current","source","instrument","same_ref"):
            x=raw("CY-05");s=x["series"][0];b=s["bars"]
            if mode=="reverse":b.reverse()
            elif mode=="duplicate":b[1]=copy.deepcopy(b[0])
            elif mode=="conflict":b[1]["open"]="96000"
            elif mode=="cadence":s["granularity_seconds"]=3600
            elif mode=="anchor":b[0]["open"]="99999"
            elif mode=="current":b[-1]["close"]="93999"
            elif mode=="source":s["methodology"]="fixture-crypto-alt"
            elif mode=="instrument":s["instrument_id"]="ETH/USD:aggregate:base_unit:1"
            else:b[-1]["ref"]=b[0]["ref"]
            with self.subTest(mode=mode):self.assertFalse(slot(build_snapshot(x)).series)

    def test_unordered_extrema_timestamp_no_recovery(self):
        x=raw("CY-05");x["series"][0]["bars"][2]["low_at_utc"]=None;x["series"][0]["bars"][3]["low_at_utc"]=None
        r=slot(build_snapshot(x)).series[0];self.assertTrue(r.complete);self.assertIsNone(r.recovery);self.assertTrue(r.recovery_unclassified)
        self.assertNotIn("восстановился",preview(x).presentation.lead)

    def test_low_after_current_rejected(self):
        x=raw("CY-05");x["series"][0]["bars"][-1]["low_at_utc"]="2026-12-09T08:00:00Z"
        self.assertFalse(slot(build_snapshot(x)).series)

    def test_no_recovery_without_series_or_anchor(self):
        x=raw("CY-05");x["series"]=[];self.assertFalse(any(e.data["type"]=="MARKET_RECOVERY" for e in build_snapshot(x).events))
        x=raw("CY-05");x["comparisons"]=[];self.assertFalse(slot(build_snapshot(x)).series)

    def test_full_and_above_recovery_not_partial(self):
        for amount,state,phrase in (("100000","FULL","вернулся к исходному"),("105000","ABOVE","выше исходного")):
            x=raw("CY-05");qrow(x)["amount"]=amount;b=x["series"][0]["bars"][-1];b.update(close=amount,high=amount)
            r=slot(build_snapshot(x)).series[0].recovery
            with self.subTest(amount=amount):self.assertEqual(r.state,state);self.assertIn(phrase,preview(x).presentation.lead);self.assertNotIn("частично",preview(x).presentation.lead)

    def test_no_recovery_when_current_at_low(self):
        x=raw("CY-05");qrow(x)["amount"]="90000";b=x["series"][0]["bars"][-1];b.update(close="90000",high="90000")
        r=slot(build_snapshot(x)).series[0];self.assertIsNone(r.recovery)

    def test_recovery_profile_required_separately(self):
        x=raw("CY-05");x["profiles"]=[p for p in x["profiles"] if p["window_kind"]!="RECOVERY"]
        r=slot(build_snapshot(x)).series[0];self.assertIsNone(r.recovery);self.assertTrue(r.recovery_unclassified)

    def test_unapproved_or_insufficient_profile(self):
        for field,val in (("status","RESEARCH"),("status","DISABLED"),("min_samples",100),("sample_coverage","0.5"),("duration_seconds","3600"),("calibration_end_utc","2026-12-08T08:00:00Z"),("freshness_rule_id","fixture-other-rule"),("calendar_id","wrong-calendar"),("methodology","fixture-crypto-alt")):
            x=raw();prows(x)[0][field]=val;s=build_snapshot(x)
            with self.subTest(field=field,val=val):self.assertEqual(slot(s).classifications[0].significance,"UNCLASSIFIED");self.assertFalse(material(s,"BTC/USD"))

    def test_ambiguous_matching_profiles_unclassified(self):
        x=raw();p=copy.deepcopy(prows(x)[0]);p["profile_id"]="fixture-ambiguous-btc";x["profiles"].append(p)
        self.assertEqual(slot(build_snapshot(x)).classifications[0].significance,"UNCLASSIFIED")

    def test_no_profile_not_calm(self):
        self.assertEqual(preview(raw("FX_NO_PROFILE")).presentation.state,"NO_PROFILE")
        self.assertIn("не откалибрована",preview(raw("FX_NO_PROFILE")).presentation.lead)

    def test_percentile_order_not_raw_absolute(self):
        x=raw();qrow(x,"BTC/USD")["amount"]="95000";qrow(x,"ETH/USD")["amount"]="1910"
        p=prows(x,"ETH/USD")[0];p["samples_abs"]=["0.1","0.2","0.3","0.4","0.5","1","1.5","2","3","4"];p["abs_floor"]="1"
        p=prows(x)[0];p["samples_abs"]=["0.1","0.2","0.4","0.5","1","1.5","2","3","4","9"]
        s=build_snapshot(x);self.assertEqual(material(s)[0]["subject"],"ETH/USD");self.assertLess(abs(slot(s,"ETH/USD").comparisons[0].pct),abs(slot(s).comparisons[0].pct))

    def test_tied_percentiles_fixed_watchlist(self):
        x=raw();qrow(x,"ETH/USD")["amount"]="1600";s=build_snapshot(x)
        self.assertEqual([e["subject"] for e in material(s)],["BTC/USD","ETH/USD"])


class PresentationTests(unittest.TestCase):
    def test_all_fixture_renders_and_states(self):
        expected={"CY-04":"EVENT","CY-05":"EVENT","CY-07":"ROUTINE","FX_ALL_MISSING":"LIMITED","FX_NO_PROFILE":"NO_PROFILE","FX_UP":"EVENT","FX_SPARSE":"EVENT","FX_PROVIDER_RETURN":"EVENT","FX_STALE_FRESH_FETCH":"LIMITED","FX_PREVIOUS_ISSUE":"EVENT","FX_SESSION_NOW":"EVENT","FX_LOCAL_DAY":"EVENT","FX_CLOSED_SESSION":"EVENT","FX_LEGACY_UNKNOWN":"LIMITED"}
        expected.update({id:"LIMITED" for id in CASES if id.startswith("E1_")})
        self.assertEqual(set(expected),set(CASES))
        for id,state in expected.items():
            with self.subTest(id=id):
                p=preview(raw(id));self.assertEqual(p.presentation.state,state)
                self.assertEqual(p.delivery_text.splitlines()[2],TITLE);self.assertEqual(p.delivery_text.splitlines()[3],p.presentation.lead)
                self.assertTrue(p.delivery_text.endswith(FOOTER));self.assertEqual(p.delivery_text.count(FOOTER),1)
                self.assertIn(p.canonical_body,p.delivery_text);self.assertLessEqual(len(p.delivery_text.encode("utf-16-le"))//2,4096)
                self.assertIn("OFFLINE PREVIEW",p.delivery_text);self.assertIn("не текущие котировки",p.delivery_text)

    def test_routine_requires_every_slot_comparable(self):
        p=preview(raw("CY-07"));self.assertIn("существенных движений",p.presentation.lead);self.assertEqual(build_snapshot(raw("CY-07")).coverage.comparable,WATCHLIST)
        x=raw("CY-07");x["quotes"]=[q for q in x["quotes"] if q["instrument"]["slot"]!="GOLD"]
        p=preview(x);self.assertEqual(p.presentation.state,"LIMITED");self.assertNotIn("не выявлено",p.presentation.lead)

    def test_material_visible_despite_missing_assets(self):
        p=preview(raw());self.assertEqual(p.presentation.state,"EVENT");self.assertIn("Золото",p.presentation.coverage_notes[0]);self.assertIn("вывод по рынку в целом невозможен",p.presentation.coverage_notes[0])
        self.assertIn("ETH/USD: 1 960 USD",p.canonical_body);self.assertIn("−2.00%",p.canonical_body)

    def test_all_missing_never_stable(self):
        p=preview(raw("FX_ALL_MISSING"));self.assertEqual(p.presentation.state,"LIMITED");self.assertNotIn("не выявлено",p.presentation.lead);self.assertEqual(p.canonical_body.count("н/д"),9)

    def test_determinism_permuted_input_and_ambient_decimal_context(self):
        for id in ("CY-04","CY-05","CY-07","FX_PREVIOUS_ISSUE"):
            x=raw(id);a=preview(x);e=build_snapshot(x).events
            for key in ("quotes","comparisons","series","freshness_rules","profiles"):x[key].reverse()
            with self.subTest(id=id),localcontext() as ctx:
                ctx.prec=7;self.assertEqual(preview(x),a);self.assertEqual(build_snapshot(x).events,e)
        self.assertEqual(rank(reversed(e)),e)

    def test_typed_safety_ordering_preserves_distinct_warnings(self):
        market=next(e for e in build_snapshot(raw()).events if e.data["significance"]=="MATERIAL")
        a=safety("Limassol");b=safety("Pafos",kind="WEATHER_WARNING",qualified=True)
        d=b.data;d.pop("event_id");d["type"]="DATA_LIMITATION";d["significance"]="CONTEXT";d["evidence_kind"]="AVAILABILITY";d["practical_code"]="LIMITATION";lim=Event(d)
        out=rank([market,b,a,a,lim]);self.assertEqual(set(e.event_id for e in out[:2]),{a.event_id,b.event_id});self.assertEqual(out[2],lim);self.assertEqual(out[3],market)
        self.assertEqual(rank([lim,a,market,b]),out)

    def test_official_status_not_fabricated(self):
        d=safety(kind="WEATHER_WARNING").data;d.pop("event_id");d["source"]["official_warning_status"]="NOT_VERIFIED"
        with self.assertRaises(EvidenceError):Event(d)

    def test_legacy_archived_six_cases_and_untrusted_dates(self):
        ids=[id for id in CASES if id.startswith("E1_")];self.assertEqual(len(ids),6)
        for id in ids:
            x=raw(id);p=preview(x);s=build_legacy_snapshot(x)
            with self.subTest(id=id):
                self.assertEqual(s.coverage.comparable,());self.assertEqual(p.presentation.state,"LIMITED");self.assertEqual(len(s.facts),9)
                self.assertIn("актуальная",p.presentation.practical.lower());self.assertNotIn("не выявлено",p.presentation.lead)
                if x["cbr"] is not None:
                    f=next(f for f in s.facts if f.slot=="EUR/RUB");self.assertIsNone(f.nominal);self.assertIsNone(f.reported_pct);self.assertEqual(f.amount,Decimal("91.2345"))
        self.assertIn("2026-11-20",preview(raw("E1_stale_two_weeks")).canonical_body)
        self.assertIn("порядок дат противоречив",preview(raw("E1_stale_two_weeks")).canonical_body)
        self.assertIn("дата источника н/д",preview(raw("E1_invalid_date_field")).canonical_body)
        self.assertNotIn("91.2345",preview(raw("E1_unavailable")).canonical_body)

    def test_legacy_reported_change_gold_ambiguous_and_null_delta(self):
        p=preview(raw("FX_LEGACY_UNKNOWN"));self.assertEqual(p.presentation.state,"LIMITED")
        self.assertIn("Источник сообщает −10.00% за 24 ч; время котировки не подтверждено",p.canonical_body)
        self.assertIn("symbol GC=F",p.canonical_body);self.assertIn("инструмент/единица и время не подтверждены",p.canonical_body)
        self.assertNotIn("→0.00",p.delivery_text);self.assertNotIn("стабилен",p.presentation.lead)

    def test_legacy_python_floats_only_qualified(self):
        x=raw("FX_LEGACY_UNKNOWN");x["crypto"]["bitcoin"]["usd"]=90000.25;x["crypto"]["ethereum"]["usd"]=float("nan");x["crypto"]["bitcoin"]["usd_24h_change"]=float("inf")
        s=build_legacy_snapshot(x);self.assertEqual(s.facts[0].amount,Decimal("90000.25"));self.assertIsNone(s.facts[0].reported_pct);self.assertIsNone(s.facts[1].amount)

    def test_oversize_fails_closed_without_truncation(self):
        p=preview(raw())
        with self.assertRaises(EvidenceError):
            _finish(p.presentation,"x"*4097,"OFFLINE PREVIEW")

    def test_html_safe_and_plain_facts_retained(self):
        class Parser(HTMLParser):
            def __init__(self):super().__init__(convert_charrefs=True);self.tags=[];self.text=[]
            def handle_starttag(self,tag,attrs):self.tags.append((tag,attrs))
            def handle_data(self,data):self.text.append(data)
        for id in ("CY-04","CY-05","CY-07","FX_LEGACY_UNKNOWN"):
            p=preview(raw(id));h=Parser();h.feed(p.html)
            with self.subTest(id=id):self.assertEqual(h.tags,[("b",[]),("b",[])]);self.assertEqual("".join(h.text),p.delivery_text)

    def test_only_stdlib_runtime_imports_no_publisher_or_clock(self):
        allowed={"__future__","dataclasses","datetime","decimal","hashlib","html","json","re","typing","zoneinfo","argparse","pathlib","sys","event_first","market_evidence"}
        for p in (ROOT/"event_first.py",ROOT/"market_evidence.py",ROOT/"tools/e2_fx_preview_cy.py"):
            t=ast.parse(p.read_text(encoding="utf-8"));imports=set()
            for n in ast.walk(t):
                if isinstance(n,ast.Import):imports.update(x.name.split(".")[0] for x in n.names)
                if isinstance(n,ast.ImportFrom):imports.add(n.module.split(".")[0])
                if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute):
                    self.assertNotIn(n.func.attr,{"now","utcnow","today","send_message","send_photo","write_text","write_bytes","urlopen","connect","request"},str(p))
            self.assertTrue(imports<=allowed,(p,imports-allowed))
        self.assertNotIn("post_cy_fx_market_pulse",sys.modules);self.assertNotIn("post_cy",sys.modules);self.assertNotIn("telegram",sys.modules);self.assertNotIn("requests",sys.modules)


if __name__ == "__main__":
    suite=unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    print(f"E2_RESULT tests={result.testsRun} failures={len(result.failures)} errors={len(result.errors)} skipped={len(result.skipped)} xfail={len(result.expectedFailures)} unexpected_success={len(result.unexpectedSuccesses)}")
    print(f"Network attempts: {len(ATTEMPTS)}")
    if ATTEMPTS:
        print("STOP: network attempts detected")
    raise SystemExit(0 if result.wasSuccessful() and not ATTEMPTS and not result.skipped and not result.expectedFailures else 1)
