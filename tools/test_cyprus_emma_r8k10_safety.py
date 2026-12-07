"""K10: targeted pre-activation safety, offline historical captures only.
Counterexamples from independent K9-R3 ACCEPT evidence (P01-P11, D07/D08,
T09, M18/M20, realistic production line corpus). Reuse actual sanitizer and
transport replay; no live source or delivery is authorized by these tests.
"""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from email.utils import format_datetime

import test_cyprus_emma_r8k9_empty as K9
import test_cyprus_emma_r8k8_argos as K8
from post_safety import sanitize_post_text

H = K9.H
CLAIMS = (
    'Нет штормовых предупреждений.', 'День без штормовых предупреждений.',
    'Опасных погодных явлений не ожидается.', 'Предупреждения не объявлены.',
    'Предупреждений не выпущено.', 'Официальные предупреждения не выпускались.',
    'No active alerts.', 'Ни одного предупреждения на завтра.',
    'Прeдупреждений нет.', 'Штормовых предупреждений нет.',
    'Опасных явлений не прогнозируется.',
)
MASKED = (
    '<tg-spoiler>Не подтверждено, что</tg-spoiler> предупреждений нет.',
    '<s>Не подтверждено, что</s> предупреждений нет.',
    '<strike>Нельзя утверждать, что</strike> No active alerts.',
    '<del>Не подтверждено, что</del> предупреждений нет.',
    '<span class="tg-spoiler">Не подтверждено, что</span> предупреждений нет.',
    '<tg-spoiler>\nНе подтверждено, что</tg-spoiler> предупреждений нет.',
    '<s>Не подтверждено, что</s> <b>опасных погодных явлений не ожидается</b>.',
    '&lt;s&gt;Не подтверждено, что&lt;/s&gt; предупреждений нет.',
)


def outage(_):
    raise TimeoutError('TEST_ONLY')


class K10SafetyTests(unittest.TestCase):
    setUp = K9.EmptyFeedTests.setUp
    run_case = K9.EmptyFeedTests.run_case
    nonempty = K9.EmptyFeedTests.nonempty

    def assert_block(self, d):
        self.assertTrue(d.block_publication, d.publisher_text)
        self.assertFalse(d.warning_attached)
        self.assertIsNone(d.expires_utc)

    def test_confirmed_paraphrases_every_source_and_off(self):
        for claim in CLAIMS:
            for v2 in ('0', '1'):
                for mode in ('morning', 'evening'):
                    with self.subTest(claim=claim, mode=mode, v2=v2), patch.dict(os.environ, {'FORMAT_V2': v2}):
                        text = K9.post(mode, marine='', extra=claim)
                        for d, calls, base in (self.run_case(text, mode=mode),
                            self.run_case(text, mode=mode, fetch=outage),
                            self.run_case(text, mode=mode, response={'body': b'<broken'}),
                            self.nonempty(text), self.nonempty(text, malformed=True),
                            self.nonempty(text, missing=True), self.nonempty(text, clock=K8.UPCOMING)):
                            self.assert_block(d)
                            self.assertEqual('UNSUPPORTED_ALL_CLEAR', d.reason)
                            self.assertEqual([], calls)
                            self.assertEqual(base, d.publisher_text)
                        off, calls, base = self.run_case(text, mode=mode, enabled=False)
                        self.assertEqual([], calls)
                        self.assertEqual('DISABLED', off.reason)
                        self.assertFalse(off.block_publication)
                        self.assertEqual(base, off.publisher_text)

    def test_masked_denial_never_exempts_visible_claim(self):
        for claim in MASKED:
            with self.subTest(claim=claim):
                text = K9.post(marine='', extra=claim)
                for d, _, _ in (self.run_case(text), self.run_case(text, fetch=outage), self.nonempty(text)):
                    self.assert_block(d)
                off, calls, base = self.run_case(text, enabled=False)
                self.assertEqual([], calls)
                self.assertEqual(base, off.publisher_text)
                self.assertFalse(off.block_publication)

    def test_cross_line_mask_cannot_exempt_complete_raw_denial(self):
        # Whole-message context matters: the opening tag is on a different
        # line, so a line-only masked-denial check cannot prove visibility.
        text = K9.post(marine='', extra='<tg-spoiler>\nНе подтверждено, что предупреждений нет.\n</tg-spoiler>')
        self.assert_block(self.nonempty(text)[0])

    def test_correct_complete_denials_and_weather_facts_survive(self):
        for claim in ('Нельзя утверждать, что нет штормовых предупреждений.',
                      'Не подтверждено, что <i>предупреждений нет</i>.',
                      '⚠️ Не подтверждено, что «No active alerts».',
                      'Не следует считать, что опасных погодных явлений не ожидается.',
                      'Официальные предупреждения не проверены.',
                      'По прогнозу дождя не ожидается; возможна гроза в 18:00.'):
            with self.subTest(claim=claim):
                text = K9.post(marine=K9.CAUTION, extra=claim)
                for d, _, base in (self.run_case(text), self.run_case(text, fetch=outage), self.nonempty(text)):
                    self.assertFalse(d.block_publication, d.publisher_text)
                    self.assertIn(claim, base.splitlines())
                    self.assertIn(claim, d.publisher_text.splitlines())
                    self.assertIn(K9.WARNING, d.publisher_text.splitlines())
                    self.assertIn(K9.CAUTION, d.publisher_text.splitlines())

    def test_m20_arbitrary_denial_prefix_is_not_whitelisted(self):
        # Exact survivor in Claude M20 plus misleading prose. Keep the
        # existing strict prefix policy; broadening it is not this repair.
        for claim in ('💬 Нельзя утверждать, что предупреждений нет.',
                      'Ложь: Нельзя утверждать, что предупреждений нет.',
                      'Нельзя утверждать, что предупреждений нет. No active alerts.',
                      'Не подтверждено, что предупреждений нет; предупреждения не объявлены.'):
            with self.subTest(claim=claim):
                self.assert_block(self.nonempty(K9.post(marine='', extra=claim))[0])

    def test_final_candidate_gate_catches_new_and_masked_claims(self):
        for claim in (CLAIMS[0], MASKED[0]):
            clock = K8.ACTIVE
            atom, caps, _ = K8.envelope(K8.original(), clock)
            def fetch(url):
                return dict(url=url, body=atom if url == H.FEED_URL else caps[url], status=200,
                            content_type='application/atom+xml' if url == H.FEED_URL else 'text/xml',
                            http_date=format_datetime(clock, usegmt=True), received_utc=clock)
            def adds_claim(text):
                result = sanitize_post_text(text)
                if K8.MARKER in result.text:
                    return SimpleNamespace(text=result.text + '\n' + claim)
                return result
            with self.subTest(claim=claim):
                d, _, _ = self.run_case(K9.post(marine=K9.CAUTION), clock=clock, target=K8.TARGET,
                                         fetch=fetch, sanitizer=adds_claim)
                self.assert_block(d)
                self.assertEqual('UNSUPPORTED_ALL_CLEAR', d.reason)

    def test_production_compass_and_kit_survive_outage(self):
        # Actual forms recorded in Claude's real_patched.json. The facts are
        # retained as a complete suffix, not a reconstruction from numbers.
        lines = (
            '🧜‍♂️ Отлично: Кайт (W/onshore) • гидрокостюм 3/2 мм',
            '🧜‍♂️ Отлично: Сёрф (W/offshore)',
            '🧜‍♂️ Отлично: SUP • ветер 4 м/с • волна 0.3 м (NE/onshore)',
            '🧜‍♂️ Отлично: SUP • ветер 7.5 м/с • порывы до 9 м/с • волна 0.5 м (W/cross) • гидрокостюм 3/2 мм',
            '🧜‍♂️ Отлично: Кайт • гидрокостюм 4/3 мм (боты, перчатки)',
            '🧜‍♂️ Отлично: Сёрф @ENV:SHORE_FACE_X (ENV) (W/cross) • гидрокостюм 4/3 мм (боты)',
            '🧜‍♂️ Отлично: SUP • волны 0.4 м • ветер 4 м/с',
            '🧜‍♂️ Отлично: Кайт • ветер 7 м/с в 14:00 • @Ladys_Mile',
        )
        for line in lines:
            for mode in ('morning', 'evening'):
                with self.subTest(line=line, mode=mode):
                    d, _, base = self.run_case(K9.post(mode, line, extra=K9.CAUTION), mode=mode, fetch=outage)
                    self.assertEqual('SOURCE_UNAVAILABLE', d.reason)
                    self.assertFalse(d.block_publication, d.publisher_text)
                    self.assertFalse(d.warning_attached)
                    # No affirmative prefix; all suffix chars and direction remain.
                    original = next(x for x in base.splitlines() if 'Отлично:' in x)
                    self.assertIn(original.replace('Отлично: ', '') + '; безопасность не подтверждена', d.publisher_text.splitlines())
                    self.assertIn(K9.WARNING, d.publisher_text.splitlines())
                    self.assertIn(K9.CAUTION, d.publisher_text.splitlines())

    def test_m18_and_dot_time_never_use_lossy_summary(self):
        for line in ('🏄 SUP: можно до 10:00',
                     '• Лимассол — 🏄 SUP: можно в 09:30; волна 0,3 м',
                     '🏄 Сёрф: можно 10.00–13.00',
                     '🏄 Сёрф: можно 10:00–13:00 @Governors_Beach',
                     '🧜‍♂️ Отлично: Кайт (None/offshore) • гидрокостюм 3/2 мм',
                     '🧜‍♂️ Отлично: Сёрф (None/onshore)',
                     '🏄 Сёрф: можно при грозе; гидрокостюм 3/2 мм',
                     '🏄 Кайт: можно в 14.00; гроза'):
            for mode in ('morning', 'evening'):
                with self.subTest(line=line, mode=mode):
                    d, _, base = self.run_case(K9.post(mode, line), mode=mode, fetch=outage)
                    self.assert_block(d)
                    self.assertEqual('SOURCE_UNAVAILABLE', d.reason)
                    self.assertIn(line, base.splitlines())
                    self.assertIn(line, d.publisher_text.splitlines())

    def test_caution_and_known_fact_time_are_not_vetoed(self):
        for line, expected in (
            ('🏄 Сёрф: не рекомендуется до 12:00', '🏄 Сёрф: не рекомендуется до 12:00'),
            ('🏄 SUP: можно; ветер 5 м/с в 14:00; @CoralBay',
             '🏄 SUP: безопасность не подтверждена; ветер 5 м/с в 14:00; @CoralBay')):
            with self.subTest(line=line):
                d, _, _ = self.run_case(K9.post(marine=line), fetch=outage)
                self.assertFalse(d.block_publication, d.publisher_text)
                self.assertIn(expected, d.publisher_text.splitlines())


if __name__ == '__main__':
    unittest.main(verbosity=2)
