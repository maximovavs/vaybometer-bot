"""R4 design prototype only. No I/O, provider access, or publisher integration.

Input contract: unmodified hourly Open-Meteo forecast response requested with
UTC/GMT timezone, timeformat=unixtime, temperature_unit=celsius, and
hourly=temperature_2m. Capture metadata supplied by a trusted caller is not
itself proof of provider identity. This module does not qualify a site/model.
"""
from datetime import datetime, timezone
import math

UTC = timezone.utc


def _utc_epoch(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('aware datetime required')
    return value.astimezone(UTC).timestamp()


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def diagnose(raw, *, start, end, as_of, retrieved_at, max_age_seconds):
    """Strict [start,end) hourly sample minimum, never a true nightly extreme.

    Window and maximum capture age are explicit review inputs, not production
    defaults. Requires the complete interval to be future at as_of. Reports
    model samples only; no risk clearance, no inferred source run time.
    """
    result = dict(data_kind='forecast_candidate', quality_status='UNQUALIFIED',
                  reason=None, forecast_sample_min_c=None, sample_count=0,
                  expected_samples=None, night_minimum_c=None,
                  road_ice_status='UNKNOWN', frost_status='UNKNOWN',
                  publication_eligible=False, air_freezing_signal='UNKNOWN',
                  site_status='UNVERIFIED', model_run_status='UNVERIFIED')

    def reject(reason):
        return {**result, 'reason': reason}

    try:
        s, e, a, r = map(_utc_epoch, (start, end, as_of, retrieved_at))
        if not (s % 3600 == e % 3600 == 0 and 4*3600 <= e-s <= 20*3600 and a <= s):
            return reject('WINDOW_INVALID_OR_NOT_FUTURE')
        result['expected_samples'] = int((e-s)//3600)
        if type(max_age_seconds) is not int or max_age_seconds <= 0 or not 0 <= a-r <= max_age_seconds:
            return reject('CAPTURE_FRESHNESS_UNVERIFIED')
        if not isinstance(raw, dict) or raw.get('error') or raw.get('timezone') not in ('GMT','UTC','Etc/UTC','Etc/GMT') or type(raw.get('utc_offset_seconds')) is not int or raw['utc_offset_seconds'] != 0:
            return reject('UTC_RESPONSE_REQUIRED')
        lat, lon, elev = (raw.get(k) for k in ('latitude','longitude','elevation'))
        if not all(_number(v) for v in (lat,lon,elev)) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return reject('GRID_METADATA_MISSING_OR_INVALID')
        units, hourly = raw.get('hourly_units'), raw.get('hourly')
        if not isinstance(units, dict) or units.get('temperature_2m') != '°C' or units.get('time') != 'unixtime':
            return reject('UNITS_UNVERIFIED')
        if not isinstance(hourly, dict):
            return reject('HOURLY_MISSING')
        ts, vals = hourly.get('time'), hourly.get('temperature_2m')
        if not isinstance(ts,list) or not isinstance(vals,list) or len(ts)!=len(vals) or not ts:
            return reject('ARRAY_SHAPE_INVALID')
        if any(type(t) is not int or t%3600 != 0 for t in ts) or any(b<=a for a,b in zip(ts,ts[1:])):
            return reject('TIME_GRID_INVALID_OR_DUPLICATED')
        selected = [(t,v) for t,v in zip(ts,vals) if s <= t < e]
        if [t for t,_ in selected] != list(range(int(s),int(e),3600)):
            return reject('WINDOW_COVERAGE_INCOMPLETE')
        if any(not _number(v) or not -90 <= v <= 65 for _,v in selected):
            return reject('TEMPERATURE_INVALID_OR_MISSING')
        minimum = min(v for _,v in selected)
        result.update(quality_status='DOCUMENTED_SCHEMA_CANDIDATE', reason=None,
                      forecast_sample_min_c=minimum, sample_count=len(selected),
                      grid_latitude=lat, grid_longitude=lon, grid_elevation_m=elev,
                      air_freezing_signal='PRESENT_IN_SAMPLES' if minimum<=0 else 'NOT_SEEN_IN_SAMPLES')
        return result
    except (ValueError,TypeError,OverflowError,OSError):
        return reject('INPUT_INVALID')


# R5: pure capture adapter; the R4 kernel above is preserved verbatim.
from datetime import date, time, timedelta
import hashlib
import json
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

_CAPTURE_LIMIT = 8 * 1024 * 1024  # existing diagnostic body limit
_REQUEST_COORDINATES = ('34.916', '32.823')  # reviewed Troodos point


def _strict_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('duplicate JSON key')
        obj[key] = value
    return obj


def _invalid_constant(_):
    raise ValueError('nonfinite JSON constant')


def _capture_reject(reason):
    return dict(data_kind='forecast_candidate', quality_status='UNQUALIFIED',
                reason=reason, forecast_sample_min_c=None, sample_count=0,
                expected_samples=None, night_minimum_c=None,
                road_ice_status='UNKNOWN', frost_status='UNKNOWN',
                publication_eligible=False, air_freezing_signal='UNKNOWN',
                site_status='UNVERIFIED', model_run_status='UNVERIFIED')


def diagnose_capture(raw_body, *, capture, night_date, as_of, max_age_seconds):
    """Replay original capture bytes for a Troodos night starting on night_date.

    18:00–09:00 Asia/Nicosia is the reviewed diagnostic convention only.
    Derive both endpoints in civil time, then calculate in UTC, including DST.
    The capture record is caller-supplied evidence, not cryptographic proof of
    provider identity. Freshness refers to retrieval, never the model run.
    No I/O, network, daily fallback, or operational risk clearance.
    """
    try:
        if type(night_date) is not date:
            return _capture_reject('NIGHT_DATE_INVALID')
        tz = ZoneInfo('Asia/Nicosia')
        start = datetime.combine(night_date, time(18), tzinfo=tz).astimezone(UTC)
        end = datetime.combine(night_date + timedelta(days=1), time(9), tzinfo=tz).astimezone(UTC)
        as_of_epoch = _utc_epoch(as_of)
        if not isinstance(capture, dict) or type(raw_body) is not bytes or not 0 < len(raw_body) <= _CAPTURE_LIMIT:
            return _capture_reject('CAPTURE_MISSING_OR_INVALID')
        digest = hashlib.sha256(raw_body).hexdigest()
        if (type(capture.get('body_bytes')) is not int or capture['body_bytes'] != len(raw_body)
                or capture.get('body_sha256') != digest):
            return _capture_reject('CAPTURE_INTEGRITY_MISMATCH')
        if (capture.get('status') != 'CAPTURED' or capture.get('method') != 'GET'
                or type(capture.get('http_status')) is not int or capture['http_status'] != 200
                or capture.get('tls_connected') is not True or capture.get('body_complete') is not True
                or capture.get('credentials_used') is not False
                or any(type(capture.get(k)) is not int or capture[k] != v for k,v in
                       (('get_invocations',1),('retries',0),('redirects_followed',0)))
                or capture.get('capture_basis') != 'http.client HTTP entity bytes, not packet trace'
                or capture.get('content_encoding') != 'identity'
                or (capture.get('declared_content_length') is not None and
                    (type(capture['declared_content_length']) is not int or capture['declared_content_length'] != len(raw_body)))
                or not isinstance(capture.get('content_type'), str)
                or capture['content_type'].split(';',1)[0].strip().lower() != 'application/json'):
            return _capture_reject('CAPTURE_TRANSPORT_UNVERIFIED')
        if not isinstance(capture.get('url'), str):
            return _capture_reject('REQUEST_CONTRACT_MISMATCH')
        url = urlsplit(capture['url'])
        query = parse_qsl(url.query, strict_parsing=True, max_num_fields=8)
        expected = dict(latitude=_REQUEST_COORDINATES[0], longitude=_REQUEST_COORDINATES[1],
                        hourly='temperature_2m', timezone='GMT', timeformat='unixtime',
                        temperature_unit='celsius', start_date=start.date().isoformat(),
                        end_date=end.date().isoformat())
        if ((url.scheme,url.netloc,url.path,url.fragment) != ('https','api.open-meteo.com','/v1/forecast','')
                or len(query) != len(expected) or dict(query) != expected):
            return _capture_reject('REQUEST_CONTRACT_MISMATCH')
        requested, headers, retrieved = (datetime.fromisoformat(capture[k]) for k in
            ('request_started_at_utc','headers_received_at_utc','retrieved_at_utc'))
        if any(t.utcoffset() != timedelta(0) for t in (requested, headers, retrieved)):
            return _capture_reject('CAPTURE_TIME_UNVERIFIED')
        if not _utc_epoch(requested) <= _utc_epoch(headers) <= _utc_epoch(retrieved) <= as_of_epoch:
            return _capture_reject('CAPTURE_TIME_UNVERIFIED')
        raw = json.loads(raw_body.decode('utf-8'), object_pairs_hook=_strict_object,
                         parse_constant=_invalid_constant)
        if not isinstance(raw, dict) or raw.get('error') or raw.get('reason'):
            return _capture_reject('RESPONSE_INVALID')
        # Same broad Cyprus bounding box used by the existing capability probe.
        # Not a new hazard threshold or a claim of mountain/road representativeness.
        lat, lon = raw.get('latitude'), raw.get('longitude')
        if not (_number(lat) and _number(lon) and 34.5 <= lat <= 35.8 and 32.0 <= lon <= 35.0):
            return _capture_reject('GRID_OUTSIDE_CYPRUS_OR_INVALID')
        result = diagnose(raw, start=start, end=end, as_of=as_of,
                          retrieved_at=retrieved, max_age_seconds=max_age_seconds)
        return {**result, 'source_id':'open-meteo', 'source_body_sha256':digest,
                'source_status':'CALLER_CAPTURE_RECORD_ONLY', 'source_url':capture['url'],
                'capture_retrieved_at_utc':retrieved.isoformat(),
                'capture_age_seconds':as_of_epoch-_utc_epoch(retrieved), 'model_run_time':None,
                'requested_site':'Troodos', 'requested_latitude':float(_REQUEST_COORDINATES[0]),
                'requested_longitude':float(_REQUEST_COORDINATES[1]),
                'window_timezone':'Asia/Nicosia', 'window_start_utc':start.isoformat(),
                'window_end_utc':end.isoformat(), 'window_basis':'DIAGNOSTIC_18_TO_09_HALF_OPEN'}
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,OSError,RecursionError):
        return _capture_reject('CAPTURE_OR_INPUT_INVALID')
