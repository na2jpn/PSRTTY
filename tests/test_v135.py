"""Opt-in Profile audio identification, including stale IDs and duplicate names."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from psrtty import __version__, i18n
from psrtty.audio_devices import (configure_identification, identification_selection,
                                  resolve_device)
from psrtty.audio_engine import AudioEngine
from psrtty.config import ConfigStore, DEFAULT_CONFIG
from psrtty.live_tx import LiveText, start_live
from psrtty.ui.settings_dialog import SettingsDialog
from tests import test_ui_v02 as fixture

ROOT = Path(__file__).resolve().parents[1]


def choice(identifier, kind='output', name='USB Audio CODEC', backend='wasapi'):
    return dict(id=identifier, kind=kind, name=name, backend=backend)


def row(index, **kwargs):
    item = choice(**kwargs)
    return dict(index=index, choice=item, name=item['name'], label=item['name'])


class Identification135Tests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('psrtty.audio_devices.sys.platform', 'win32'))

    def test_default_still_uses_id_even_with_duplicate_names(self):
        rows = [row(3, identifier='a'), row(4, identifier='b')]
        with patch('psrtty.audio_devices.enumerate_devices', return_value=rows):
            self.assertEqual(resolve_device(Mock(), choice('b'), 'output'), 4)
            with self.assertRaises(ValueError):
                resolve_device(Mock(), choice('old'), 'output')

    def test_name_mode_recovers_changed_id_for_both_directions(self):
        for kind in ('input', 'output'):
            with self.subTest(kind=kind), patch('psrtty.audio_devices.enumerate_devices',
                    return_value=[row(7, identifier='new', kind=kind)]):
                saved = identification_selection(choice('old', kind), True)
                self.assertEqual(resolve_device(Mock(), saved, kind), 7)
                self.assertEqual(saved['id'], 'old')  # No mutation in audio workers.

    def test_duplicate_names_fail_even_when_saved_id_is_present(self):
        for kind in ('input', 'output'):
            rows = [row(3, identifier='a', kind=kind), row(4, identifier='b', kind=kind)]
            with self.subTest(kind=kind), patch('psrtty.audio_devices.enumerate_devices', return_value=rows):
                with self.assertRaises(ValueError) as error:
                    resolve_device(Mock(), identification_selection(choice('a', kind), True), kind)
                self.assertIn('USB Audio CODEC', str(error.exception))

    def test_name_must_be_exact_and_match_backend_and_direction(self):
        saved = identification_selection(choice('old'), True)
        for changed in (dict(name='2- USB Audio CODEC'), dict(backend='other'), dict(kind='input')):
            with self.subTest(changed=changed), patch('psrtty.audio_devices.enumerate_devices',
                    return_value=[row(3, identifier='new', **changed)]):
                with self.assertRaises(ValueError):resolve_device(Mock(), saved, 'output')

    def test_unset_auto_and_secondary_are_not_reassigned(self):
        audio = deepcopy(DEFAULT_CONFIG['audio'])
        audio['input_device'] = 'AUTO';secondary = deepcopy(audio['secondary'])
        configure_identification(audio, True)
        self.assertEqual(audio['input_device'], 'AUTO')
        self.assertEqual(audio['output_device'], 'UNSET')
        self.assertEqual(audio['secondary'], secondary)
        sd = Mock()
        with self.assertRaises(ValueError):resolve_device(sd, 'UNSET', 'output')
        sd.query_devices.assert_not_called()

    def test_ambiguous_name_prevents_rx_stream_and_normal_tx_ptt(self):
        selected = identification_selection(choice('a'), True)
        rows = [row(3, identifier='a'), row(4, identifier='b')]
        engine = AudioEngine();sd = Mock();on = Mock(return_value=True)
        with patch('psrtty.audio_devices.enumerate_devices', return_value=rows), \
             patch('psrtty.audio_engine.sd', sd):
            ok, message = engine.send_text('RY', selected, 45.45, 2125, 2295, False, .3, on, Mock(), Mock())
            self.assertFalse(ok);self.assertIn('USB Audio CODEC', message)
            sd.OutputStream.assert_not_called();on.assert_not_called()
            rows[:] = [row(3, identifier='a', kind='input'), row(4, identifier='b', kind='input')]
            self.assertFalse(engine.start_input(identification_selection(choice('a', 'input'), True))[0])
            sd.InputStream.assert_not_called()

    def test_ambiguous_name_prevents_live_tx_stream_and_ptt(self):
        rows = [row(3, identifier='a'), row(4, identifier='b')]
        engine = AudioEngine();sd = Mock();on = Mock(return_value=True);done = Mock()
        with patch('psrtty.audio_devices.enumerate_devices', return_value=rows):
            self.assertTrue(start_live(engine, sd, LiveText('CQ', 0),
                identification_selection(choice('a'), True), DEFAULT_CONFIG['advanced'],
                .3, on, Mock(), done, Mock())[0])
            engine.wait_tx(3)
        self.assertFalse(engine._tx_active);self.assertFalse(done.call_args.args[0])
        on.assert_not_called();sd.OutputStream.assert_not_called()

    def test_recovered_id_opens_actual_input_and_output(self):
        engine = AudioEngine();sd = Mock();done = Mock()
        rows = [row(7, identifier='new', kind='input')]
        with patch('psrtty.audio_devices.enumerate_devices', return_value=rows), \
             patch('psrtty.audio_engine.sd', sd):
            self.assertTrue(engine.start_input(identification_selection(choice('old', 'input'), True))[0])
            self.assertEqual(sd.InputStream.call_args.kwargs['device'], 7)
            engine.stop_input()
            rows[:] = [row(9, identifier='new')]
            self.assertTrue(engine.send_text('RY', identification_selection(choice('old'), True),
                45.45, 2125, 2295, False, .3, Mock(return_value=True), Mock(), done)[0])
            engine.wait_tx(3)
            self.assertTrue(done.call_args.args[0])
            self.assertEqual(sd.OutputStream.call_args.kwargs['device'], 9)


class Profile135Tests(unittest.TestCase):
    def test_policy_change_alone_keeps_alc_calibration_but_device_change_does_not(self):
        from psrtty.alc_display import calibration_onset, signature
        radio = DEFAULT_CONFIG['radio']
        audio = dict(input_device='UNSET', output_device=choice('out'))
        audio['alc_calibration'] = dict(onset=50, signature=signature(radio, audio['output_device']))
        configure_identification(audio, True)
        self.assertEqual(calibration_onset(audio, radio), 50)
        configure_identification(audio, False)
        self.assertEqual(calibration_onset(audio, radio), 50)
        audio['output_device'] = choice('other')
        self.assertIsNone(calibration_onset(audio, radio))

    def test_old_settings_keep_id_method_and_saved_choices(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp);path = root/'settings.json'
            old_audio = dict(input_device=choice('in', 'input'), output_device=choice('out'), tx_gain=.04123)
            path.write_text(json.dumps(dict(audio=old_audio)), encoding='utf-8')
            with patch('psrtty.config.ensure_runtime_dirs', return_value={'config':root}):
                store = ConfigStore(path, root/'macros.json');store.save()
                loaded = ConfigStore(path, root/'macros.json')
            self.assertFalse(loaded.data['audio']['identify_by_name'])
            for key, value in old_audio.items():self.assertEqual(loaded.data['audio'][key], value)

    def test_profile_mode_roundtrip_and_no_cross_profile_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch('psrtty.config.ensure_runtime_dirs', return_value={'config':root}):
                store = ConfigStore(root/'settings.json', root/'macros.json')
                store.data['audio']['input_device'] = choice('in', 'input')
                store.data['audio']['output_device'] = choice('out')
                configure_identification(store.data['audio'], True)
                store.snapshot_profile()
                other = deepcopy(DEFAULT_CONFIG['profiles'][0]);other['name'] = 'Profile2'
                store.data['profiles'].append(other);store.save()
                store = ConfigStore(root/'settings.json', root/'macros.json')
                self.assertTrue(store.data['audio']['identify_by_name'])
                self.assertTrue(store.data['audio']['input_device']['match_by_name'])
                store.activate_profile(1);self.assertFalse(store.data['audio']['identify_by_name'])
                store.activate_profile(0);self.assertTrue(store.data['audio']['output_device']['match_by_name'])
                configure_identification(store.data['audio'], False);store.save()
                store = ConfigStore(root/'settings.json', root/'macros.json')
                self.assertNotIn('match_by_name', store.data['audio']['output_device'])
                self.assertEqual(store.data['audio']['output_device'], choice('out'))

    def test_non_boolean_values_do_not_enable_mode(self):
        for value in ('false', 'true', 1, None):
            audio = dict(input_device=choice('in', 'input'), output_device=choice('out'))
            configure_identification(audio, value)
            self.assertFalse(audio['identify_by_name'])
            self.assertNotIn('match_by_name', audio['input_device'])


class UI135Tests(unittest.TestCase):
    setUpClass = classmethod(fixture.UITests.setUpClass.__func__)
    setUp = fixture.UITests.setUp
    tearDown = fixture.UITests.tearDown

    def seed_choices(self):
        self.store.data['audio'].update(input_device=choice('old-in', 'input'), output_device=choice('old-out'))
        return patch.object(AudioEngine, 'devices', side_effect=lambda kind:
            [(choice('new-'+kind, kind), 'USB Audio CODEC')])

    def test_default_off_toggle_recovers_both_choices_and_cancel_is_local(self):
        with self.seed_choices():
            before = deepcopy(self.store.data);d = SettingsDialog(self.store, self.window)
            self.assertFalse(d.identify_audio_by_name.isChecked())
            self.assertIn(i18n.tr('ui.fd07aab3e60ac251'), d.audio_out.currentText())
            d.identify_audio_by_name.setChecked(True)
            for combo, kind in ((d.audio_in, 'input'), (d.audio_out, 'output')):
                self.assertEqual(combo.currentData()['id'], 'new-'+kind)
                self.assertTrue(combo.currentData()['match_by_name'])
                self.assertEqual(combo.currentText(), 'USB Audio CODEC')
            d.reject();self.assertEqual(self.store.data, before)

    def test_profile_switch_and_new_profile_default(self):
        with self.seed_choices():
            second = deepcopy(self.store.data['profiles'][0]);second['name'] = 'Profile2'
            self.store.data['profiles'].append(second)
            d = SettingsDialog(self.store, self.window);d.identify_audio_by_name.setChecked(True)
            d.profile_tabs.setCurrentIndex(1);self.assertFalse(d.identify_audio_by_name.isChecked())
            d.profile_tabs.setCurrentIndex(0);self.assertTrue(d.identify_audio_by_name.isChecked())
            d._add_profile();self.assertFalse(d.identify_audio_by_name.isChecked())
            self.assertEqual(d.audio_in.currentData(), 'UNSET');self.assertEqual(d.audio_out.currentData(), 'UNSET')
            self.assertTrue(d.working_profiles[0]['audio']['identify_by_name']);d.reject()

    def test_individual_audio_saves_keep_both_directions_consistent(self):
        with self.seed_choices():
            d = SettingsDialog(self.store, self.window);d.identify_audio_by_name.setChecked(True)
            with patch.object(self.window, '_restart_audio_input'):
                d._save_audio_in()
            self.assertTrue(self.store.data['audio']['identify_by_name'])
            self.assertTrue(self.store.data['audio']['output_device']['match_by_name'])
            d.identify_audio_by_name.setChecked(False);d._save_audio_out()
            self.assertFalse(self.store.data['audio']['identify_by_name'])
            self.assertNotIn('match_by_name', self.store.data['audio']['input_device']);d.reject()

    def test_full_save_and_advanced_reset(self):
        with self.seed_choices():
            d = SettingsDialog(self.store, self.window);d.identify_audio_by_name.setChecked(True)
            d._save()
            self.assertTrue(self.store.data['profiles'][0]['audio']['identify_by_name'])
            self.assertTrue(self.store.data['audio']['output_device']['match_by_name'])
            d = SettingsDialog(self.store, self.window);d._reset_advanced();d._save()
            self.assertFalse(self.store.data['audio']['identify_by_name'])
            self.assertNotIn('match_by_name', self.store.data['audio']['output_device'])

    def test_all_languages_have_setting_warning_guide_and_current_history(self):
        self.assertEqual(__version__, '1.35')
        try:
            for code in i18n.LANGUAGES:
                with self.subTest(code=code):
                    i18n.configure(code)
                    d = SettingsDialog(self.store, self.window)
                    self.assertEqual(d.identify_audio_by_name.text(), i18n.tr('audio.identify_by_name'))
                    self.assertFalse(d.identify_audio_by_name.isChecked())
                    self.assertIn(i18n.tr('audio.identification_warning'), i18n.tr('guide.0.body'))
                    self.assertTrue(i18n.tr('history.body').startswith('2026-12-11  Ver1.35\n'))
                    self.assertFalse(i18n.diagnostics());d.reject()
        finally:
            i18n.configure('ja')
