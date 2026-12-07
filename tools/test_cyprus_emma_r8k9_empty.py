"""K9: replay a genuinely empty historical MeteoAlarm Atom, never an all-clear.

Original 985-byte Atom from both 2026-12-06 captures (21:50 / 21:57 UTC).
MeteoAlarm, terms equivalent to CC BY 4.0, with redistribution requirements
stated in the preserved rights element. Transport timestamps are recorded;
weather post text, negative variants and nonempty Atom envelopes are test-only.
No network, no provider calls, no publication. See K8 for Argos provenance.
"""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
import hashlib
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cyprus_emma_r8i_handoff as H
from cyprus_cap_r8g1_contract import ATOM, CAP, FEED_URL, inspect_captured_pair
from post_safety import sanitize_post_text, split_telegram_text
import test_cyprus_emma_r8k8_argos as K8

AT = f'{{{ATOM}}}'
CT = f'{{{CAP}}}'
FIXTURE = Path(__file__).with_name('fixtures') / 'cyprus_r8k9_empty_atom_original.xml'
DIGEST = '8416df30c6fdb3ed1d11ecf8f4cb0a9414eb0dc02386b64baff7b28e1a2b0143'
# Recorded request start, response receipt and HTTP Date, not today's clock.
CAPTURES = (
    ('2026-12-06T21:50:03.303705+00:00', '2026-12-06T21:50:09.122547+00:00',
     'Sun, 06 Dec 2026 21:50:08 GMT'),
    ('2026-12-06T21:57:24.367231+00:00', '2026-12-06T21:57:25.035898+00:00',
     'Sun, 06 Dec 2026 21:57:24 GMT'),
)
DISCLAIMER = ('⚠️ Статус официальных предупреждений не подтверждён. '
              'Это не означает отсутствия опасности.')
FACT = 'Лимассол: 21/13 °C • ветер 5 м/с • волна 0,4 м'
WARNING = '⚠️ По прогнозу: сильный ветер и гроза в 18:00.'
CAUTION = '🏄 Кайт: не рекомендуется; порывы до 12 м/с (западный ветер, вдоль берега).'
GO = '🏄 SUP / кайт / сёрф: ✅ можно, хорошие условия'
TAGS = '#Кипр #погода'


def original():
    body = FIXTURE.read_bytes()
    assert len(body) == 985 and hashlib.sha256(body).hexdigest() == DIGEST
    return body


def recorded(index=0, body=None):
    start, received, http_date = CAPTURES[index]
    return datetime.fromisoformat(start), dict(
        url=FEED_URL, body=original() if body is None else body,
        status=200, content_type='application/atom+xml',
        http_date=http_date, received_utc=datetime.fromisoformat(received))


def post(mode='morning', marine=GO, *, extra=''):
    title = 'Кипр сегодня' if mode == 'morning' else 'Кипр завтра'
    when = 'сегодня' if mode == 'morning' else 'завтра'
    return '\n'.join(filter(None, (f'<b>🌅 {title}</b>',
        f'✨ VayboMeter {when}: 8.6/10 — комфортно для обычных дел.',
        FACT, WARNING, marine, extra, TAGS)))


class EmptyFeedTests(unittest.TestCase):
    def setUp(self):
        for owner, name in ((socket.socket, 'connect'), (socket.socket, 'connect_ex'),
                            (socket.socket, 'sendto'), (socket, 'getaddrinfo'),
                            (socket, 'create_connection')):
            guard = patch.object(owner, name, side_effect=AssertionError('NETWORK_FORBIDDEN'))
            guard.start()
            self.addCleanup(guard.stop)
        env = patch.dict(os.environ, {'FORMAT_V2':'1', 'FORMAT_V2_MORNING_SPACING':'1'})
        env.start()
        self.addCleanup(env.stop)

    def run_case(self, text, *, mode='morning', index=0, response=None,
                 enabled=True, clock=None, target=None, fetch=None, sanitizer=sanitize_post_text):
        captured, sample = recorded(index)
        clock = captured if clock is None else clock
        if response is not None:
            sample.update(response)
        if target is None:
            target = clock.astimezone(ZoneInfo('Asia/Nicosia')).date()
            if mode == 'evening':
                target += timedelta(days=1)
        calls = []
        def transport(url):
            calls.append(url)
            if fetch is not None:
                return fetch(url)
            self.assertEqual(FEED_URL, url)
            return sample
        base = sanitize_post_text(text).text
        with patch.object(H, '_verified_https_get', transport):
            d = H.prepare_registered_emma_warning_for_publisher(
                final_sanitized_text=base, enabled=enabled, at_utc=clock,
                forecast_date=target, sanitizer=sanitizer)
        return d, calls, base

    def assert_empty(self, d, calls):
        self.assertEqual([FEED_URL], calls)
        self.assertEqual('EMPTY_UNVERIFIED', d.reason)
        self.assertFalse(d.block_publication, d.publisher_text)
        self.assertFalse(d.warning_attached)
        self.assertIsNone(d.expires_utc)
        self.assertEqual(1, d.publisher_text.count(DISCLAIMER))
        self.assertNotIn(K8.MARKER, d.publisher_text)
        self.assertNotIn('источник официальных предупреждений недоступен', d.publisher_text)
        self.assertFalse(H._marine_contradiction(d.publisher_text))
        self.assertNotRegex(d.publisher_text, r'Отлично:|✅ можно|кататься с')
        self.assertFalse(H.warning_overlay_fresh_for_delivery(d, recorded()[0]))
        self.assertTrue(d.publisher_text.endswith(TAGS))
        for fact in (FACT, WARNING):
            self.assertIn(fact, d.publisher_text)
        self.assertNotIn('8.6/10', d.publisher_text)
        self.assertIn('VayboMeter: н/д', d.publisher_text)
        self.assertEqual(d.publisher_text, sanitize_post_text(d.publisher_text).text)
        self.assertEqual([d.publisher_text], split_telegram_text(d.publisher_text))

    def test_original_atom_both_captures_g1_never_authorizes(self):
        for index in range(len(CAPTURES)):
            clock, r = recorded(index)
            source = dict(url=FEED_URL, http_status=200, redirect_followed=False,
                credentials_sent=False, content_type=r['content_type'], sha256=DIGEST,
                received_utc=r['received_utc'].isoformat(),
                http_date_utc=parsedate_to_datetime(r['http_date']).isoformat(), cap_evidence={})
            gate = inspect_captured_pair(atom=r['body'], cap_by_url={}, source=source, at_utc=clock)
            self.assertEqual('EMPTY_UNVERIFIED', gate.reason)
            self.assertEqual('UNKNOWN', gate.state)
            self.assertEqual('NO_POST', gate.publication_action)
            self.assertFalse(any(getattr(gate, flag) for flag in K8.FLAGS))

    def test_acquisition_empty_distinct_from_malformed(self):
        clock, r = recorded()
        with self.assertRaises(H.CaptureRejected) as cm:
            H.acquire_registered_cyprus_pair(at_utc=clock, fetch=lambda url:r)
        self.assertEqual('EMPTY_UNVERIFIED', str(cm.exception))
        with self.assertRaises(H.CaptureRejected) as cm:
            H.acquire_registered_cyprus_pair(at_utc=clock, fetch=lambda url:dict(r,body=b'<broken'))
        self.assertNotEqual('EMPTY_UNVERIFIED', str(cm.exception))

    def test_positive_group_morning_evening_both_original_captures(self):
        for index in range(len(CAPTURES)):
            for mode in ('morning','evening'):
                with self.subTest(index=index,mode=mode):
                    d,calls,_ = self.run_case(post(mode),mode=mode,index=index)
                    self.assert_empty(d,calls)
                    self.assertIn('🏄 SUP / кайт / сёрф: безопасность не подтверждена',d.publisher_text)
                    self.assertNotIn('✅ можно',d.publisher_text)
                    self.assertNotIn('хорошие условия',d.publisher_text)

    def test_neutral_no_marine_morning_evening_preserves_forecast(self):
        for mode in ('morning','evening'):
            with self.subTest(mode=mode):
                d,calls,_ = self.run_case(post(mode,marine=''),mode=mode)
                self.assert_empty(d,calls)
                self.assertNotIn('SUP',d.publisher_text)
                self.assertNotIn('комфортно',d.publisher_text)

    def test_neutralize_only_discrete_sup_clause_and_preserve_every_fact(self):
        line = ('• Ларнака — 🧜‍♂️ SUP: только опытным и короткая сессия • порывы до 12 м/с '
                '(южный ветер, к берегу) • волна 0,6 м • в 18:00 • @Mackenzie.')
        expected = line.replace('только опытным и короткая сессия','безопасность не подтверждена')
        for mode in ('morning','evening'):
            d,calls,_ = self.run_case(post(mode,line),mode=mode)
            self.assert_empty(d,calls)
            self.assertIn(expected,d.publisher_text.splitlines())

    def test_excellent_prefix_keeps_activity_spot_time_measurements(self):
        for activity in ('SUP','Кайт','Сёрф','Винд','Винг'):
            line = (f'• Пафос — 🧜‍♂️ Отлично: {activity} @CoralBay (ENV) • ветер 4 м/с '
                    '• порывы 7 м/с • волна 0,3 м (западный ветер, вдоль берега) • 09:00 • гидрокостюм 3 мм')
            expected = line.replace('Отлично: ','') + '; безопасность не подтверждена'
            with self.subTest(activity=activity):
                d,calls,_ = self.run_case(post('evening',line),mode='evening')
                self.assert_empty(d,calls)
                self.assertIn(expected,d.publisher_text.splitlines())

    def test_surf_windows_preserve_spot_check_and_cautious_other_lines(self):
        line = '• Пафос — 🏄 Серф: есть рабочие окна по волне; проверить конкретный спот.'
        expected = line.replace('есть рабочие окна по волне','безопасность не подтверждена')
        d,calls,_ = self.run_case(post('evening',line,extra=CAUTION),mode='evening')
        self.assert_empty(d,calls)
        self.assertIn(expected,d.publisher_text.splitlines())
        self.assertIn(CAUTION,d.publisher_text.splitlines())

    def test_mixed_warning_and_discrete_go_only_removes_go(self):
        line = '🏄 SUP: ✅ можно кататься; ветер 12 м/с в 18:00; гроза; опасно.'
        d,calls,_ = self.run_case(post(marine=line))
        self.assert_empty(d,calls)
        self.assertIn(line.replace('✅ можно кататься','безопасность не подтверждена'),d.publisher_text.splitlines())

    def test_cautious_and_unknown_lines_unchanged(self):
        for line in (CAUTION, '🏄 SUP: недостаточно данных',
                     '🧜‍♂️ SUP лучше отложить: гроза • волна 0,7 м.',
                     '🏄 Сёрф: безопасность не подтверждена; проверить конкретный спот.'):
            with self.subTest(line=line):
                d,calls,_ = self.run_case(post(marine=line))
                self.assert_empty(d,calls)
                self.assertIn(line,d.publisher_text.splitlines())

    def test_explicit_disclaimer_also_when_score_already_unknown(self):
        text = post(marine=CAUTION).replace('8.6/10 — комфортно для обычных дел.',
                                           'н/д — официальные предупреждения не проверены.')
        d,calls,_ = self.run_case(text)
        self.assertEqual('EMPTY_UNVERIFIED',d.reason)
        self.assertEqual(1,d.publisher_text.count(DISCLAIMER))
        self.assertFalse(d.block_publication)
        self.assertEqual([FEED_URL],calls)
        d2,_,_ = self.run_case(d.publisher_text)
        self.assertEqual(d.publisher_text,d2.publisher_text)

    def test_ambiguous_mixed_fact_or_heading_still_vetoed(self):
        for line in ('🏄 SUP: только опытным при грозе в 18:00',
                     '🏄 Кайт: ✅ можно при порывах 16 м/с',
                     '🏄 Серф: есть рабочие окна по волне при грозе в 18:00.',
                     '🏄 <b>Сёрф</b>\n• Пафос — есть рабочие окна по волне.',
                     '✅ <b>SUP</b>\n• Пафос — катание рекомендуется.',
                     '🏄 SUP: Море сегодня',
                     '🧜‍♂️ Отлично: SUP кататься с 8 до 10',
                     '🏄 SUP: ✅ можно кататься; выходить на воду в 18:00',
                     '🏄 SUP: опасно — ветер 12 м/с; ✅ можно кататься; гроза у Пафоса.',
                     '🧜‍♂️ Отлично: Винд выходить на воду в 18:00',
                     '🧜‍♂️ Отлично: Винг • волна 0,3 м • кататься после 10:00'):
            with self.subTest(line=line):
                d,calls,base = self.run_case(post(marine=line))
                self.assertEqual([FEED_URL],calls)
                self.assertTrue(d.block_publication,d.reason)
                self.assertFalse(d.warning_attached)
                self.assertEqual(base,d.publisher_text)

    def test_all_clear_veto_even_without_marine(self):
        for claim in ('✅ Официальных предупреждений нет', 'Нет действующих предупреждений',
                      'Официальные предупреждения проверены', 'Предупреждения отсутствуют',
                      'Нет <b>официальных</b>&nbsp;предупреждений'):
            with self.subTest(claim=claim):
                d,_,_ = self.run_case(post(marine='',extra=claim))
                self.assertTrue(d.block_publication,d.reason)
                self.assertFalse(d.warning_attached)

    def test_projection_and_sanitizer_fact_loss_remain_veto(self):
        d,_,_ = self.run_case(post(extra='⚠️ Прекрасный день при грозе в 18:00.'))
        self.assertTrue(d.block_publication)
        def drops_fact(s):
            result = sanitize_post_text(s)
            return SimpleNamespace(text=result.text.replace(FACT,''))
        d,_,base = self.run_case(post(),sanitizer=drops_fact)
        self.assertTrue(d.block_publication)
        self.assertEqual(base,d.publisher_text)

    def test_unverified_empty_source_is_not_the_new_fallback(self):
        for label,response in (
                ('http_status',{'status':401}), ('redirect',{'url':'https://example.invalid/'}),
                ('mime',{'content_type':'text/xml'}), ('empty_body',{'body':b''}),
                ('malformed',{'body':b'<broken'}), ('bad_date',{'http_date':'bad date'})):
            with self.subTest(label=label):
                d,calls,base = self.run_case(post(),response=response)
                self.assertEqual([FEED_URL],calls)
                self.assertEqual('UNKNOWN_CAPTURE_FAILED',d.reason)
                self.assertTrue(d.block_publication)
                self.assertEqual(base,d.publisher_text)
        clock,_ = recorded()
        for offset in (-6,6):
            d,_,_ = self.run_case(post(),clock=clock+timedelta(minutes=offset))
            self.assertEqual('UNKNOWN_CAPTURE_FAILED',d.reason)
            self.assertTrue(d.block_publication)

    def test_wrong_country_stale_or_hidden_entry_never_gets_empty_fallback(self):
        for label in ('country','old','future','self','wrong_self_type','author','duplicate_author',
                      'nested_entry','foreign_entry','cap_link','foreign_node','root_attr','utf16','dtd'):
            r = ET.fromstring(original())
            if label == 'country': r.find(AT+'id').text = 'tag:meteoalarm.org,2021-02-19:LT'
            if label == 'old': r.find(AT+'updated').text = '2026-12-06T20:00:00Z'
            if label == 'future': r.find(AT+'updated').text = '2026-12-06T22:30:00Z'
            if label == 'self': r.find(AT+'link[@rel="self"]').set('href','https://example.invalid/')
            if label == 'wrong_self_type': r.find(AT+'link[@rel="self"]').set('type','text/html')
            if label == 'author': r.find(AT+'author/'+AT+'uri').text = 'https://example.invalid/'
            if label == 'duplicate_author': ET.SubElement(r,AT+'author')
            if label == 'nested_entry': ET.SubElement(r.find(AT+'title'),AT+'entry')
            if label == 'foreign_entry': ET.SubElement(r,'entry')
            if label == 'cap_link': ET.SubElement(r,AT+'link',{'type':'application/cap+xml','href':K8.URL})
            if label == 'foreign_node': ET.SubElement(r,CT+'alert')
            if label == 'root_attr': r.set('{http://www.w3.org/XML/1998/namespace}base','https://example.invalid/')
            body = ET.tostring(r,encoding='utf-16' if label=='utf16' else 'utf-8')
            if label == 'dtd': body = b'<!DOCTYPE feed>' + body
            with self.subTest(label=label):
                d,_,base = self.run_case(post(),response={'body':body})
                self.assertEqual('UNKNOWN_CAPTURE_FAILED',d.reason)
                self.assertTrue(d.block_publication)
                self.assertEqual(base,d.publisher_text)

    def test_transport_failure_keeps_existing_outage_path(self):
        def outage(_url):
            raise TimeoutError('TEST_ONLY')
        d,_,_ = self.run_case(post(marine='🏄 SUP: ✅ можно кататься'),fetch=outage)
        self.assertEqual('SOURCE_UNAVAILABLE',d.reason)
        self.assertFalse(d.warning_attached)
        self.assertFalse(d.block_publication)
        self.assertIn('источник официальных предупреждений недоступен',d.publisher_text)

    def nonempty(self, text, *, malformed=False, missing=False, clock=K8.ACTIVE):
        atom,caps,_ = K8.envelope(K8.original(),clock)
        bodies = {FEED_URL:(atom,'application/atom+xml'),K8.URL:(caps[K8.URL],'text/xml')}
        def transport(url):
            body,mime = bodies[url]
            return dict(url=url,body=b'<broken' if malformed and url==K8.URL else body,
                        status=404 if missing and url==K8.URL else 200,content_type=mime,
                        http_date=format_datetime(clock,usegmt=True),received_utc=clock)
        return self.run_case(text,clock=clock,target=K8.TARGET,fetch=transport)

    def test_nonempty_malformed_or_missing_cap_still_vetoed(self):
        for change in ({'malformed':True},{'missing':True}):
            d,calls,base = self.nonempty(post(),**change)
            self.assertEqual([FEED_URL,K8.URL],calls)
            self.assertIn(d.reason,('UNKNOWN_CAPTURE_FAILED','UNKNOWN_OR_UNSUPPORTED_CAP'))
            self.assertTrue(d.block_publication)
            self.assertFalse(d.warning_attached)
            self.assertEqual(base,d.publisher_text)

    def test_active_orange_keeps_warning_and_positive_marine_veto(self):
        d,calls,base = self.nonempty(post())
        self.assertEqual([FEED_URL,K8.URL],calls)
        self.assertEqual('ACTIVE_WARNING_CONFLICTS_WITH_MARINE_GUIDANCE',d.reason)
        self.assertTrue(d.block_publication)
        self.assertEqual(base,d.publisher_text)
        d,calls,_ = self.nonempty(post(marine=CAUTION))
        self.assertEqual([FEED_URL,K8.URL],calls)
        self.assertTrue(d.warning_attached,d.reason)
        self.assertFalse(d.block_publication)
        self.assertEqual(K8.EXPIRES,d.expires_utc)
        self.assertIn(CAUTION,d.publisher_text)
        self.assertEqual(1,d.publisher_text.count(K8.MARKER))
        self.assertIn('Уровень: серьёзная',d.publisher_text)
        first = H.warning_first_for_delivery(d.publisher_text)
        self.assertTrue(H.warning_overlay_survives_telegram_split(first,split_telegram_text(first)))

    def test_off_exact_noop_without_fetch_morning_evening(self):
        for mode in ('morning','evening'):
            d,calls,base = self.run_case(post(mode),mode=mode,enabled=False)
            self.assertEqual([],calls)
            self.assertEqual(base,d.publisher_text)
            self.assertEqual('DISABLED',d.reason)
            self.assertFalse(d.block_publication)
            self.assertFalse(d.warning_attached)

    def test_invalid_forecast_date_is_not_new_positive_path(self):
        d,_,_ = self.run_case(post(),target='2026-12-06')
        self.assertTrue(d.block_publication)
        self.assertFalse(d.warning_attached)


if __name__ == '__main__':
    unittest.main(verbosity=2)
