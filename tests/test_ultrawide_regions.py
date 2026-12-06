"""OCR coordinates on a 2640x1216 display with a centered 16:9 playfield."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from src.core.controller import FGOController
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.auto_party_assembler import _centered_x
from src.strategy.craft_essence_picker import CraftEssencePicker
from src.strategy.daily_missions import DailyMissions
from src.strategy.screen_detector import GameScreen, ScreenDetector
from src.strategy.smart_engine import SmartEngine
from src.strategy.weekly_missions import WeeklyMissions, WeeklySnapshot


def cx(base_x):
    return round(174 + base_x * 0.8188)


def word(label, base_x, y):
    x = cx(base_x)
    box = [[x - 20, y - 10], [x + 20, y - 10], [x + 20, y + 10], [x - 20, y + 10]]
    return box, label, 0.99


class UltrawideScreenTests(unittest.TestCase):
    def detect(self, expected, *words):
        with Image.new("RGB", (2640, 1216), "gray") as frame:
            with patch.object(ScreenDetector, "run_ocr", return_value=words):
                screen, _, details = ScreenDetector.detect(frame, centered_x=cx)
        self.assertEqual(screen, expected)
        return details

    def test_bottom_menu(self):
        entries = (("终端", 200), ("召唤", 960), ("个人空间", 1710))
        details = self.detect(GameScreen.BOTTOM_MENU, word("关闭", 1500, 700),
                              *(word(label, x, 960) for label, x in entries))
        self.assertEqual(details["menu_entries"], {label: (cx(x), 960) for label, x in entries})

    def test_menu_section(self):
        details = self.detect(GameScreen.MENU_SECTION, word("关闭", 240, 65),
                              word("好友", 1410, 60), word("好友数", 900, 400))
        self.assertEqual(details["close_coord"], (cx(240), 65))

    def test_party_confirm(self):
        details = self.detect(GameScreen.PARTY_CONFIRM, word("开始任务", 1450, 980))
        self.assertEqual(details["start_coord"], (cx(1450), 980))

    def test_summon_result(self):
        details = self.detect(GameScreen.SUMMON_RESULT, word("关闭", 240, 60), word("已召唤", 960, 500))
        self.assertEqual(details["close_coord"], (cx(240), 60))

    def test_battle_card_select(self):
        with patch.object(AnchorVerifier, "has_card_portraits", return_value=True), \
             patch.object(AnchorVerifier, "is_attack_button_ready", return_value=False), \
             patch.object(AnchorVerifier, "is_card_select_back_button_present", return_value=False):
            self.detect(GameScreen.BATTLE_CARD_SELECT, word("BATTLE 1/3", 1300, 60),
                        word("Arts", 650, 840), word("Quick", 920, 840), word("Back", 1550, 980))

    def test_main_menu(self):
        self.detect(GameScreen.MAIN_MENU, word("菜单", 1500, 990), word("行动力", 250, 990))

    def test_workshop_fallback(self):
        details = self.detect(GameScreen.DAVINCI_WORKSHOP, word("魔力棱镜交换", 950, 400))
        self.assertEqual(details["close_coord"], (cx(121), 40))

    def test_attack_button(self):
        ocr = [word("ATTACK", 500, 930), word("攻击威力提升", 1400, 930), word("攻击", 1450, 930)]
        self.assertEqual(ScreenDetector.find_attack_button_coordinate(ocr), (cx(1450), 930))


class UltrawideOCRInputTests(unittest.TestCase):
    def setUp(self):
        self.engine = Mock()
        self.engine.is_cancelled.return_value = False
        self.raw = Image.new("RGB", (2640, 1216))
        self.engine.ctrl.screencap.return_value = self.raw

    def test_apple_recovery_saves_raw_and_reads_normalized_frame(self):
        from src.strategy.ap_recovery import AppleRecovery
        with TemporaryDirectory() as directory, patch.object(ScreenDetector, "run_ocr") as read:
            frame, _ = AppleRecovery(self.engine.ctrl, report_dir=directory).frame("apple")
            self.assertEqual(frame.size, (1920, 1080))
            read.assert_called_once_with(frame)
            with Image.open(next(Path(directory).glob("*_apple.png"))) as report:
                self.assertEqual(report.size, self.raw.size)

    def test_recorded_start_uses_normalized_button_coordinate(self):
        from src.workflows.recorded_farm import RecordedFarmRunner
        runner = object.__new__(RecordedFarmRunner)
        start = word("开始任务", 1450, 980)
        with patch.object(ScreenDetector, "run_ocr", return_value=[start]) as read, patch.object(runner, "execute_turns"):
            runner.start_battle(self.engine, [], Mock())
        self.assertEqual(read.call_args.args[0].size, (1920, 1080))
        self.engine.ctrl.click.assert_called_once_with(cx(1450), 980, delay_after=2)

    def test_daily_quest_cost_and_ap_use_normalized_frames(self):
        from src.strategy import quest_resources as resources
        target = SimpleNamespace(quest_id="daily_test", game_id=1, phase=1, kind="daily", ap_per_run=40)
        with patch.object(resources, "quest_binding", return_value={"id": 1, "phase": 1}), \
             patch.object(resources, "navigate_daily_quest", return_value=True), \
             patch.object(ScreenDetector, "detect", return_value=(GameScreen.CHALDEA_GATE, None, {})), \
             patch.object(ScreenDetector, "find_target_quest_coordinate", return_value=(1500, 510)), \
             patch.object(ScreenDetector, "run_ocr", return_value=[word("AP40", 1500, 600)]) as read, \
             patch.object(resources, "current_ap", return_value=(90, 140)) as current:
            observation = resources.inspect_battle_quest(self.engine, target)
        self.assertEqual(observation["card_ap"], 40)
        self.assertEqual([c.args[0].size for c in read.call_args_list], [(1920, 1080)] * 2)
        for ocr_call, ap_call in zip(read.call_args_list, current.call_args_list):
            self.assertIs(ap_call.args[1], ocr_call.args[0])


class UltrawideActionTests(unittest.TestCase):
    def setUp(self):
        self.engine = Mock()
        self.engine.is_cancelled.return_value = False

    def test_daily_all_and_claim(self):
        missions = DailyMissions(self.engine)
        tab = word("日常", 960, 215)
        ocr = [tab, word("全部", 1320, 320), word("统一领取", 1480, 320)]
        with Image.new("RGB", (1920, 1080), "deepskyblue") as active_tab:
            with patch.object(missions, "read", return_value=(active_tab, ocr)), \
                 patch.object(missions, "scan", return_value=True):
                self.assertTrue(missions.claim([tab]))
        missions.ctrl.click.assert_any_call(cx(1480), 320, delay_after=0.8)

    def test_weekly_all_and_claim(self):
        missions = WeeklyMissions(self.engine)
        tab = word("周常", 1160, 215)
        ocr = [tab, word("全部", 1450, 320), word("统一领取", 1710, 320)]
        self.engine.get_current_screen.return_value = GameScreen.MASTER_MISSIONS, {"ocr_results": [tab]}
        self.engine.navigate_to_main_menu.return_value = True
        snapshots = [WeeklySnapshot(success=True, objectives_complete=True, all_claimed=claimed)
                     for claimed in (False, True)]
        with Image.new("RGB", (1920, 1080), "deepskyblue") as active_tab:
            with patch.object(missions, "read", return_value=(active_tab, ocr)):
                self.assertTrue(missions.enter())
                with patch.object(missions, "scan", side_effect=snapshots):
                    self.assertTrue(missions.claim())
        missions.ctrl.click.assert_any_call(cx(1710), 320, delay_after=0.8)

    def test_ce_save_and_return_to_party(self):
        picker = CraftEssencePicker(self.engine.ctrl)
        frames = [(None, [word("队伍编成", 960, 60), word("决定", 1520, 965)]),
                  (None, [word("开始任务", 1450, 980)])]
        with patch.object(picker, "frame", side_effect=frames):
            picker.back_to_party()
        picker.ctrl.click.assert_called_once_with(cx(1520), 965, delay_after=.7)

    def test_controller_and_mock_fallback_coordinates(self):
        ctrl = FGOController.__new__(FGOController)
        ctrl.width, ctrl.height = 2640, 1216
        # The real controller uses the exact viewport width before rounding.
        for controller, expected in [(ctrl, (406, 1566)), (Mock(spec=[]), (284, 1700)),
                                     (Mock(), (284, 1700))]:
            engine = SmartEngine(controller)
            for base_x, x in zip((284, 1700), expected):
                with self.subTest(controller=type(controller).__name__, base_x=base_x):
                    self.assertEqual(_centered_x(controller, base_x), x)
                    self.assertEqual(engine._centered_x(base_x), x)

    def test_assembler_rejects_boolean_coordinate(self):
        ctrl = Mock()
        ctrl.centered_x.return_value = True
        self.assertEqual(_centered_x(ctrl, 284), 284)
