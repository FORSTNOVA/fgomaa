import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

from src.core.controller import FGOController
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.screen_detector import GameScreen, ScreenDetector
from src.strategy.smart_engine import SmartEngine

FIXTURES = Path(__file__).parent / 'fixtures'


def load(name):
    with Image.open(FIXTURES / name) as image:
        return image.copy()


class TestCombatFastPerception(unittest.TestCase):
    def test_clear_live_command_frame_does_not_invoke_ocr_for_dialogs(self):
        image = load('combat_ready_traum.jpg')
        self.assertTrue(AnchorVerifier.is_attack_button_ready(image))
        self.assertFalse(AnchorVerifier.may_have_combat_modal(image))
        with patch.object(ScreenDetector, 'run_ocr', side_effect=AssertionError('unnecessary OCR')):
            self.assertEqual(ScreenDetector.read_combat_dialog(image), [])

    def test_error_and_disabled_skill_details_cannot_use_clear_frame_shortcut(self):
        for name in ('perception_dialog_error.png', 'combat_skill_detail.png',
                     'perception_dialog_confirm.png', 'perception_dialog_target.png'):
            with self.subTest(name=name):
                image = load(name)
                self.assertTrue(AnchorVerifier.may_have_combat_modal(image))
                self.assertTrue(ScreenDetector.read_combat_dialog(image))

    def test_command_requires_master_and_at_least_one_front_portrait(self):
        ready = load('combat_ready_dark_pillars.webp')
        for box in [(1640, 0, 1896, 188), (0, 605, 1435, 790)]:
            with self.subTest(hidden=box):
                frame = ready.copy()
                frame.paste('black', box)
                self.assertFalse(AnchorVerifier.is_attack_button_ready(frame))
        ready.paste('black', (465, 600, 1435, 916))
        self.assertTrue(AnchorVerifier.is_attack_button_ready(ready))

    def test_portraits_do_not_override_disabled_skill_detail(self):
        frame = load('combat_skill_detail.png')
        self.assertTrue(AnchorVerifier.has_command_portraits(frame))
        self.assertFalse(AnchorVerifier.is_attack_button_ready(frame))

    def test_back_without_card_portraits_is_not_a_tray(self):
        frame = load('command_cards_percival.png')
        self.assertTrue(AnchorVerifier.has_card_portraits(frame))
        frame.paste('black', (0, 640, 1920, 790))
        self.assertFalse(AnchorVerifier.is_card_select_back_button_present(frame))

    def test_dark_battlefield_with_bright_pillars_is_ready(self):
        frame = load('combat_ready_dark_pillars.webp')
        self.assertFalse(AnchorVerifier.is_skill_target_dialog_open(frame))
        self.assertTrue(AnchorVerifier.is_attack_button_ready(frame))
        screen, _, details = ScreenDetector.detect(frame)
        self.assertEqual((screen, details.get('wave'), details.get('turn')), (GameScreen.BATTLE_COMBAT, 1, 1))

    def test_dark_target_dialog_still_blocks_attack(self):
        frame = load('perception_dialog_target.png')
        self.assertTrue(AnchorVerifier.is_skill_target_dialog_open(frame))
        self.assertFalse(AnchorVerifier.is_attack_button_ready(frame))

    def test_real_raw_wave_two_recovers_and_keeps_np(self):
        image = load('combat_wave2_raw.png')
        screen, _, details = ScreenDetector.detect(image)
        self.assertEqual(screen, GameScreen.BATTLE_COMBAT)
        self.assertEqual((details['wave'], details['turn']), (2, 2))
        self.assertIn(1, details['np_percentages'])

    def test_short_final_wave_with_bright_slash(self):
        frame=Image.new('RGB',(1920,1080))
        with Image.open(FIXTURES/'rank_up_final_counter.png') as crop:
            frame.paste(crop,(1310,8))
        self.assertEqual(ScreenDetector.read_battle_counter(frame),(2,2))

    def test_wave_requires_slash_agreement_confidence_and_valid_fraction(self):
        image = load('combat_ready_traum.jpg')
        # Exercise the OCR fallback without leaving a complete visual fraction.
        image.paste((0,0,0),(1323,23,1398,54))
        for texts, scores in [(('213', '213'), (.99, .99)), (('2/3', '3/3'), (.99, .99)),
                              (('3/2', '3/2'), (.99, .99)), (('2/3', '2/3'), (.99, .3))]:
            with self.subTest(texts=texts, scores=scores):
                ocr = MagicMock()
                ocr.text_recognizer.side_effect = [([(text, score)], None) for text, score in zip(texts, scores)] * 3
                with patch.object(ScreenDetector, 'get_ocr', return_value=ocr):
                    self.assertIsNone(ScreenDetector.read_battle_wave(image))

    def controller(self):
        ctrl = object.__new__(FGOController)
        ctrl.cancel_event = None
        ctrl.log = MagicMock()
        ctrl.click = MagicMock()
        ctrl._safe_sleep = MagicMock()
        return ctrl

    def test_preflight_does_not_execute_an_unknown_pending_skill(self):
        for title, confirm in [('技能使用', True), ('请选择对象', False)]:
            with self.subTest(title=title):
                ctrl = self.controller()
                ctrl.screencap = MagicMock(return_value='pending')
                with (patch.object(ScreenDetector, 'read_combat_dialog', return_value=[(None, title, .99)]),
                      patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=confirm),
                      patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=not confirm)):
                    self.assertFalse(ctrl.cast_servant_skill(1, 2))
                ctrl.click.assert_not_called()

    def test_timeout_cleanup_is_not_skill_success_even_if_attack_is_visible(self):
        ctrl = self.controller()
        ctrl.screencap = MagicMock(return_value=load('combat_ready_traum.jpg'))
        with patch.object(ScreenDetector, 'run_ocr', return_value=[]):
            self.assertFalse(ctrl.wait_for_combat_command_ready(timeout=0))
        ctrl.click.assert_not_called()

    def test_handoff_is_consumed_once_without_recapture_or_reocr(self):
        image = load('combat_ready_traum.jpg')
        detected = (GameScreen.BATTLE_RESULT, .99, {'reason': 'verified'})
        engine = SimpleNamespace(ctrl=MagicMock(), log=MagicMock(),
                                 _battle_screen_handoff=(10, image, detected, 5))
        engine.ctrl._last_input_at = 5
        engine.ctrl.screencap.return_value = image
        with (patch('src.strategy.smart_engine.time.monotonic', return_value=10.1),
              patch.object(ScreenDetector, 'detect', return_value=detected) as detect):
            self.assertEqual(SmartEngine.get_current_screen(engine)[0], GameScreen.BATTLE_RESULT)
            engine.ctrl.screencap.assert_not_called()
            detect.assert_not_called()
            SmartEngine.get_current_screen(engine)
        engine.ctrl.screencap.assert_called_once_with(force_fresh=True, require_capture=True)
        detect.assert_called_once()

    def test_stale_or_input_invalidated_handoff_is_never_reused(self):
        for now, last_input, wait_still in [(11, 5, False), (10.1, 6, False), (10.1, 5, True)]:
            with self.subTest(now=now, last_input=last_input, wait_still=wait_still):
                engine = SimpleNamespace(ctrl=MagicMock(), log=MagicMock(),
                    _battle_screen_handoff=(10, 'old', (GameScreen.BATTLE_RESULT, .99, {}), 5))
                engine.ctrl._last_input_at = last_input
                engine.ctrl.screencap.return_value = 'fresh'
                engine.ctrl.wait_for_still.return_value = 'fresh'
                with (patch('src.strategy.smart_engine.time.monotonic', return_value=now),
                      patch.object(ScreenDetector, 'detect', return_value=(GameScreen.UNKNOWN, .5, {})) as detect):
                    self.assertEqual(SmartEngine.get_current_screen(engine, wait_still)[0], GameScreen.UNKNOWN)
                detect.assert_called_once_with('fresh')


if __name__ == '__main__':
    unittest.main()
