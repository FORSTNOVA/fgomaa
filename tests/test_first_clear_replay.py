import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

from src.core.controller import FGOController
from src.strategy.battle_plans import TurnDirective
from src.strategy.first_clear_replay import FirstClearReplay
from src.strategy.screen_detector import ScreenDetector
from src.strategy.smart_engine import SmartEngine


FIXTURES = Path(__file__).parent / "fixtures"


class TestFirstClearReplay(unittest.TestCase):
    def setUp(self):
        self.ctrl = object.__new__(FGOController)
        self.ctrl.cancel_event = None
        self.ctrl.screencap = MagicMock()
        self.ctrl.log = MagicMock()
        self.ctrl.click = MagicMock()
        self.engine = SmartEngine(self.ctrl,log_callback=lambda _: None)
        self.turn = TurnDirective()
        self.first = FirstClearReplay()
        self.first.begin_wave(1, 1, self.turn, False)
        self.ctrl.first_clear_replay = self.first

    def replay(self):
        replay = FirstClearReplay(self.first.waves)
        replay.begin_wave(1, 1, self.turn, True)
        self.ctrl.first_clear_replay = replay
        return replay

    def test_replay_requires_reused_plan_exact_wave_turn_and_actions(self):
        for wave, turn, directive, reused in [(2,1,self.turn,True),(1,2,self.turn,True),
                (1,1,TurnDirective(np_servant=2),True),(1,1,self.turn,False)]:
            replay = FirstClearReplay(self.first.waves)
            replay.begin_wave(wave, turn, directive, reused)
            self.assertIsNone(replay.reference)

    def test_replay_uses_current_np_threshold_after_skills(self):
        self.engine.active_strategy = SimpleNamespace(turns={1: self.turn})
        self.engine.current_recommendation = SimpleNamespace(laplace={"passed": True})
        for name, origin, expected in [
                ("np_174_gauge_edge.png", (335,982), 174),
                ("np_146_glowing_gauge.png", (250,975), 146),
                ("np_167_read_as_7.png", (250,975), 167)]:
            with self.subTest(np=expected):
                frame = Image.new("RGB", (1920,1080))
                with Image.open(FIXTURES / name) as crop:
                    frame.paste(crop, origin)
                self.ctrl.screencap.return_value = frame
                self.assertEqual(self.engine._combat_np_after_actions(1, False, 1), expected)
                self.replay()

        # 换人后读取实际打手槽位；旧的满充能读数不能放行。
        self.engine.party_slot_to_screen_slot.update({1: 3, 3: 1})
        for current, expected in [({3:100}, 100), ({3:99}, None), ({}, None)]:
            with patch.object(ScreenDetector, "read_servant_np_percentages", return_value=current) as read:
                self.assertEqual(self.engine._combat_np_after_actions(1, False, 1, {3:174}), expected)
                self.assertEqual(read.call_args.kwargs["slots"], (3,))

    def test_target_reference_excludes_changed_overlay(self):
        frame = Image.new("RGB",(1920,1080))
        with Image.open(FIXTURES/"skill_target_bright_header.png") as crop:
            frame.paste(crop,(760,165))
        self.assertTrue(self.ctrl._read_skill_dialog(frame))
        self.assertIsNotNone(self.first.current.target_title)
        self.replay()
        with patch.object(ScreenDetector,"read_combat_dialog",return_value=[]) as ocr:
            self.assertEqual(self.ctrl._read_skill_dialog(frame)[0][1],"请选择对象")
            ocr.assert_not_called()
            ImageDraw.Draw(frame).rectangle((800,700,1180,825),fill="white")
            self.assertEqual(self.ctrl._read_skill_dialog(frame),[])
            ocr.assert_called_once()

    def test_successful_actions_replay_in_physical_order_and_stop_at_failed_swap(self):
        turn = TurnDirective(skills=[dict(servant=2, skill=1), dict(servant=4, skill=2, target=1)],
                             master_skills=[dict(skill=3, swap=[2,4])])
        identity = self.engine.party_slot_to_screen_slot.copy()
        calls = []
        def servant(actor, skill, target_idx):
            calls.append((actor, skill, target_idx))
            return True
        def master(skill, swap):
            calls.append((skill, tuple(swap)))
            return True
        self.ctrl.cast_servant_skill = servant
        self.ctrl.cast_master_skill = master
        self.engine._is_forbidden_skill = MagicMock(return_value=False)
        self.first.begin_wave(3, 3, turn, False, identity)
        self.assertTrue(self.engine._execute_turn_actions(turn, 3))
        expected = [(2, 1, None), (3, (2,4)), (2, 2, 1)]
        self.assertEqual(calls, expected)
        for succeeds in (True, False):
            calls.clear()
            replay = FirstClearReplay(self.first.waves)
            self.ctrl.first_clear_replay = replay
            self.engine.party_slot_to_screen_slot = identity.copy()
            replay.begin_wave(3, 3, turn, True, identity)
            self.assertIsNotNone(replay.reference)
            if not succeeds:
                self.ctrl.cast_master_skill = lambda skill, swap: master(skill, swap) and False
            self.assertEqual(self.engine._execute_turn_actions(turn, 3), succeeds)
            self.assertEqual(calls, expected if succeeds else expected[:2])
            self.assertEqual(self.engine.party_slot_to_screen_slot[4], 2 if succeeds else 4)
        self.first.current.actions.pop()
        incomplete = FirstClearReplay(self.first.waves)
        incomplete.begin_wave(3, 3, turn, True, identity)
        self.assertIsNone(incomplete.reference)

    def test_skill_handoff_expires_on_input_and_does_not_survive_cancellation(self):
        replay = self.replay()
        self.ctrl.wait_for_combat_command_ready = MagicMock(return_value=False)
        self.ctrl._last_input_at = 1
        with patch("src.core.controller.time.monotonic",return_value=10):
            for at, input_at, expected in [(9.9,1,True),(9,1,False),(9.9,0,False)]:
                self.ctrl._replay_skill_handoff = (replay.current,at,input_at,object())
                self.assertEqual(self.ctrl._skill_preflight(1),expected)
            self.ctrl.cancel_event = SimpleNamespace(is_set=lambda: True)
            self.assertFalse(self.ctrl._skill_preflight(1))
