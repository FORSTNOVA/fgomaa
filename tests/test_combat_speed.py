import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

from src.core.controller import FGOController
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.screen_detector import GameScreen, ScreenDetector
from src.strategy.smart_engine import SmartEngine


class TestSkillFrameHandoff(unittest.TestCase):
    def controller(self):
        ctrl = object.__new__(FGOController)
        ctrl.width, ctrl.height = 1920, 1080
        ctrl.cancel_event = None
        ctrl.log = MagicMock()
        ctrl.click = MagicMock()
        ctrl._safe_sleep = MagicMock()
        return ctrl

    def test_completed_skill_uses_post_click_frame_but_still_checks_cooldown(self):
        before, after = [Image.new('RGB', (1920, 1080)) for _ in range(2)]
        ctrl = self.controller()
        ctrl.screencap = MagicMock(side_effect=[before, after])
        with (patch.object(ScreenDetector, 'read_combat_dialog', return_value=[]) as ocr,
              patch.object(AnchorVerifier, 'is_attack_button_ready', return_value=True),
              patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_ready', side_effect=lambda f, *_: f is before)):
            self.assertTrue(ctrl.cast_servant_skill(1, 1))
        self.assertEqual(ctrl.screencap.call_count, 2)
        self.assertEqual(ocr.call_count, 2)
        ctrl.click.assert_called_once_with(111, 870, delay_after=.62)

    def test_partial_error_text_in_narrow_crop_requires_full_frame(self):
        image = Image.new('RGB', (1920, 1080))
        full = [([[620, 400], [1280, 400], [1280, 450], [620, 450]], '无法使用技能', .99)]
        partial = [([[0, 220], [200, 220], [200, 270], [0, 270]], '使用技能', .8)]
        with (patch.object(ScreenDetector, 'run_ocr', side_effect=[partial, full]) as ocr,
              patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=False)):
            self.assertEqual(ScreenDetector.read_combat_dialog(image), full)
        self.assertEqual([call.args[0].size for call in ocr.call_args_list], [(800, 780), (1920, 1080)])

    def test_error_in_post_click_frame_never_retries_the_skill(self):
        ctrl = self.controller()
        ctrl.wait_for_combat_command_ready = MagicMock(side_effect=[True, False])
        ctrl.screencap = MagicMock(return_value='error')
        error = [(None, '能量不足', .99)]
        with (patch.object(ScreenDetector, 'read_combat_dialog', return_value=error),
              patch.object(AnchorVerifier, 'is_attack_button_ready', return_value=True),
              patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_ready', return_value=True)):
            self.assertFalse(ctrl.cast_servant_skill(1, 1))
        ctrl.click.assert_called_once()
        self.assertEqual(ctrl.wait_for_combat_command_ready.call_args.kwargs['initial'], ('error', error))

    def test_delayed_skill_never_repeats_the_original_tap(self):
        ctrl = self.controller()
        ctrl.wait_for_combat_command_ready = MagicMock(side_effect=[True, False])
        ctrl.screencap = MagicMock(return_value='missed_click')
        with (patch.object(ScreenDetector, 'read_combat_dialog', return_value=[]),
              patch.object(AnchorVerifier, 'is_attack_button_ready', return_value=True),
              patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_ready', return_value=True)):
            self.assertFalse(ctrl.cast_servant_skill(1, 1))
        ctrl.click.assert_called_once_with(111, 870, delay_after=.62)
        self.assertIsNone(ctrl.wait_for_combat_command_ready.call_args.kwargs['initial'])

    def test_confirmation_hands_target_forward_without_recapture_or_reocr(self):
        ctrl = self.controller()
        ctrl.screencap = MagicMock(side_effect=['target', 'ready'])
        confirm = [(None, '技能使用', .99)]
        with (patch.object(ScreenDetector, 'read_combat_dialog', side_effect=[[(None, '请选择对象', .99)], []]) as ocr,
              patch.object(AnchorVerifier, 'is_star_choice_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', side_effect=lambda f: f == 'confirm'),
              patch.object(AnchorVerifier, 'is_skill_target_dialog_open', side_effect=lambda f: f == 'target'),
              patch.object(AnchorVerifier, 'skill_target_positions', return_value=((500,560),(960,560),(1440,560))),
              patch.object(AnchorVerifier, 'is_attack_button_ready', side_effect=lambda f: f == 'ready'),
              patch('src.core.controller.time.sleep')):
            self.assertTrue(ctrl.wait_for_combat_command_ready(target_idx=3, initial=('confirm', confirm)))
        self.assertEqual(ctrl.screencap.call_count, 2)
        self.assertEqual(ocr.call_count, 2)
        self.assertEqual([c.args for c in ctrl.click.call_args_list], [(1260, 615), (1440, 560)])

    def test_cancelled_handoff_does_not_read_or_click(self):
        ctrl = self.controller()
        ctrl.cancel_event = threading.Event()
        ctrl.cancel_event.set()
        ctrl.screencap = MagicMock()
        with patch.object(ScreenDetector, 'read_combat_dialog') as ocr:
            self.assertFalse(ctrl.wait_for_combat_command_ready(initial=('target', None)))
        ocr.assert_not_called()
        ctrl.screencap.assert_not_called()
        ctrl.click.assert_not_called()

    def test_animation_frame_is_not_reocrd_after_post_click_check(self):
        before, mid, after = [Image.new('RGB', (1920, 1080)) for _ in range(3)]
        ctrl = self.controller()
        ctrl.screencap = MagicMock(side_effect=[before, mid, after])
        with (patch.object(ScreenDetector, 'read_combat_dialog', return_value=[]) as ocr,
              patch.object(AnchorVerifier, 'is_attack_button_ready', side_effect=lambda f: f is not mid),
              patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_ready', side_effect=lambda f, *_: f is before)):
            self.assertTrue(ctrl.cast_servant_skill(1, 1))
        self.assertEqual([call.args[0] for call in ocr.call_args_list], [before, after])
        self.assertEqual(ctrl.screencap.call_count, 3)

    def test_animation_after_confirmation_is_refreshed_without_extra_poll_sleep(self):
        ctrl = self.controller()
        ctrl.screencap = MagicMock(side_effect=['animation', 'ready'])
        with (patch.object(ScreenDetector, 'read_combat_dialog', return_value=[]),
              patch.object(AnchorVerifier, 'is_star_choice_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', side_effect=lambda f: f == 'confirm'),
              patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=False),
              patch.object(AnchorVerifier, 'is_attack_button_ready', side_effect=lambda f: f == 'ready')):
            self.assertTrue(ctrl.wait_for_combat_command_ready(initial=('confirm', [(None, '技能使用', .99)])))
        ctrl._safe_sleep.assert_called_once_with(.12)


class TestAttackWait(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.engine = object.__new__(SmartEngine)
        self.engine.ctrl = MagicMock()
        self.engine.log = MagicMock()
        self.engine.cancel_event = None
        self.engine.is_cancelled = MagicMock(return_value=False)
        self.engine.ctrl.screencap.return_value = 'frame'

    def advance(self, seconds):
        self.now += seconds

    def wait(self, ready, detect=None, max_wait=6):
        with (patch('src.strategy.smart_engine.time.monotonic', side_effect=lambda: self.now),
              patch('src.strategy.smart_engine.time.sleep', side_effect=self.advance),
              patch.object(AnchorVerifier, 'is_attack_button_ready', side_effect=ready),
              patch.object(ScreenDetector, 'detect', side_effect=detect) as detector):
            SmartEngine._wait_after_attack(self.engine, max_wait=max_wait)
        return detector

    def test_submitted_cards_ignore_old_turn_and_false_tray_until_verified_progress(self):
        previous = (1, 1)
        states = [(GameScreen.BATTLE_CARD_SELECT, .98, {}),
                  (GameScreen.BATTLE_COMBAT, .99, {"wave":1, "turn":1}),
                  (GameScreen.BATTLE_COMBAT, .99, {"wave":2}),
                  (GameScreen.BATTLE_COMBAT, .99, {"wave":2, "turn":2})]
        with (patch("src.strategy.smart_engine.time.monotonic", side_effect=lambda:self.now),
              patch("src.strategy.smart_engine.time.sleep", side_effect=self.advance),
              patch.object(AnchorVerifier, "is_attack_button_ready", side_effect=lambda _:self.now >= .5),
              patch.object(ScreenDetector, "detect", side_effect=states)):
            self.assertTrue(SmartEngine._wait_after_attack(self.engine, max_wait=10, previous=previous))
        self.assertEqual(self.engine._battle_screen_handoff[2], states[-1])
        self.engine.ctrl.click.assert_not_called()

    def test_submitted_cards_timeout_without_replaying_or_executing_next_step(self):
        with (patch("src.strategy.smart_engine.time.monotonic", side_effect=lambda:self.now),
              patch("src.strategy.smart_engine.time.sleep", side_effect=self.advance),
              patch.object(AnchorVerifier, "is_attack_button_ready", return_value=False),
              patch.object(ScreenDetector, "detect", return_value=(GameScreen.BATTLE_CARD_SELECT,.99,{}))):
            self.assertFalse(SmartEngine._wait_after_attack(self.engine, max_wait=3, previous=(1,1)))
        self.engine.ctrl.click.assert_not_called()

    def test_disconnect_dialog_requires_its_full_prompt_and_both_buttons(self):
        path = Path(__file__).with_name('fixtures') / 'battle_server_retry.jpg'
        with Image.open(path) as frame:
            screen, _, data = ScreenDetector.detect(frame)
            self.assertEqual(screen, GameScreen.SERVER_RETRY)
            self.assertEqual(data['retry_coord'], (1258, 845))
            rows = data['ocr_results']
            for source, replacement in [('是否重试？', '是否退出？'), ('退出', '退出并重试'),
                                        ('重试', '退出'), ('与服务器连接中断。', '服务器发生错误。')]:
                edited = [(box, replacement if text == source else text, score) for box, text, score in rows]
                with self.subTest(source=source), patch.object(ScreenDetector, 'run_ocr', return_value=edited):
                    self.assertNotEqual(ScreenDetector.detect(frame)[0], GameScreen.SERVER_RETRY)
            maintained = rows + [(rows[0][0], '服务器维护中，目前迦勒底正在维护调整中', .99)]
            with patch.object(ScreenDetector, 'run_ocr', return_value=maintained):
                self.assertEqual(ScreenDetector.detect(frame)[0], GameScreen.MAINTENANCE)

    def test_disconnect_retries_only_right_button_then_requires_actual_progress(self):
        retry = (GameScreen.SERVER_RETRY, .99, {'retry_coord': (1258, 845)})
        old = (GameScreen.BATTLE_COMBAT, .99, {'wave': 2, 'turn': 2})
        for end in [(GameScreen.BATTLE_RESULT, .99, {}),
                    (GameScreen.BATTLE_COMBAT, .99, {'wave': 2, 'turn': 3})]:
            with self.subTest(screen=end[0]):
                self.now = 0
                self.engine.ctrl.click.reset_mock()
                with (patch("src.strategy.smart_engine.time.monotonic", side_effect=lambda: self.now),
                      patch("src.strategy.smart_engine.time.sleep", side_effect=self.advance),
                      patch.object(AnchorVerifier, "is_attack_button_ready", side_effect=lambda _: self.now >= 5),
                      patch.object(ScreenDetector, "detect", side_effect=[retry, old, end])):
                    self.assertTrue(self.engine._wait_after_attack(max_wait=8, previous=(2, 2)))
                self.assertEqual(self.engine._battle_screen_handoff[2], end)
                self.engine.ctrl.click.assert_called_once_with(1258, 845, delay_after=.5)

    def test_disconnect_stops_after_two_retries_or_maintenance(self):
        retry = (GameScreen.SERVER_RETRY, .99, {'retry_coord': (1258, 845)})
        maintenance = (GameScreen.MAINTENANCE, .99, {'reason': '游戏服务器维护中'})
        loading = (GameScreen.LOADING, .99, {})
        for states, error, count in [([retry, retry, retry], '仍提示连接中断', 2),
                                     ([retry, maintenance], '服务器维护中', 1),
                                     ([retry, loading, loading], '等待超时仍未确认', 1)]:
            with self.subTest(error=error):
                self.now = 0
                self.engine.ctrl.click.reset_mock()
                with (patch("src.strategy.smart_engine.time.monotonic", side_effect=lambda: self.now),
                      patch("src.strategy.smart_engine.time.sleep", side_effect=self.advance),
                      patch.object(AnchorVerifier, "is_attack_button_ready", return_value=False),
                      patch.object(ScreenDetector, "detect", side_effect=states),
                      self.assertRaisesRegex(RuntimeError, error)):
                    self.engine._wait_after_attack(max_wait=8, previous=(2, 2))
                self.assertEqual([c.args for c in self.engine.ctrl.click.call_args_list], [(1258, 845)] * count)
                self.assertFalse(hasattr(self.engine, "_battle_screen_handoff"))

    def test_front_slot_change_confirmed_twice_stops_validated_plan(self):
        face = MagicMock()
        face.std.return_value = 40
        self.engine.ctrl._attack_portraits = (face,) * 3
        self.engine.current_recommendation = SimpleNamespace(laplace={"passed": True})
        with (patch("src.strategy.smart_engine.time.monotonic", side_effect=lambda: self.now),
              patch("src.strategy.smart_engine.time.sleep", side_effect=self.advance),
              patch.object(AnchorVerifier, "is_attack_button_ready", side_effect=lambda _: self.now > 0),
              patch.object(ScreenDetector, "detect", return_value=(GameScreen.BATTLE_COMBAT, .99, {"wave": 2, "turn": 2})),
              patch.object(AnchorVerifier, "front_portrait", return_value=face),
              patch.object(AnchorVerifier, "portrait_changed", side_effect=[False, True, False] * 2) as changed):
            self.assertFalse(SmartEngine._wait_after_attack(self.engine, max_wait=5, previous=(1, 1)))
        self.assertEqual(changed.call_count, 6)
        self.assertFalse(hasattr(self.engine, "_battle_screen_handoff"))
        self.engine.ctrl.click.assert_not_called()

    def test_chen_gong_natural_substitute_must_match_the_planned_incoming_name(self):
        from src.strategy.battle_plans import TurnDirective, MasterSkillAction, SkillAction
        turns = {1:TurnDirective(np_servant=1),2:TurnDirective(np_servant=1,
                 skills=[SkillAction(servant=4,skill=2,target=1)],
                 master_skills=[MasterSkillAction(skill=3,swap=[2,4])])}
        self.engine.current_recommendation=SimpleNamespace(slot1_svt_id=504400,
            laplace={'passed':True,'waves':[3,2]},slot4_backline_support='奥伯龙',
            strategy=SimpleNamespace(turns=turns))
        self.engine.party_slot_to_screen_slot={1:1,2:2,3:3,4:4}
        self.engine.ctrl._swap_name.return_value='阿尔托莉雅'
        self.assertFalse(self.engine._confirm_chen_gong_substitute('frame',2,[2]))
        self.engine.ctrl._swap_name.return_value='奥伯龙'
        self.assertTrue(self.engine._confirm_chen_gong_substitute('frame',2,[2]))
        self.assertEqual(self.engine.party_slot_to_screen_slot,{1:1,2:0,3:3,4:2})

    def test_animation_then_ready_wakes_at_next_quarter_second(self):
        detector = self.wait([False, False, True])
        self.assertEqual(self.now, .5)
        detector.assert_not_called()
        self.engine.ctrl.screencap.assert_called_with(force_fresh=True, require_capture=True)
        self.engine.ctrl.click.assert_not_called()

    def test_old_command_button_is_not_taken_as_new_turn(self):
        self.wait([True, True, False, True])
        self.assertEqual(self.now, .75)
        self.assertEqual(self.engine.ctrl.screencap.call_count, 4)

    def test_ready_first_frame_keeps_old_guard_when_departure_was_missed(self):
        self.wait(lambda _: True, lambda _: (GameScreen.BATTLE_COMBAT, .99, {}))
        self.assertEqual(self.now, 4.0)

    def test_full_ocr_is_time_bounded_not_tied_to_poll_count(self):
        times = []
        def detect(_):
            times.append(self.now)
            self.advance(.6)
            return GameScreen.UNKNOWN, 0, {}
        self.wait(lambda _: False, detect)
        self.assertEqual(len(times), 2)
        self.assertAlmostEqual(times[1] - times[0], 3.1)

    def test_result_and_popup_still_wake_via_full_detection(self):
        for screen in [GameScreen.BATTLE_RESULT, GameScreen.CONTINUE_QUEST, GameScreen.POPUP_DIALOG]:
            with self.subTest(screen=screen):
                self.now = 0
                detector = self.wait(lambda _: False, lambda _: (screen, .99, {}))
                detector.assert_called_once()
                self.assertEqual(self.now, 1.5)

    def test_cancellation_interrupts_poll_sleep(self):
        self.engine.cancel_event = MagicMock()
        self.engine.cancel_event.wait.return_value = True
        detector = self.wait(lambda _: False)
        self.engine.cancel_event.wait.assert_called_once_with(.25)
        self.assertEqual(self.engine.ctrl.screencap.call_count, 1)
        detector.assert_not_called()

    def test_capture_failure_never_succeeds_or_clicks(self):
        self.engine.ctrl.screencap.side_effect = RuntimeError('capture failed')
        with self.assertRaisesRegex(RuntimeError, 'capture failed'):
            self.wait(lambda _: True)
        self.engine.ctrl.click.assert_not_called()


if __name__ == '__main__':
    unittest.main()
