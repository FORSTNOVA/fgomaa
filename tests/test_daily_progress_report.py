from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from src.workflows.daily_runner import DailyRunner
from src.strategy.smart_engine import SmartEngine
from src.strategy.screen_detector import GameScreen


class TestDailyProgressReport(unittest.TestCase):
    def test_device_error_reaches_live_log_and_report(self):
        manager = MagicMock()
        manager.select_device.side_effect = ValueError("请选择目标设备")
        runner = DailyRunner(device_manager=manager)
        with patch.object(runner, "log", wraps=runner.log) as live_log:
            report = runner.run()
        self.assertFalse(report.success)
        self.assertEqual(report.logs, ["[错误] 请选择目标设备"])
        live_log.assert_called_once_with(report, report.logs[0])

    def test_partial_failure_preserves_actual_progress_and_strategy(self):
        manager = MagicMock()
        manager.select_device.return_value = SimpleNamespace(serial="test", model="test")
        engine = SimpleNamespace(run_reactive_daily=lambda **_: False, active_strategy=None,
            last_daily_strategy="verified", daily_progress={"story_summon_completed": True,
                "fp_summon_completed": False, "quest_clears": 1, "master_mission_claimed": False})
        with patch("src.workflows.daily_runner.FGOController"), \
             patch("src.workflows.daily_runner.SmartEngine", return_value=engine):
            report = DailyRunner(device_manager=manager).run()
        self.assertFalse(report.success)
        self.assertTrue(report.story_summon_completed)
        self.assertEqual(report.quest_clears, 1)
        self.assertFalse(report.master_mission_claimed)
        self.assertEqual(report.matched_team_strategy, "verified")

    def test_map_menu_requires_expanded_bar_and_destination_confirmation(self):
        engine = SmartEngine(MagicMock(cancel_event=None), log_callback=lambda _: None)
        entry = (GameScreen.BOTTOM_MENU, {"menu_entries": {"召唤": (960,962), "终端": (204,961)}})
        source = (GameScreen.REGIONAL_MAP, {"ocr_results": [
            ([[1770,969],[1790,969],[1790,989],[1770,989]], "菜单", .99)]})
        engine.get_current_screen = MagicMock(side_effect=[source, entry, (GameScreen.LOADING, {}),
                                                          (GameScreen.SUMMON_SCREEN, {})])
        with patch("src.strategy.smart_engine.time.sleep"):
            self.assertTrue(engine._navigate_bottom_menu(*source, GameScreen.SUMMON_SCREEN))
        self.assertEqual([c.args for c in engine.ctrl.click.call_args_list], [(1780,979),(960,962)])
        engine.ctrl.click.reset_mock()
        engine.get_current_screen = MagicMock(return_value=(GameScreen.SUMMON_SCREEN, {}))
        self.assertFalse(engine._navigate_bottom_menu(*entry, GameScreen.MAIN_MENU))
        engine.ctrl.click.assert_called_once_with(204,961,delay_after=1.0)

    def test_unknown_screen_limit_is_failure_even_when_tasks_are_disabled(self):
        ctrl = MagicMock(cancel_event=None)
        engine = SmartEngine(ctrl, log_callback=lambda _: None)
        engine.get_current_screen = MagicMock(return_value=(GameScreen.UNKNOWN, {}))
        with patch("src.strategy.smart_engine.time.sleep"):
            self.assertFalse(engine.run_reactive_daily(repeat_runs=0, options={
                "enable_story_summon": False, "enable_fp": False,
                "enable_quest": False, "enable_reward": False}))
        self.assertEqual(engine.get_current_screen.call_count, 500)
        ctrl.click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
