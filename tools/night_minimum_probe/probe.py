"""Standalone capability diagnostic; no publication imports, no network by default."""
from __future__ import annotations
import argparse
import csv
import io
import datetime as dt
import http.client
import json
import math
import os
import re
import signal
import ssl
import sys
import urllib.parse as u
import xml.etree.ElementTree as ET
from dataclasses import dataclass

UTC = dt.timezone.utc
BASE = '/collections/observations'
ESOH = 'observations.meteogate.eu'
GATEWAY = 'api.meteogate.eu'
DOM = 'dom.org.cy'
AWC = 'aviationweather.gov'
# Example route in training docs is NOT evidence of a deployed route.
# A separately reviewed change must pin an exact route before credentials can leave the runner.
REVIEWED_GATEWAY_PATH = None
AUTH_HEADER = 'apikey'
LIMIT = 6
MAX_BODY = 8 * 1024 * 1024
TIMEOUT = 12
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z')
DOM_STATIONS = ('TROODOS','PRODROMOS','KYPEROUNTA','AGROS','PLATANIA','SAITTAS','LIMASSOL','PAPHOS','LCLK','LCPH')
DOM_FIELDS = {'Air Temperature (1.2m)': ('C', 1.2), 'Air Temperature (5cm)': ('C', .05), 'Extreme Day Min. Temp.': ('C', None), 'Relative Humidity (1.2m)': ('%', 1.2), 'Accumulated Rainfall (10 min.)': ('mm', None), '24HR Rain Total': ('mm', None)}
PARAMS = ('air_temperature','relative_humidity','precipitation_amount','precipitation','dew_point_temperature')

class ProbeError(Exception):
    pass

def timestamp(v):
    if not isinstance(v, str):
        raise ValueError('timestamp')
    x = dt.datetime.fromisoformat(v.replace('Z','+00:00'))
    if x.tzinfo is None or x.utcoffset() is None:
        raise ValueError('timezone required')
    return x.astimezone(UTC)

def iso(x):
    return x.astimezone(UTC).isoformat().replace('+00:00','Z')

def number(v):
    if isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v):
        raise ValueError('number')
    return float(v)

def temp_c(v, unit):
    n = number(v)
    if unit == 'K': n -= 273.15
    elif unit not in ('C','°C','Cel','degC'): raise ValueError('unit')
    if not -90 <= n <= 65: raise ValueError('range')
    return round(n, 4)

@dataclass(frozen=True)
class Window:
    start: dt.datetime
    end: dt.datetime
    as_of: dt.datetime
    def __post_init__(self):
        if any(x.tzinfo is None or x.utcoffset() is None for x in (self.start,self.end,self.as_of)):
            raise ValueError('timezone required')
        if not dt.timedelta(hours=4) <= self.end-self.start <= dt.timedelta(hours=20) or self.start >= self.as_of:
            raise ValueError('window')
        if self.as_of-self.start > dt.timedelta(hours=24):
            raise ValueError('outside diagnostic retention')
    @property
    def stop(self): return min(self.end,self.as_of)
    def report(self): return {'start_utc':iso(self.start),'end_utc':iso(self.end),'as_of_utc':iso(self.as_of),'window_complete':self.end<=self.as_of,'window_basis':'operator_supplied_diagnostic_interval'}

def summarize(samples, window, cadence_s, *, source, station, height_m, parameter, unit):
    """One station / one parameter / one sensor; never returns an authoritative nightly extreme."""
    points = {}; bad = 0; conflict = False
    for time,value in samples:
        try:
            t = timestamp(time)
            if not window.start <= t <= window.stop: continue
            n = temp_c(value,unit) if parameter=='air_temperature' else number(value)
            if t in points and points[t] != n: conflict = True
            points[t]=n
        except (ValueError,TypeError,OverflowError): bad+=1
    times=sorted(points)
    gaps=[(b-a).total_seconds() for a,b in zip([window.start]+times,times+[window.stop])]
    duration=(window.stop-window.start).total_seconds()
    # Time-weighted covered intervals (sample supports at most one cadence), not point count.
    covered=sum(min(g,cadence_s) for g in gaps[1:]) if times else 0
    ratio=round(min(1,covered/duration),4) if duration else 0
    status='MISSING' if not times else 'PARTIAL'
    if conflict: status='CONFLICTING_SAMPLES'
    elif times and not bad and window.end<=window.as_of and max(gaps)<=cadence_s and ratio>=0.95: status='COVERAGE_CANDIDATE'
    return {'source':source,'station_id':station,'data_kind':'observation_candidate','parameter':parameter,'unit':'C' if parameter=='air_temperature' else unit,'sensor_height_m':height_m,'window':window.report(),'sample_count':len(times),'invalid_samples':bad,'max_gap_seconds':max(gaps),'coverage_ratio':ratio,'cadence_assumption_seconds':cadence_s,'first_sample_utc':iso(times[0]) if times else None,'last_sample_utc':iso(times[-1]) if times else None,'last_sample_age_seconds':(window.as_of-times[-1]).total_seconds() if times else None,'end_gap_seconds':(window.stop-times[-1]).total_seconds() if times else None,'sample_min_c':min(points.values()) if points and parameter=='air_temperature' and not conflict else None,'quality_status':status,'minimum_method':'sample_minimum_not_true_extreme','night_minimum_c':None,'road_ice_status':'UNKNOWN','qc_status':'NOT_ACCEPTED_FOR_PUBLICATION'}

class Transport:
    """Fixed TLS hosts, direct HTTPS, no proxies, redirects, cookies or retries."""
    def __init__(self): self.calls=0
    def get(self, host, path, *, key=None):
        if host not in (ESOH,GATEWAY,DOM,AWC) or not path.startswith('/') or path.startswith('//') or '\r' in path or '\n' in path:
            raise ProbeError('TARGET_BLOCKED')
        if key is not None and (host!=GATEWAY or not REVIEWED_GATEWAY_PATH or path!=REVIEWED_GATEWAY_PATH):
            raise ProbeError('KEY_TARGET_BLOCKED')
        if self.calls>=LIMIT: raise ProbeError('BUDGET_EXHAUSTED')
        self.calls+=1
        headers={'User-Agent':'VayboMeter-SourceCapability-R1/1.0','Accept':'application/json, application/prs.coverage+json, application/xml, text/xml','Accept-Encoding':'identity'}
        if key is not None: headers[AUTH_HEADER]=key
        conn=None
        try:
            conn=http.client.HTTPSConnection(host,timeout=TIMEOUT,context=ssl.create_default_context())
            conn.request('GET',path,headers=headers)
            with conn.getresponse() as r:
                status=r.status
                if status!=200: return status,b''
                if r.getheader('Content-Encoding','identity').lower()!='identity': raise ProbeError('ENCODING_UNSUPPORTED')
                body=r.read(MAX_BODY+1)
                if len(body)>MAX_BODY: raise ProbeError('BODY_LIMIT')
                return status,body
        except ProbeError: raise
        except TimeoutError: raise ProbeError('TIMEOUT') from None
        except (OSError,http.client.HTTPException,ValueError): raise ProbeError('TRANSPORT_ERROR') from None
        finally:
            if conn: conn.close()

def classify(status, body):
    if status==200: return 'RESPONSE_RECEIVED' if body.strip() else 'EMPTY'
    if status==204: return 'EMPTY'
    if status==401: return 'UNAUTHORIZED'
    if status==403: return 'FORBIDDEN'
    if status==429: return 'RATE_LIMITED'
    if 300<=status<400: return 'REDIRECT_BLOCKED'
    if 500<=status<600: return 'UPSTREAM_ERROR'
    return 'HTTP_ERROR'

def request(transport,host,path,parser,*,key=None):
    try:
        status,body=transport.get(host,path,key=key)
        state=classify(status,body)
        result={'http_status':status,'transport_status':state,'retrieved_at_utc':iso(dt.datetime.now(UTC))}
        if state=='RESPONSE_RECEIVED':
            try:
                value=parser(body)
                result['data']=value
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError,ET.ParseError,RecursionError): result['transport_status']='SCHEMA_UNRECOGNIZED'
        return result
    except ProbeError as e:
        # Never echo exception strings from provider / transport.
        allowed={'TARGET_BLOCKED','KEY_TARGET_BLOCKED','BUDGET_EXHAUSTED','BODY_LIMIT','ENCODING_UNSUPPORTED','TRANSPORT_ERROR','TIMEOUT'}
        return {'transport_status':str(e) if str(e) in allowed else 'PROBE_ERROR'}

def decode(body):
    return json.loads(body,parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite')))

def metadata(body):
    d=decode(body)
    if d.get('id')!='observations': raise ValueError('collection')
    p=d.get('parameter_names') or {}
    if not isinstance(p,dict): raise ValueError('parameters')
    prefixes=sorted({k.split(':')[0] for k in p if k.split(':')[0] in PARAMS})
    intervals=d.get('extent',{}).get('temporal',{}).get('interval',[])
    clean=[]
    for i in intervals:
        if isinstance(i,list) and len(i)==2:
            try: clean.append([iso(timestamp(v)) if v is not None else None for v in i])
            except ValueError: pass
    return {'collection':'observations','parameter_count':len(p),'relevant_parameter_prefixes':prefixes,'temporal_intervals_utc':clean,'license_status':'REQUIRES_DATASET_REVIEW'}

def locations(body):
    d=decode(body)
    if d.get('type')!='FeatureCollection' or not isinstance(d.get('features'),list): raise ValueError('features')
    found=[]
    for f in d['features']:
        try:
            sid=f['id']; g=f['geometry']; c=g['coordinates']; props=f['properties']
            if not isinstance(sid,str) or not ID.fullmatch(sid) or g['type']!='Point': continue
            lon,lat=map(number,c[:2]); elev=number(c[2]) if len(c)>2 else None
            if not (32.0<=lon<=35.0 and 34.5<=lat<=35.8): continue
            # Explicitly label third coordinate as reported z, not verified station elevation.
            found.append({'station_id':sid,'latitude':lat,'longitude':lon,'reported_geometry_z':elev,'name_matches_mountain':any(s in str(props.get('name','')).upper() for s in ('TROODOS','PRODROM','KYPER','AGROS'))})
        except (KeyError,ValueError,TypeError,IndexError): continue
    found.sort(key=lambda f:(not f['name_matches_mountain'],f['station_id']))
    return {'cyprus_bbox_candidates':found[:100],'candidate_count':len(found),'pagination_unresolved':any(isinstance(x,dict) and x.get('rel')=='next' for x in d.get('links',[])),'geography_status':'BBOX_CANDIDATE_NOT_REPRESENTATIVENESS_PROOF'}

def coverage(body,station,window):
    d=decode(body)
    cs=d.get('coverages') if d.get('type')=='CoverageCollection' else [d] if d.get('type')=='Coverage' else None
    if not isinstance(cs,list): raise ValueError('coverage')
    out=[]; skipped=0
    for c in cs:
        axes=c.get('domain',{}).get('axes',{}); times=axes.get('t',{}).get('values'); zz=axes.get('z',{}).get('values')
        for k,r in c.get('ranges',{}).items():
            try:
                if k.split(':')[0]!='air_temperature': continue
                if not isinstance(times,list) or r.get('axisNames')!=['t'] or r.get('shape')!=[len(times)] or len(r['values'])!=len(times): raise ValueError('shape')
                p=c.get('parameters',d.get('parameters',{}))[k]; symbol=p['unit']['symbol']; unit=symbol.get('value') if isinstance(symbol,dict) else symbol
                # The z coordinate's vertical datum and parameter aggregation require review.
                h=number(zz[0]) if isinstance(zz,list) and len(zz)==1 else None
                s=summarize(zip(times,r['values']),window,3600,source='E-SOH',station=station,height_m=None,parameter='air_temperature',unit=unit)
                s.update({'reported_z':h,'sensor_height_status':'UNVERIFIED','aggregation_status':'UNVERIFIED','station_identity_status':'REQUEST_PATH_ONLY','quality_status':'SCHEMA_CANDIDATE_'+s['quality_status']})
                out.append(s)
            except (KeyError,ValueError,TypeError,AttributeError,IndexError): skipped+=1
    return {'series':out,'unsupported_series':skipped,'schema_status':'CANDIDATE' if out else 'NO_SUPPORTED_SERIES','night_minimum_c':None}

def dom_snapshot(body):
    # Do not parse arbitrary DTD/entity definitions or unsupported encodings.
    text=body.decode('utf-8-sig'); upper=text.upper()
    if '\x00' in text or '<!DOCTYPE' in upper or '<!ENTITY' in upper: raise ValueError('XML policy')
    root=ET.fromstring(text)
    # Documentation names fields, but does not publish a full XSD. Inspect only known identifiers.
    counts={s:set() for s in DOM_STATIONS}; seen=set(); timestamp_candidates=0; unit_candidates={}; value_candidates={}
    for node in root.iter():
        attrs={k.rsplit('}',1)[-1]:v for k,v in node.attrib.items()}
        if any(k.lower() in ('timestamp','datetime','date','time','observation_time') for k in attrs): timestamp_candidates+=1
        sid=attrs.get('station_code')
        if sid not in counts: continue
        seen.add(sid)
        for child in node.iter():
            name=child.attrib.get('observation_name')
            if name in DOM_FIELDS:
                counts[sid].add(name)
                unit=child.attrib.get('unit') or child.attrib.get('units')
                unit_candidates.setdefault(sid,{})[name]='MATCHES_DOCUMENTATION' if unit==DOM_FIELDS[name][0] else 'MISSING_OR_UNVERIFIED'
                raw=child.attrib.get('value') or child.text
                try:
                    v=float(raw); number(v)
                    value_candidates.setdefault(sid,{})[name]='FINITE_NUMERIC_CANDIDATE'
                except (TypeError,ValueError):value_candidates.setdefault(sid,{})[name]='MISSING_OR_INVALID'
    # Snapshot only; daily minimum aggregation boundaries undocumented, no inferred values.
    return {'stations_found':sorted(seen),'documented_fields_by_station':{s:sorted(counts[s]) for s in sorted(seen)},'timestamp_attribute_candidates':timestamp_candidates,'unit_candidates':unit_candidates,'value_candidates':value_candidates,'documented_sensor_heights_m':{k:v[1] for k,v in DOM_FIELDS.items()},'schema_status':'STRUCTURE_CANDIDATE' if seen else 'SCHEMA_UNRECOGNIZED','unit_and_height_status':'DOCUMENTATION_ONLY','daily_minimum_interval':'UNVERIFIED','night_minimum_c':None,'snapshot_only':True,'qc_status':'PRELIMINARY'}

def metar(body,window):
    d=decode(body)
    if not isinstance(d,list): raise ValueError('METAR list')
    rows=[]; elevations=set(); locations_set=set(); wrong=0
    for r in d:
        if not isinstance(r,dict) or r.get('icaoId')!='UMKK': wrong+=1; continue
        try:
            lat,lon=number(r['lat']),number(r['lon'])
            if not (54.0<=lat<=55.5 and 19.0<=lon<=23.0): wrong+=1; continue
            locations_set.add((lat,lon))
            if r.get('elev') is not None: elevations.add(number(r['elev']))
            obs=number(r['obsTime']); t=dt.datetime.fromtimestamp(obs,UTC)
            rows.append((iso(t),r.get('temp')))
        except (ValueError,TypeError,OverflowError,OSError,KeyError): wrong+=1
    s=summarize(rows,window,3600,source='NOAA_AWC_METAR',station='UMKK',height_m=None,parameter='air_temperature',unit='C')
    s.update({'reported_elevation_m':sorted(elevations),'reported_coordinates':sorted(locations_set),'unmatched_or_invalid_rows':wrong,'station_geometry_status':'CONSISTENT_CANDIDATE' if len(locations_set)==1 and len(elevations)<=1 else 'UNRESOLVED','sensor_height_status':'UNVERIFIED','quality_status':'CANDIDATE_'+s['quality_status']})
    return s

def public_probe(region,window,transport):
    out={'region':region,'mode':'public_capability','window':window.report(),'key_status':'KEY_NOT_USED','publication_eligible':False}
    if region=='cyprus':
        out['esoh_metadata']=request(transport,ESOH,BASE,metadata)
        if out['esoh_metadata']['transport_status'] in ('RATE_LIMITED','UNAUTHORIZED','FORBIDDEN'):
            out['esoh_locations']={'transport_status':'SKIPPED_PROVIDER_BLOCKED'}
        else:
            out['esoh_locations']=request(transport,ESOH,BASE+'/locations',locations)
        candidates=out['esoh_locations'].get('data',{}).get('cyprus_bbox_candidates',[])
        # one mountain-name match and one other station, not an asserted coastal representative
        picks=[]
        for group in (True,False):
            match=next((x for x in candidates if x['name_matches_mountain']==group),None)
            if match: picks.append(match['station_id'])
        out['esoh_series']={}
        for sid in picks:
            query=u.urlencode({'parameter-name':'air_temperature:*:*:*','level':'1.5/2.0','datetime':iso(window.start)+'/'+iso(window.stop)})
            out['esoh_series'][sid]=request(transport,ESOH,BASE+'/locations/'+sid+'?'+query,lambda b,s=sid:coverage(b,s,window))
            if out['esoh_series'][sid]['transport_status'] in ('RATE_LIMITED','UNAUTHORIZED','FORBIDDEN'): break
        out['dom']=request(transport,DOM,'/AWS/OpenData/CyDoM.xml',dom_snapshot)
    else:
        out['metar']=request(transport,AWC,'/api/site/metar?ids=UMKK&format=json&hours=24',lambda b:metar(b,window))
        out['ghcnh']={'status':'ARCHIVE_SCHEMA_AND_STATION_CROSSWALK_PENDING','wmo_candidate':'26702','icao_candidate':'UMKK','ghcnh_id':None,'night_minimum_c':None}
    out['requests_attempted']=transport.calls
    return out

def ghcnh_local(body, mapping, window):
    """Inspect an explicitly mapped local PSV/CSV extract, never infer a GHCNh ID or QC codes.

    Mapping is a review input, NOT an assertion that the source schema has been verified.
    Raw archive downloads are intentionally not implemented until NOAA crosswalk is established.
    """
    required=('station_column','time_column','temperature_column','qc_column','station_id','temperature_unit','accepted_qc','delimiter')
    if not isinstance(mapping,dict) or any(k not in mapping for k in required): raise ValueError('mapping')
    sid=mapping['station_id']; codes=mapping['accepted_qc']; delimiter=mapping['delimiter']
    if not isinstance(sid,str) or not re.fullmatch(r'[A-Z0-9]{11}',sid) or delimiter not in ('|',',') or not isinstance(codes,list) or not codes or any(not isinstance(x,str) or not x for x in codes): raise ValueError('mapping')
    if mapping['temperature_unit'] not in ('C','°C','Cel','degC','K'): raise ValueError('unit')
    if len(body)>MAX_BODY: raise ValueError('body')
    rows=csv.DictReader(io.StringIO(body.decode('utf-8-sig')),delimiter=delimiter)
    cols=[mapping[k] for k in required[:4]]
    if len(set(cols))!=4 or not rows.fieldnames or len(set(rows.fieldnames))!=len(rows.fieldnames) or not set(cols)<=set(rows.fieldnames): raise ValueError('columns')
    points=[]; rejected=0; others=0
    for row in rows:
        if row.get(cols[0])!=sid: others+=1; continue
        if row.get(cols[3]) not in codes: rejected+=1; continue
        try: points.append((row[cols[1]],float(row[cols[2]])))
        except (ValueError,TypeError): rejected+=1
    r=summarize(points,window,3600,source='NOAA_GHCNh_local_extract',station=sid,height_m=None,parameter='air_temperature',unit=mapping['temperature_unit'])
    r.update({'quality_status':'CANDIDATE_'+r['quality_status'],'rejected_qc_or_value_rows':rejected,'other_station_rows':others,'crosswalk_status':'UNVERIFIED','archive_schema_status':'OPERATOR_MAPPING_UNVERIFIED','publication_eligible':False})
    return r

def key_probe(transport,env):
    if not REVIEWED_GATEWAY_PATH: return {'key_status':'KEY_VALIDITY_UNCONFIRMED','reason':'GATEWAY_ROUTE_NOT_REVIEWED','requests_attempted':0}
    if env.get('GITHUB_ACTIONS')!='true' or env.get('GITHUB_REPOSITORY')!='maximovavs/vaybometer-bot' or env.get('GITHUB_EVENT_NAME')!='workflow_dispatch':
        return {'key_status':'KEY_VALIDITY_UNCONFIRMED','reason':'RUNNER_CONTEXT_BLOCKED','requests_attempted':0}
    key=env.get('METEOGATE_API_KEY')
    if not key: return {'key_status':'KEY_VALIDITY_UNCONFIRMED','reason':'SECRET_UNAVAILABLE','requests_attempted':0}
    if not isinstance(key,str) or not key.isascii() or any(ord(c)<33 or ord(c)>126 for c in key):
        return {'key_status':'KEY_VALIDITY_UNCONFIRMED','reason':'SECRET_FORMAT_INVALID','requests_attempted':0}
    # No credential-bearing response bodies or arbitrary server text ever enter output.
    r=request(transport,GATEWAY,REVIEWED_GATEWAY_PATH,lambda _: {'body_present':True},key=key)
    return {'key_status':'KEY_VALIDITY_UNCONFIRMED','gateway_response':r,'requests_attempted':transport.calls}

def main(argv=None):
    p=argparse.ArgumentParser(); p.add_argument('--mode',choices=('offline','public','key','key-preflight','ghcnh-local'),default='offline'); p.add_argument('--region',choices=('cyprus','kld'),default='cyprus'); p.add_argument('--start');p.add_argument('--end'); p.add_argument('--ack',action='store_true'); p.add_argument('--archive'); p.add_argument('--mapping'); a=p.parse_args(argv)
    if a.mode=='offline': print(json.dumps({'status':'OFFLINE_NO_NETWORK','requests_attempted':0})); return 0
    if a.mode=='key-preflight':
        ready=bool(REVIEWED_GATEWAY_PATH)
        print(json.dumps({'status':'ROUTE_READY' if ready else 'GATEWAY_ROUTE_NOT_REVIEWED','requests_attempted':0})); return 0 if ready else 2
    if not a.ack or (a.mode=='key' and a.region!='cyprus'):
        print(json.dumps({'status':'EXECUTION_BLOCKED','requests_attempted':0})); return 2
    try:
        if a.mode=='key': result=key_probe(Transport(),os.environ)
        elif a.mode=='ghcnh-local':
            if a.region!='kld': raise ValueError('region')
            w=Window(timestamp(a.start),timestamp(a.end),dt.datetime.now(UTC))
            with open(a.archive,'rb') as f: body=f.read(MAX_BODY+1)
            with open(a.mapping,'rb') as f: mapping=decode(f.read(65537))
            result=ghcnh_local(body,mapping,w); result['requests_attempted']=0
        else:
            w=Window(timestamp(a.start),timestamp(a.end),dt.datetime.now(UTC)); result=public_probe(a.region,w,Transport())
        print(json.dumps(result,allow_nan=False,sort_keys=True));return 0
    except Exception:
        print(json.dumps({'status':'FAILED_CLOSED','publication_eligible':False}));return 2

if __name__=='__main__':
    # Hard wall clock budget, in addition to socket timeout and workflow timeout.
    if hasattr(signal,'SIGALRM'):
        def deadline(*_):
            print('{"status":"DEADLINE_EXCEEDED","publication_eligible":false}')
            sys.exit(2)
        signal.signal(signal.SIGALRM,deadline);signal.alarm(90)
    sys.exit(main())
