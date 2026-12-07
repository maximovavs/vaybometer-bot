"""K9-R2: short production marine labels, historical fixtures, no network.

The original Argos CAP and empty Atom are reused via K8/K9; all forecast
texts and the Argos transport envelope are synthetic test inputs.
"""
import unittest
import test_cyprus_emma_r8k9_empty as K9
from test_cyprus_emma_r8k8_argos import MARKER

H = K9.H
LABELS = ('Винд', 'Винг', 'ВИНД', 'винг')
FACTS = (' • ветер 4 м/с • порывы до 7 м/с • волна 0,3 м'
         ' (западный ветер, вдоль берега) • 09:00 • гидрокостюм 3/2 мм')


def outage(_url):
    raise TimeoutError('TEST_ONLY')


class SharedLabelTests(unittest.TestCase):
    setUp = K9.EmptyFeedTests.setUp
    run_case = K9.EmptyFeedTests.run_case
    nonempty = K9.EmptyFeedTests.nonempty
    assert_empty = K9.EmptyFeedTests.assert_empty

    def assert_blocked(self, result, reason):
        d, _, base = result
        self.assertTrue(d.block_publication, d)
        self.assertFalse(d.warning_attached)
        self.assertEqual(reason, d.reason)
        self.assertEqual(base, d.publisher_text)

    def test_active_orange_short_labels_and_case(self):
        for label in LABELS:
            for mode in ('morning', 'evening'):
                with self.subTest(label=label, mode=mode):
                    line = f'• Пафос — 🧜‍♂️ Отлично: {label} @CoralBay (ENV)' + FACTS
                    self.assert_blocked(self.nonempty(K9.post(mode, line)),
                                        'ACTIVE_WARNING_CONFLICTS_WITH_MARINE_GUIDANCE')

    def test_active_headings_and_descendants(self):
        for label in LABELS:
            for line in (f'✅ <b>{label}</b>',
                         f'🏄 <b>{label}</b>\n• Пафос — катание рекомендуется.',
                         f'🏄 <b>{label} / SUP</b>\nПафос: ✅ можно кататься.',
                         f'🏄 {label}: безопасность не подтверждена\n✅ План: {label} после 10:00',
                         f'🏄 {label}: безопасность не подтверждена\n✅ План: кататься у Пафоса в 18:00; гроза'):
                with self.subTest(line=line):
                    self.assert_blocked(self.nonempty(K9.post(marine=line)),
                                        'ACTIVE_WARNING_CONFLICTS_WITH_MARINE_GUIDANCE')

    def test_active_cautious_short_labels_preserve_exact_line(self):
        for label in LABELS:
            for advice in ('не рекомендуется', 'лучше отложить: гроза',
                           'безопасность не подтверждена'):
                line = f'🏄 {label}: {advice}' + FACTS
                with self.subTest(line=line):
                    d, _, _ = self.nonempty(K9.post(marine=line))
                    self.assertTrue(d.warning_attached, d)
                    self.assertFalse(d.block_publication, d)
                    self.assertIn(line, d.publisher_text.splitlines())
                    self.assertEqual(1, d.publisher_text.count(MARKER))
                    # A separate ordinary, non-marine plan is not a GO.
                    d2, _, _ = self.nonempty(K9.post(marine=line, extra='✅ План: проверить ветер утром.'))
                    self.assertTrue(d2.warning_attached, d2)
                    self.assertFalse(d2.block_publication, d2)

    def test_unknown_nonempty_and_malformed_do_not_allow_short_go(self):
        for label in LABELS:
            text = K9.post(marine=f'🧜‍♂️ Отлично: {label}' + FACTS)
            for kwargs, reason in (({'malformed': True}, 'UNKNOWN_OR_UNSUPPORTED_CAP'),
                                   ({'missing': True}, 'UNKNOWN_CAPTURE_FAILED')):
                with self.subTest(label=label, kwargs=kwargs):
                    self.assert_blocked(self.nonempty(text, **kwargs), reason)
            self.assert_blocked(self.run_case(text, response={'body': b'<broken'}),
                                'UNKNOWN_CAPTURE_FAILED')

    def test_empty_original_captures_preserve_facts(self):
        for label in LABELS:
            line = f'• Пафос — 🧜‍♂️ Отлично: {label} @CoralBay (ENV)' + FACTS
            expected = line.replace('Отлично: ', '') + '; безопасность не подтверждена'
            for index in range(len(K9.CAPTURES)):
                for mode in ('morning', 'evening'):
                    with self.subTest(label=label, index=index, mode=mode):
                        d, calls, _ = self.run_case(K9.post(mode, line), index=index, mode=mode)
                        self.assert_empty(d, calls)
                        self.assertIn(expected, d.publisher_text.splitlines())

    def test_empty_ambiguous_label_does_not_bypass_veto(self):
        for label in LABELS:
            with self.subTest(label=label):
                self.assert_blocked(self.run_case(K9.post(marine=f'🏄 {label}: только опытным при грозе в 18:00')),
                                    'EMPTY_UNVERIFIED_TEXT_VETO')

    def test_outage_known_label_neutralization_preserves_every_fact(self):
        for label in LABELS:
            line = f'• Пафос — 🧜‍♂️ Отлично: {label} @CoralBay (ENV)' + FACTS
            expected = line.replace('Отлично: ', '') + '; безопасность не подтверждена'
            for mode in ('morning', 'evening'):
                with self.subTest(label=label, mode=mode):
                    d, _, _ = self.run_case(K9.post(mode, line), mode=mode, fetch=outage)
                    self.assertEqual('SOURCE_UNAVAILABLE', d.reason)
                    self.assertFalse(d.warning_attached)
                    self.assertFalse(d.block_publication, d)
                    self.assertIn(expected, d.publisher_text.splitlines())
                    self.assertIn(K9.FACT, d.publisher_text)
                    self.assertIn(K9.WARNING, d.publisher_text)
                    self.assertIn(K9.DISCLAIMER, d.publisher_text)

    def test_outage_unknown_mixed_label_and_followup_not_lossily_rewritten(self):
        for label in LABELS:
            for line in (f'🏄 {label}: ✅ можно кататься при грозе в 18:00 у Пафоса; волна 0,6 м',
                         f'🏄 {label}: безопасность не подтверждена\n✅ План: кататься у Пафоса в 18:00; гроза',
                         f'🏄 {label}: безопасность не подтверждена\n✅ План: {label} после 10:00 у Пафоса; гроза'):
                with self.subTest(line=line):
                    d, _, _ = self.run_case(K9.post(marine=line), fetch=outage)
                    self.assertEqual('SOURCE_UNAVAILABLE', d.reason)
                    self.assertTrue(d.block_publication, d)
                    self.assertFalse(d.warning_attached)
                    for part in line.splitlines():
                        self.assertIn(part, d.publisher_text.splitlines())

    def test_outage_caution_is_not_removed(self):
        for label in LABELS:
            line = f'🏄 {label}: не рекомендуется; гроза; порывы до 12 м/с (западный ветер, вдоль берега).'
            with self.subTest(label=label):
                d, _, _ = self.run_case(K9.post(marine=line), fetch=outage)
                self.assertFalse(d.block_publication, d)
                self.assertIn(line, d.publisher_text.splitlines())

    def test_weather_nonlabels_do_not_trigger_new_veto(self):
        for line in ('🌡 Ветер 7 м/с, порывы 11 м/с.', 'Топоним Вингс: 15 °C.',
                     'Данные станции Виндекс: ветер 4 м/с.'):
            with self.subTest(line=line):
                self.assertFalse(H._marine_contradiction(line))
                self.assertFalse(H._marine_contradiction(line, outage=True))
                d, _, _ = self.nonempty(K9.post(marine='', extra=line))
                self.assertFalse(d.block_publication, d)
                self.assertTrue(d.warning_attached, d)
                self.assertIn(line, d.publisher_text.splitlines())

    def test_off_exact_noop(self):
        for label in LABELS:
            d, calls, base = self.run_case(K9.post(marine=f'🧜‍♂️ Отлично: {label}' + FACTS), enabled=False)
            self.assertEqual([], calls)
            self.assertEqual('DISABLED', d.reason)
            self.assertEqual(base, d.publisher_text)
            self.assertFalse(d.block_publication)
            self.assertFalse(d.warning_attached)

    def test_short_label_followup_not_independent_plan(self):
        for label in LABELS:
            line = f'✅ План: {label} после 10:00'
            self.assertFalse(H._outage_boundary(line), line)


if __name__ == '__main__':
    unittest.main(verbosity=2)
