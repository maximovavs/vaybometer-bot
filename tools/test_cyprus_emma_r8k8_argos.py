"""R8-K8 historical CAP replay, never source authentication or publish permission.

CAP: MeteoAlarm / Republic of Cyprus Department of Meteorology, CC BY 4.0
(https://creativecommons.org/licenses/by/4.0/). Original archive XML bytes,
29 Nov 2026, alertId e2d0d9da-450e-4b09-8858-b3a03d868801. No signed URL or
API key is included. Atom, clock and transport metadata are SYNTHETIC TEST ONLY;
negative CAP mutations are synthetic, never historical documents. No network.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
import hashlib
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cyprus_cap_r8g1_contract import ATOM, CAP, FEED_ID, FEED_URL, inspect_captured_pair

CT, AT = f'{{{CAP}}}', f'{{{ATOM}}}'
FIXTURE = Path(__file__).with_name('fixtures') / 'cyprus_r8k8_argos_original.xml'
DIGEST = '99806e9e8421d2a16c34b73524c32950aed63c30ee0f4576490c04c7f486cbe0'
# Syntactically registered CAP URL, NOT a historical source link. Never fetched.
URL = 'https://feeds.meteoalarm.org/api/v1/warnings/feeds-cyprus/00000000-0000-4000-8000-000000000008'
ISSUED = datetime(2026, 11, 29, 14, 11, 17, tzinfo=timezone.utc)
UPCOMING = datetime(2026, 11, 29, 14, 12, 7, tzinfo=timezone.utc)
ACTIVE = datetime(2026, 11, 30, 10, tzinfo=timezone.utc)
EXPIRES = datetime(2026, 12, 1, 0, 59, 59, tzinfo=timezone.utc)
TARGET = date(2026, 11, 30)
MATCH = 'CAP_MATCH_SENDER_UNVERIFIED_INVENTORY_UNKNOWN'
FLAGS = ('official_warnings_checked', 'clean_verified', 'city_cleared',
         'positive_water_guidance_allowed', 'national_inventory_complete')
BASE = ('<b>Кипр</b>\n⚠️ По прогнозу: сильный ветер\n'
        '🏄 SUP / кайт / сёрф: безопасность не подтверждена\n'
        '✨ VayboMeter: н/д — официальные предупреждения не проверены.\n#Кипр #погода')
MARKER = '⚠️ <b>По данным MeteoAlarm</b>:'


def original():
    raw = FIXTURE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise AssertionError('Original Argos bytes changed')
    return raw


def changed(tag, value, *, one_language=False):
    root = ET.fromstring(original())
    for info in root.findall(CT+'info')[:1 if one_language else None]:
        node = info.find(CT+tag)
        if value is None:
            info.remove(node)
        else:
            node.text = value
    return ET.tostring(root, encoding='utf-8')


def envelope(raw, clock=ACTIVE):
    """SYNTHETIC Atom and claimed transport fields, authentic CAP unchanged."""
    cap = ET.fromstring(raw)
    feed = ET.Element(AT+'feed')
    def add(parent, tag, value):
        ET.SubElement(parent, tag).text = value
    add(feed, AT+'id', FEED_ID)
    add(feed, AT+'updated', clock.isoformat())
    add(feed, AT+'title', 'SYNTHETIC R8-K8 ARGOS TEST ONLY')
    add(feed, AT+'generator', 'MeteoAlarm Producer Server')
    author = ET.SubElement(feed, AT+'author')
    add(author, AT+'name', 'meteoalarm.org')
    add(author, AT+'uri', 'https://meteoalarm.org')
    ET.SubElement(feed, AT+'link', {'rel':'self', 'href':FEED_URL})
    entry = ET.SubElement(feed, AT+'entry')
    add(entry, AT+'id', 'urn:synthetic:r8k8:argos')
    for dst, src in (('identifier','identifier'), ('status','status'),
                     ('message_type','msgType'), ('sent','sent')):
        add(entry, CT+dst, cap.findtext(CT+src))
    add(entry, CT+'event', 'Thunderstorm Orange')
    add(entry, CT+'severity', 'Severe')
    geo = ET.SubElement(entry, CT+'geocode')
    add(geo, AT+'valueName', 'EMMA_ID')
    add(geo, AT+'value', 'CY001')
    ET.SubElement(entry, AT+'link', {'type':'application/cap+xml','href':URL})
    atom = ET.tostring(feed, encoding='utf-8')
    def meta(body, mime):
        return {'sha256':hashlib.sha256(body).hexdigest(), 'http_status':200,
                'redirect_followed':False, 'credentials_sent':False,
                'content_type':mime, 'received_utc':clock.isoformat(),
                'http_date_utc':clock.isoformat()}
    source = dict(meta(atom, 'application/atom+xml'), url=FEED_URL,
                  cap_evidence={URL:meta(raw, 'text/xml')})
    return atom, {URL:raw}, source


class _Offline(unittest.TestCase):
    def setUp(self):
        for owner, name in ((socket.socket,'connect'), (socket.socket,'connect_ex'),
                            (socket.socket,'sendto'), (socket,'getaddrinfo'),
                            (socket,'create_connection')):
            guard = patch.object(owner, name, side_effect=AssertionError('NETWORK_FORBIDDEN'))
            guard.start()
            self.addCleanup(guard.stop)

    def no_authorization(self, result):
        self.assertEqual('UNKNOWN', result.state)
        self.assertEqual('NO_POST', result.publication_action)
        for flag in FLAGS:
            self.assertFalse(getattr(result, flag), flag)


class ArgosContractTests(_Offline):
    def gate(self, raw=None, clock=ACTIVE, *, source_change=None, history=None):
        raw = original() if raw is None else raw
        atom, caps, source = envelope(raw, clock)
        if source_change:
            source_change(source)
        result = inspect_captured_pair(atom=atom, cap_by_url=caps, source=source,
                                       at_utc=clock, history=history)
        self.no_authorization(result)
        return result.reason

    def test_authentic_argos_upcoming_and_active(self):
        for clock in (UPCOMING, ACTIVE):
            with self.subTest(clock=clock):
                self.assertEqual(MATCH, self.gate(clock=clock))

    def test_sent_equal_later_and_missing_effective_preserved(self):
        for value in (ISSUED.isoformat(), (ISSUED+timedelta(seconds=1)).isoformat(), None):
            with self.subTest(value=value):
                self.assertEqual(MATCH, self.gate(changed('effective', value)))

    def test_temporal_guard_boundaries(self):
        for field, value, reason in (
                ('effective', (ISSUED-timedelta(seconds=2)).isoformat(), 'UNKNOWN_CAP_TIME_ORDER'),
                ('effective', (ISSUED-timedelta(seconds=1, microseconds=1)).isoformat(), 'UNKNOWN_CAP_TIME_ORDER'),
                ('effective', '2026-11-30T11:00:01+02:00', 'UNKNOWN_CAP_TIME_ORDER'),
                ('onset', (ISSUED-timedelta(seconds=1)).isoformat(), 'UNKNOWN_CAP_TIME_ORDER'),
                ('expires', '2026-11-30T11:00:00+02:00', 'UNKNOWN_CAP_TIME_ORDER'),
                ('effective', 'not-a-time', 'UNKNOWN_CAP_TIME_WINDOW'),
                ('effective', '2026-11-29T16:11:16', 'UNKNOWN_CAP_TIME_WINDOW'),
                ('onset', None, 'UNKNOWN_CAP_TIME_WINDOW'),
                ('expires', None, 'UNKNOWN_CAP_TIME_WINDOW')):
            with self.subTest(field=field, value=value):
                self.assertEqual(reason, self.gate(changed(field, value)))

    def test_source_freshness_and_integrity_unchanged(self):
        stale = (ACTIVE-timedelta(minutes=31)).isoformat()
        for change, reason in (
            (lambda s:s.update(received_utc=stale, http_date_utc=stale), 'UNKNOWN_SOURCE_FRESHNESS'),
            (lambda s:s['cap_evidence'][URL].update(received_utc=stale,http_date_utc=stale), 'UNKNOWN_CAP_SOURCE_FRESHNESS'),
            (lambda s:s['cap_evidence'][URL].update(sha256='0'*64), 'UNKNOWN_CAP_SOURCE_PROVENANCE'),
            (lambda s:s.update(url='https://example.invalid/'), 'UNKNOWN_SOURCE_URL'),
            (lambda s:s.update(credentials_sent=True), 'UNKNOWN_SOURCE_TRANSPORT')):
            with self.subTest(reason=reason):
                self.assertEqual(reason, self.gate(source_change=change))
        self.assertEqual('UNKNOWN_CAP_FUTURE_SENT', self.gate(clock=ISSUED-timedelta(minutes=6)))

    def test_update_cancel_do_not_gain_tolerance(self):
        for kind in ('Update','Cancel'):
            root = ET.fromstring(original())
            root.find(CT+'msgType').text = kind
            raw = ET.tostring(root, encoding='utf-8')
            self.assertEqual('UNKNOWN_UNRESOLVED_REFERENCES', self.gate(raw))
            sender = root.findtext(CT+'sender')
            old = ISSUED-timedelta(hours=1)
            ET.SubElement(root, CT+'references').text = f'{sender},TEST-OLD,{old.isoformat()}'
            raw = ET.tostring(root, encoding='utf-8')
            self.assertEqual('UNKNOWN_CAP_TIME_ORDER', self.gate(raw, history={(sender,'TEST-OLD',old.isoformat()):{}}))


class ArgosPreviewTests(_Offline):
    def preview(self, raw=None, clock=ACTIVE, target=TARGET):
        from cyprus_emma_pipeline_r8h6 import guarded_preview_warning_capture
        atom, caps, source = envelope(original() if raw is None else raw, clock)
        result = guarded_preview_warning_capture(atom=atom, cap_by_url=caps, source=source,
                                                at_utc=clock, forecast_date=target)
        for flag in FLAGS:
            self.assertFalse(getattr(result, flag), flag)
        self.assertEqual('NO_POST', result.publication_action)
        return result

    def test_bilingual_orange_single_national_warning(self):
        for clock, phase in ((UPCOMING,'ожидается'), (ACTIVE,'действует')):
            with self.subTest(phase=phase):
                result = self.preview(clock=clock)
                self.assertEqual('R8H6_EVENT_TAXONOMY_OK_OFFLINE', result.reason)
                self.assertEqual('OFFLINE_OBSERVED_ALERT_CANDIDATE', result.classification)
                self.assertEqual(1, result.text.count(MARKER))
                self.assertIn('Cyprus', result.text)
                self.assertIn('предупреждение о грозах', result.text)
                self.assertIn('Уровень: серьёзная', result.text)
                self.assertIn(phase, result.text)
                self.assertIn('30.11 11:00–01.12 02:59', result.text)
                from cyprus_emma_preview_r8h5 import _select_display_info, _awareness_codes
                info = _select_display_info(ET.fromstring(original()))
                self.assertEqual('en-GB', info.findtext(CT+'language'))
                self.assertEqual({'awareness_type':'3; Thunderstorm', 'awareness_level':'3; orange; Severe'}, _awareness_codes(info))

    def test_expired_or_out_of_target_never_preview(self):
        for clock, target in ((EXPIRES,date(2026,12,1)), (ACTIVE,date(2026,12,2))):
            result = self.preview(clock=clock,target=target)
            self.assertEqual('UNKNOWN_NO_RELEVANT_ACTIVE_ALERT', result.reason)
            self.assertFalse(result.text)

    def test_language_geography_colour_and_time_mismatch_veto(self):
        for mode in ('language','geography','colour','effective','extra_info'):
            root = ET.fromstring(original())
            el = root.findall(CT+'info')[0]
            if mode == 'language': el.find(CT+'language').text = 'tr-TR'
            if mode == 'geography': el.find(CT+'area/'+CT+'areaDesc').text = 'Paphos only'
            if mode == 'colour': el.findall(CT+'parameter')[1].find(CT+'value').text = '2; yellow; Moderate'
            if mode == 'effective': el.find(CT+'effective').text = ISSUED.isoformat()
            if mode == 'extra_info': root.append(ET.fromstring(ET.tostring(el)))
            with self.subTest(mode=mode):
                result = self.preview(ET.tostring(root,encoding='utf-8'))
                self.assertEqual('UNKNOWN_MULTILINGUAL_OR_MULTIPLE_INFO', result.reason)
                self.assertFalse(result.text)


class ArgosPublisherTests(_Offline):
    def run_publisher(self, base=BASE, enabled=True, clock=ACTIVE, target=TARGET):
        import cyprus_emma_r8i_handoff as H
        from post_safety import sanitize_post_text
        atom, caps, source = envelope(original(), clock)
        # Same mocked fetch seam as existing K3/K4 tests. Raw CAP is not reserialized.
        bodies = {FEED_URL:(atom,'application/atom+xml'), URL:(caps[URL],'text/xml')}
        calls = []
        def fetch(url):
            calls.append(url)
            body,mime = bodies[url]
            return dict(url=url,body=body,status=200,content_type=mime,
                        http_date=format_datetime(clock,usegmt=True),received_utc=clock)
        with patch.object(H,'_verified_https_get',fetch):
            result = H.prepare_registered_emma_warning_for_publisher(
                final_sanitized_text=base, enabled=enabled, at_utc=clock,
                forecast_date=target, sanitizer=sanitize_post_text)
        return result, calls

    def test_warning_attaches_once_and_off_is_exact_noop(self):
        d,calls = self.run_publisher(enabled=False)
        self.assertEqual(BASE,d.publisher_text)
        self.assertEqual([],calls)
        self.assertFalse(d.warning_attached)
        self.assertFalse(d.block_publication)
        d,calls = self.run_publisher()
        self.assertEqual([FEED_URL,URL],calls)
        self.assertTrue(d.warning_attached,d.reason)
        self.assertFalse(d.block_publication)
        self.assertEqual(1,d.publisher_text.count(MARKER))
        self.assertEqual(EXPIRES,d.expires_utc)
        self.assertIn('безопасность не подтверждена',d.publisher_text)
        self.assertIn('⚠️ По прогнозу: сильный ветер',d.publisher_text)
        self.assertEqual(1,d.publisher_text.count('Данные: MeteoAlarm, CC BY 4.0'))
        import cyprus_emma_r8i_handoff as H
        from post_safety import split_telegram_text
        first = H.warning_first_for_delivery(d.publisher_text)
        self.assertIsNotNone(first)
        self.assertTrue(H.warning_overlay_survives_telegram_split(first, split_telegram_text(first)))
        self.assertTrue(H.warning_overlay_fresh_for_delivery(d, ACTIVE))
        self.assertFalse(H.warning_overlay_fresh_for_delivery(d, EXPIRES-timedelta(minutes=1)))

    def test_review_only_handoff_never_claims_authorization(self):
        import cyprus_emma_r8i_handoff as H
        from post_safety import sanitize_post_text
        atom, caps, source = envelope(original())
        d = H.inspect_offline_capture(final_sanitized_text=BASE, atom=atom, cap_by_url=caps,
                                     source=source, at_utc=ACTIVE, forecast_date=TARGET,
                                     sanitizer=sanitize_post_text, attribute_translation=True)
        self.no_authorization(d)
        self.assertEqual('CAP_SENDER_AND_SOURCE_UNVERIFIED', d.reason)
        self.assertEqual(BASE, d.publisher_text)
        self.assertEqual(1, d.offline_candidate.count(MARKER))

    def test_active_warning_vetoes_positive_marine(self):
        unsafe = BASE.replace('безопасность не подтверждена','✅ можно кататься')
        d,_ = self.run_publisher(base=unsafe)
        self.assertTrue(d.block_publication)
        self.assertFalse(d.warning_attached)
        self.assertEqual('ACTIVE_WARNING_CONFLICTS_WITH_MARINE_GUIDANCE',d.reason)

    def test_near_expiry_and_expired_fail_closed(self):
        near = EXPIRES-timedelta(minutes=14)
        d,_ = self.run_publisher(clock=near,target=date(2026,12,1))
        self.assertFalse(d.warning_attached)
        self.assertTrue(d.block_publication)
        self.assertEqual('CAP_NEAR_EXPIRY',d.reason)
        d,_ = self.run_publisher(clock=EXPIRES,target=date(2026,12,1))
        self.assertFalse(d.warning_attached)
        self.assertNotIn(MARKER,d.publisher_text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
