"""K9-R3 targeted replay. Historical Atom and Argos CAP, synthetic clocks for
Argos and forecast texts. FORMAT_V2 fixtures are read from the existing suite,
not imported (that suite installs stubs). Network always denied by K9 setup.
"""
from __future__ import annotations

import ast
from http.client import IncompleteRead
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import test_cyprus_emma_r8k9_empty as K9
import test_cyprus_emma_r8k8_argos as K8
from post_safety import sanitize_post_text, split_telegram_text

H = K9.H
ROOT = Path(__file__).resolve().parents[1]
GROUP = 'Кайт/Винг/Винд; Сёрф'
DIRECTION = 'западный ветер, вдоль берега'
GO_LINE = f'🧜‍♂️ Отлично: {GROUP} ({DIRECTION})'
ALL_CLEAR = (
    'Официальных предупреждений нет', 'Предупреждений на завтра нет',
    'Нет активных предупреждений', 'Предупреждения отсутствуют',
    'Предупре<b>ждений</b> нет', '&#1055;редупреждений нет',
    'Предупреждений: нет', 'Без предупреждений, день спокойный',
    'Опасных явлений не ожидается', 'Никаких предупреждений — всё спокойно',
    'No warnings issued', 'Предупреждений   нет',
    'Жёлтых и оранжевых предупреждений нет',
    'Официальные предупреждения проверены', 'Нет <b>официальных</b>&nbsp;предупреждений',
    'Предупреждения — не действуют', 'Предупреждений\nнет',
)
DENIALS = (
    K9.DISCLAIMER,
    'Официальные предупреждения не проверены.',
    'Отсутствие предупреждений не подтверждено.',
    'Нельзя утверждать, что предупреждений нет.',
    'Не подтверждено, что предупреждений нет.',
    '⚠️ Не подтверждено, что «предупреждений нет».',
    'Нельзя утверждать, что «No warnings issued».',
    'Нет подтверждения, что предупреждений нет.',
    'Не следует считать, что опасных явлений не ожидается.',
    'По прогнозу дождя не ожидается; возможна гроза в 18:00.',
)


def outage(_url):
    raise TimeoutError('TEST_ONLY')


def fixtures():
    source = (ROOT / 'tools/test_format_v2_cy.py').read_text(encoding='utf-8')
    names = {'GROUPED_WATER_SPORTS_EVENING', 'SURF_CARRY_OVER_EVENING'}
    result = {target.id: ast.literal_eval(node.value)
              for node in ast.parse(source).body
              if isinstance(node, ast.Assign) and len(node.targets) == 1
              for target in node.targets if isinstance(target, ast.Name) and target.id in names}
    assert set(result) == names
    return result


class R3ReliabilityTests(unittest.TestCase):
    setUp = K9.EmptyFeedTests.setUp
    run_case = K9.EmptyFeedTests.run_case
    nonempty = K9.EmptyFeedTests.nonempty
    assert_empty = K9.EmptyFeedTests.assert_empty

    def assert_no_warning(self, d, reason):
        self.assertEqual(reason, d.reason)
        self.assertFalse(d.warning_attached)
        self.assertFalse(d.block_publication, d.publisher_text)
        self.assertIsNone(d.expires_utc)
        self.assertFalse(H._marine_contradiction(d.publisher_text, outage=reason == 'SOURCE_UNAVAILABLE'))

    def assert_veto(self, d):
        self.assertTrue(d.block_publication, d)
        self.assertFalse(d.warning_attached, d)
        self.assertIsNone(d.expires_utc)

    def test_existing_outage_fixture_contract(self):
        # Same assertions as the previously failing handoff test. Retain the
        # old identity seam as well as running the real sanitizer below.
        for name, text in fixtures().items():
            clock, _ = K9.recorded()
            with self.subTest(name=name), patch.object(H, '_verified_https_get', outage):
                d = H.prepare_registered_emma_warning_for_publisher(
                    final_sanitized_text=text, enabled=True, at_utc=clock,
                    forecast_date=K8.TARGET, sanitizer=lambda s: SimpleNamespace(text=s))
                self.assert_no_warning(d, 'SOURCE_UNAVAILABLE')
                self.assertNotIn('🧜‍♂️ Отлично:', d.publisher_text)
                self.assertEqual(text.count('🧜‍♂️ Отлично:'),
                                 d.publisher_text.count('По прогнозу: ' + DIRECTION + '.'))
                if name == 'GROUPED_WATER_SPORTS_EVENING':
                    self.assertIn('SUP лучше отложить: порывы до 15 м/с', d.publisher_text)
                    self.assertIn(GROUP, d.publisher_text)

    def test_grouped_real_fixture_both_original_captures_and_modes(self):
        text = fixtures()['GROUPED_WATER_SPORTS_EVENING']
        for v2 in ('0', '1'):
            with patch.dict(os.environ, {'FORMAT_V2': v2}):
                for index in range(len(K9.CAPTURES)):
                    for mode in ('morning', 'evening'):
                        for source, fetch in (('EMPTY_UNVERIFIED', None), ('SOURCE_UNAVAILABLE', outage)):
                            with self.subTest(v2=v2, index=index, mode=mode, source=source):
                                d, calls, base = self.run_case(text, index=index, mode=mode, fetch=fetch)
                                self.assert_no_warning(d, source)
                                self.assertEqual([H.FEED_URL], calls)
                                self.assertIn(GROUP, d.publisher_text)
                                self.assertIn(DIRECTION, d.publisher_text)
                                self.assertNotIn('Отлично:', d.publisher_text)
                                self.assertNotIn('короткая сессия', d.publisher_text)
                                self.assertIn('порывы до 12 м/с (южный ветер, к берегу)', d.publisher_text)
                                self.assertIn('SUP лучше отложить: порывы до 15 м/с (' + DIRECTION + ').', d.publisher_text)
                                for line in base.splitlines():
                                    if line.startswith(('Ларнака:', 'Пафос:', 'Никосия:', '🌅 Рассвет', '🌕 Полнолуние', '#')):
                                        self.assertIn(line, d.publisher_text.splitlines())
                                self.assertEqual(d.publisher_text, sanitize_post_text(d.publisher_text).text)
                                self.assertEqual([d.publisher_text], split_telegram_text(d.publisher_text))
                                if source == 'EMPTY_UNVERIFIED':
                                    self.assertEqual(1, d.publisher_text.count(K9.DISCLAIMER))

    def test_grouped_fact_suffix_is_not_summarized(self):
        for labels in (GROUP, 'Кайт/Сёрф', 'Винг / Винд', 'Сёрф; Кайт'):
            line = (f'• Пафос — 🧜‍♂️ Отлично: {labels} @CoralBay (ENV) • ветер 4 м/с '
                    f'• порывы до 7 м/с • волна 0,3 м ({DIRECTION}) • 09:00 '
                    '• гидрокостюм 3/2 мм • гроза • проверить конкретный спот')
            expected = line.replace('Отлично: ', '') + '; безопасность не подтверждена'
            for source, fetch in (('EMPTY_UNVERIFIED', None), ('SOURCE_UNAVAILABLE', outage)):
                with self.subTest(labels=labels, source=source):
                    d, _, _ = self.run_case(K9.post('evening', line, extra=K9.CAUTION),
                                             mode='evening', fetch=fetch)
                    self.assert_no_warning(d, source)
                    self.assertIn(expected, d.publisher_text.splitlines())
                    for fact in (K9.FACT, K9.WARNING, K9.CAUTION):
                        self.assertIn(fact, d.publisher_text.splitlines())

    def test_unknown_grouped_templates_veto_without_lossy_summary(self):
        for line in (
            f'🧜‍♂️ Отлично: {GROUP} (None/offshore)',
            f'🧜‍♂️ Отлично: {GROUP} при грозе в 18:00 у Пафоса; волна 0,3 м',
            '🧜‍♂️ Отлично: Кайт/Сёрф при грозе в 18:00 у Пафоса; волна 0,3 м',
            '🧜‍♂️ Отлично: Кайт/неизвестный спорт • ветер 4 м/с',
            '🧜‍♂️ Отлично: Кайт; неизвестный спорт • ветер 4 м/с',
            f'🧜‍♂️ Отлично: {GROUP} • волна 0,3 м • кататься после 10:00',
        ):
            for fetch in (None, outage):
                with self.subTest(line=line, outage=fetch is not None):
                    d, _, base = self.run_case(K9.post(marine=line), fetch=fetch)
                    self.assert_veto(d)
                    self.assertIn(line, base.splitlines())
                    self.assertIn(line, d.publisher_text.splitlines())

    def test_legacy_outage_window_and_spot_never_silently_disappear(self):
        # Independently found legacy loss in the falsification corpus. This
        # bare time range is a proposed activity window, not a proven fact;
        # don't relabel it as a safe forecast window to rescue publication.
        for line in ('🏄 Сёрф: можно 10:00–13:00 @Governors_Beach',
                     '🏄 Кайт: можно у @CoralBay после 10:00'):
            with self.subTest(line=line):
                d, _, base = self.run_case(K9.post(marine=line), fetch=outage)
                self.assert_veto(d)
                self.assertIn(line, base.splitlines())
                self.assertIn(line, d.publisher_text.splitlines())
        # Recognized fact-only suffixes can be kept exactly instead of blocking.
        line = '🏄 SUP: можно; ветер 5 м/с в 14:00; @CoralBay'
        d, _, _ = self.run_case(K9.post(marine=line), fetch=outage)
        self.assert_no_warning(d, 'SOURCE_UNAVAILABLE')
        self.assertIn(line.replace('можно', 'безопасность не подтверждена'), d.publisher_text.splitlines())

    def test_grouped_active_and_malformed_do_not_neutralize(self):
        text = K9.post(marine=GO_LINE)
        for change in ({}, {'malformed': True}, {'missing': True}):
            with self.subTest(change=change):
                d, calls, base = self.nonempty(text, **change)
                self.assert_veto(d)
                self.assertEqual(base, d.publisher_text)
                self.assertEqual([H.FEED_URL, K8.URL], calls)

    def test_linked_cap_http_failure_is_incomplete_not_empty_or_feed_outage(self):
        clock = K8.ACTIVE
        atom, _, _ = K8.envelope(K8.original(), clock)
        from email.utils import format_datetime
        for exception in (HTTPError(K8.URL, 404, 'Not Found', {}, None),
                          URLError('offline test'), TimeoutError('offline test'),
                          IncompleteRead(b'<alert>', 99)):
            def fetch(url):
                if url == H.FEED_URL:
                    return dict(url=url, body=atom, status=200,
                                content_type='application/atom+xml',
                                http_date=format_datetime(clock, usegmt=True), received_utc=clock)
                self.assertEqual(K8.URL, url)
                raise exception
            with self.subTest(exception=type(exception).__name__):
                d, calls, base = self.run_case(K9.post(marine=GO_LINE), clock=clock,
                                                target=K8.TARGET, fetch=fetch)
                self.assert_veto(d)
                self.assertEqual('UNKNOWN_CAPTURE_FAILED', d.reason)
                self.assertEqual([H.FEED_URL, K8.URL], calls)
                self.assertEqual(base, d.publisher_text)

    def test_all_clear_all_on_paths_and_off(self):
        for claim in ALL_CLEAR:
            for mode in ('morning', 'evening'):
                for v2 in ('0', '1'):
                    with self.subTest(claim=claim, mode=mode, v2=v2), patch.dict(os.environ, {'FORMAT_V2': v2}):
                        text = K9.post(mode, marine='', extra=claim)
                        for d, _, base in (self.run_case(text, mode=mode),
                                           self.run_case(text, mode=mode, fetch=outage),
                                           self.run_case(text, mode=mode, response={'body': b'<broken'}),
                                           self.nonempty(text), self.nonempty(text, malformed=True),
                                           self.nonempty(text, missing=True), self.nonempty(text, clock=K8.UPCOMING)):
                            self.assert_veto(d)
                            self.assertEqual(base, d.publisher_text)
                        off, calls, base = self.run_case(text, mode=mode, enabled=False)
                        self.assertEqual([], calls)
                        self.assertEqual('DISABLED', off.reason)
                        self.assertEqual(base, off.publisher_text)
                        self.assertFalse(off.block_publication)

    def test_correct_denials_and_caution_preserved(self):
        for claim in DENIALS:
            text = K9.post(marine=K9.CAUTION, extra=claim)
            with self.subTest(claim=claim):
                for d, _, base in (self.run_case(text), self.run_case(text, fetch=outage),
                                   self.nonempty(text)):
                    self.assertFalse(d.block_publication, d)
                    self.assertIn(claim, base.splitlines())
                    self.assertIn(claim, d.publisher_text.splitlines())
                    self.assertIn(K9.WARNING, d.publisher_text.splitlines())
                    self.assertIn(K9.CAUTION, d.publisher_text.splitlines())

    def test_denial_does_not_hide_independent_all_clear(self):
        for claim in ('Нельзя утверждать, что предупреждений нет. Но предупреждений нет.',
                      'Нельзя утверждать, что предупреждений нет; без предупреждений.',
                      'Нельзя утверждать, что предупреждений нет, но предупреждений нет.',
                      'Не подтверждено, что предупреждений нет.\nNo warnings issued',
                      K9.DISCLAIMER + ' Предупреждений: нет'):
            with self.subTest(claim=claim):
                self.assert_veto(self.nonempty(K9.post(marine='', extra=claim))[0])
                self.assert_veto(self.run_case(K9.post(marine='', extra=claim))[0])

    def test_final_active_candidate_cannot_add_all_clear(self):
        # H6 allows extra lines if its original text and warning stay intact.
        # Independently veto a contradictory addition in the final candidate.
        def adds_claim(text):
            result = sanitize_post_text(text)
            if K8.MARKER in result.text:
                return SimpleNamespace(text=result.text + '\nNo warnings issued')
            return result
        clock = K8.ACTIVE
        atom, caps, _ = K8.envelope(K8.original(), clock)
        from email.utils import format_datetime
        def fetch(url):
            return dict(url=url, body=atom if url == H.FEED_URL else caps[url], status=200,
                        content_type='application/atom+xml' if url == H.FEED_URL else 'text/xml',
                        http_date=format_datetime(clock, usegmt=True), received_utc=clock)
        d, _, _ = self.run_case(K9.post(marine=K9.CAUTION), clock=clock, target=K8.TARGET,
                                fetch=fetch, sanitizer=adds_claim)
        self.assert_veto(d)


if __name__ == '__main__':
    unittest.main(verbosity=2)
