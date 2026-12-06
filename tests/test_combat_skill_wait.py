import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from PIL import Image

from src.core.controller import FGOController
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.screen_detector import ScreenDetector


class TestCombatSkillWait(unittest.TestCase):
    def setUp(self):
        self.ctrl = object.__new__(FGOController)
        self.ctrl.width, self.ctrl.height = 1920, 1080
        self.ctrl.cancel_event = None
        self.ctrl.log = MagicMock()

    def test_bright_target_header_without_portraits_cannot_select(self):
        frame = Image.new('RGB', (1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/skill_target_bright_header.png') as crop:
            frame.paste(crop, (760,165))
        words = ScreenDetector.read_combat_dialog(frame)
        self.assertTrue(any(t == '请选择对象' for _,t,_ in words))
        self.assertTrue(AnchorVerifier.is_skill_target_dialog_open(frame))
        ready = Image.new('RGB', (1920,1080))
        self.ctrl.screencap = MagicMock(return_value=ready)
        self.ctrl.click = MagicMock()
        self.ctrl._safe_sleep = MagicMock()
        with patch.object(AnchorVerifier,'is_attack_button_ready',side_effect=lambda img: img is ready), \
             patch.object(ScreenDetector,'read_combat_dialog',return_value=[]):
            self.assertFalse(self.ctrl.wait_for_combat_command_ready(target_idx=1,initial=(frame,words)))
        self.ctrl.click.assert_not_called()

    def test_real_duo_and_trio_target_slots_and_unreadable_panel(self):
        fixtures = Path(__file__).parent/'fixtures'
        ready = Image.new('RGB', (1920, 1080))
        self.ctrl.screencap = MagicMock(return_value=ready)
        self.ctrl._safe_sleep = MagicMock()
        with (Image.open(fixtures/'kama_duo_skill_target.webp') as duo,
              Image.open(fixtures/'star_choice_then_target.png') as trio):
            incomplete = duo.resize((1920, 1080))
            incomplete.paste('black', (1000, 400, 1395, 750))
            for frame, targets in ((duo, [(724,540), (1194,540), None]),
                                   (trio, [(500,560), (960,560), (1440,560)]),
                                   (incomplete, [None, None, None])):
                words = ScreenDetector.read_combat_dialog(frame)
                self.assertTrue(any('请选择对象' in text for _, text, _ in words))
                for slot, expected in enumerate(targets, 1):
                    self.ctrl.click = MagicMock()
                    with self.subTest(frame=frame.size, slot=slot, expected=expected), \
                         patch.object(AnchorVerifier, 'is_attack_button_ready', side_effect=lambda f: f is ready), \
                         patch.object(ScreenDetector, 'read_combat_dialog', return_value=[]):
                        self.assertEqual(self.ctrl.wait_for_combat_command_ready(target_idx=slot, initial=(frame,words)),
                                         expected is not None)
                        if expected is None:
                            self.ctrl.click.assert_not_called()
                        else:
                            self.ctrl.click.assert_called_once_with(*expected, delay_after=.55)

    def test_ishtar_keeps_current_arts_np_only_when_skill_dialogs_are_allowed(self):
        frame = Image.new('RGB', (1920, 1080))
        ready = Image.new('RGB', (1920, 1080))
        words = [([[600,235],[1320,235],[1320,325],[600,325]], '请选择要将阿斯塔蒂·起源的宝具卡变更为何种类型', .91),
                 ([[860,807],[1060,807],[1060,861],[860,861]], '现在的类型', .88)]
        self.ctrl.click = MagicMock()
        self.ctrl.screencap = MagicMock(return_value=ready)
        with patch.object(AnchorVerifier, 'is_attack_button_ready', side_effect=lambda img: img is ready), \
             patch.object(ScreenDetector, 'read_combat_dialog', return_value=[]):
            self.assertFalse(self.ctrl.wait_for_combat_command_ready(initial=(frame,words), allow_skill_dialogs=False))
            self.ctrl.click.assert_not_called()
            self.assertTrue(self.ctrl.wait_for_combat_command_ready(initial=(frame,words)))
            self.ctrl.click.assert_called_once_with(960,590,delay_after=.55)

    def test_cast_star_choice_skill_with_and_without_followup_target(self):
        fixtures = Path(__file__).parent / "fixtures"
        self.ctrl.width, self.ctrl.height = 1920, 1080
        self.ctrl._safe_sleep = MagicMock()
        with (Image.open(fixtures / "star_choice_modal.png") as star,
              Image.open(fixtures / "combat_ready_traum.jpg") as ready,
              Image.open(fixtures / "star_choice_then_target.png") as target):
            for skill, target_idx in [(1, None), (2, 1)]:
                with self.subTest(skill=skill):
                    self.ctrl.click = MagicMock()
                    cooled = ready.copy()
                    frames = [ready, star] + ([target] if target_idx else []) + [cooled]
                    self.ctrl.screencap = MagicMock(side_effect=frames)
                    with patch.object(AnchorVerifier, "is_skill_ready", side_effect=[True, False]) as check:
                        self.assertTrue(self.ctrl.cast_servant_skill(1, skill, target_idx))
                    expected = [(111 if skill == 1 else 243, 870), (960, 638)]
                    if target_idx:
                        expected.append((500, 560))
                    self.assertEqual([c.args for c in self.ctrl.click.call_args_list], expected)
                    self.assertEqual([c.args for c in check.call_args_list], [(ready, 1, skill), (cooled, 1, skill)])

    def test_wait_for_star_choice_then_target(self):
        fixtures = Path(__file__).parent / "fixtures"
        self.ctrl.width, self.ctrl.height = 1920, 1080
        self.ctrl.click = MagicMock()
        self.ctrl._safe_sleep = MagicMock()
        with (Image.open(fixtures / "star_choice_modal.png") as star,
              Image.open(fixtures / "star_choice_then_target.png") as target,
              Image.open(fixtures / "combat_ready_traum.jpg") as ready):
            self.ctrl.screencap = MagicMock(side_effect=[target, ready])
            star_ocr = ScreenDetector.read_combat_dialog(star)
            self.assertTrue(self.ctrl.wait_for_combat_command_ready(
                timeout=5.0, target_idx=1, initial=(star, star_ocr)))
            self.assertIs(self.ctrl._take_combat_ready_frame(), ready)
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list], [(960, 638), (500, 560)])

    def test_star_choice_requires_permission_text_and_bounded_clicks(self):
        self.ctrl.width, self.ctrl.height = 1920, 1080
        with Image.open(Path(__file__).parent / "fixtures/star_choice_modal.png") as star:
            self.ctrl.screencap = MagicMock(return_value=star)
            # OCR can locate the label outside the middle button only. Use its verified center.
            title = (None, "是否消耗暴击星", .99)
            button = ([[1400, 620], [1480, 620], [1480, 660], [1400, 660]], "不消耗", .99)
            for allowed, words, clicks in [(False, [title, button], 0), (True, [title], 0),
                                           (True, [button], 0), (True, [title, button], 2)]:
                with self.subTest(allowed=allowed, words=words):
                    self.ctrl.click = MagicMock()
                    with patch.object(ScreenDetector, "read_combat_dialog", return_value=words) as read:
                        self.assertFalse(self.ctrl.wait_for_combat_command_ready(allow_skill_dialogs=allowed))
                    # 每次点击后核对新帧，包括达到重试上限时的最后一帧。
                    self.assertEqual(read.call_count, clicks + 1)
                    self.assertEqual([c.args for c in self.ctrl.click.call_args_list], [(960, 638)] * clicks)

    def test_star_choice_maps_recognized_button_position_to_stage(self):
        self.ctrl.width, self.ctrl.height = 2640, 1216
        self.ctrl.click = MagicMock()
        self.ctrl._safe_sleep = MagicMock()
        words = [(None, "消耗暴击星", .99),
                 ([[985, 640], [1015, 640], [1015, 660], [985, 660]], "不消耗", .99)]
        fixtures = Path(__file__).parent / "fixtures"
        with Image.open(fixtures / "star_choice_modal.png") as star, Image.open(fixtures / "combat_ready_traum.jpg") as ready:
            self.ctrl.screencap = MagicMock(return_value=ready)
            with patch.object(ScreenDetector, "read_combat_dialog", return_value=[]):
                self.assertTrue(self.ctrl.wait_for_combat_command_ready(initial=(star, words)))
        self.ctrl.click.assert_called_once_with(993, 650, delay_after=.55)

    def test_open_command_cards_blocks_star_choice_geometry_and_each_keyword(self):
        self.ctrl.click = MagicMock()
        fixtures = Path(__file__).parent / "fixtures"
        with Image.open(fixtures / "star_choice_modal.png") as star, Image.open(fixtures / "combat_ready_traum.jpg") as ready:
            for frame, label in [(star, ""), (ready, "不消耗"), (ready, "消耗暴击星"), (ready, "追加效果")]:
                self.ctrl.screencap = MagicMock(return_value=frame)
                with patch.object(self.ctrl, "_read_skill_dialog", return_value=[(None, label, .99)]):
                    self.assertIsNone(self.ctrl.open_command_cards())
            self.ctrl.click.assert_not_called()

    @patch.object(AnchorVerifier, 'is_star_choice_dialog_open', lambda frame: False)
    def test_confirmation_and_target_selection_do_not_consume_animation_wait(self):
        now = [0.0]
        def advance(seconds):
            now[0] += seconds
        self.ctrl.click = MagicMock(side_effect=lambda *a, **k: advance(k.get("delay_after", 0)))
        self.ctrl._safe_sleep = advance
        self.ctrl.screencap = MagicMock(side_effect=["confirm", "target", "animation", "ready"])
        def ocr(frame):
            advance(1.5)  # Real OCR/ADB can use most of the old six-second budget.
            title = {"confirm": "技能使用", "target": "请选择对象"}.get(frame)
            return [(None, title, 1)] if title else []
        with patch("src.core.controller.time.time", side_effect=lambda: now[0]), \
             patch("src.core.controller.time.sleep", side_effect=advance), \
             patch.object(ScreenDetector, "read_combat_dialog", side_effect=ocr), \
             patch.object(AnchorVerifier, "is_skill_confirm_dialog_open", side_effect=lambda f: f == "confirm"), \
             patch.object(AnchorVerifier, "is_skill_target_dialog_open", side_effect=lambda f: f == "target"), \
             patch.object(AnchorVerifier, "skill_target_positions", return_value=((500,560),(960,560),(1440,560))), \
             patch.object(AnchorVerifier, "is_attack_button_ready", side_effect=lambda f: f == "ready"):
            self.assertTrue(self.ctrl.wait_for_combat_command_ready(timeout=6, target_idx=1))
        self.assertGreater(now[0], 6)
        self.assertEqual([c.args[:2] for c in self.ctrl.click.call_args_list], [(1260, 615), (500, 560)])

    @patch.object(AnchorVerifier, 'is_star_choice_dialog_open', lambda frame: False)
    def test_lingering_confirm_then_ready_only_clicks_decide_once(self):
        self.ctrl.screencap = MagicMock(side_effect=["confirm", "confirm", "ready"])
        self.ctrl.click = MagicMock()
        self.ctrl._safe_sleep = MagicMock()
        with (patch.object(ScreenDetector, "read_combat_dialog", side_effect=lambda f:
                          [(None, "技能使用", 1)] if f == "confirm" else []),
              patch.object(AnchorVerifier, "is_skill_confirm_dialog_open", side_effect=lambda f: f == "confirm"),
              patch.object(AnchorVerifier, "is_skill_target_dialog_open", return_value=False),
              patch.object(AnchorVerifier, "is_attack_button_ready", side_effect=lambda f: f == "ready")):
            self.assertTrue(self.ctrl.wait_for_combat_command_ready())
        self.ctrl.click.assert_called_once_with(1260, 615, delay_after=.55)

    def test_persistent_confirm_recovers_only_verified_self_skill_cooldown(self):
        fixture = Path(__file__).parent / "fixtures"
        with Image.open(fixture / "perception_dialog_confirm.png") as img:
            confirm = img.copy()
        with Image.open(fixture / "combat_ready_traum.jpg") as img:
            ready = img.copy()
        words = ScreenDetector.read_combat_dialog(confirm)
        for slot, cooldown, expected in [((1, 3), True, True), ((1, 3), False, False), (None, True, False)]:
            with self.subTest(slot=slot, cooldown=cooldown):
                now = [0]
                def advance(delay): now[0] += delay
                self.ctrl._safe_sleep = advance
                self.ctrl.click = MagicMock()
                self.ctrl.screencap = MagicMock(side_effect=lambda **kw: ready if self.ctrl.click.call_count == 2 else confirm)
                with (patch("src.core.controller.time.time", side_effect=lambda: now[0]),
                      patch.object(ScreenDetector, "run_ocr", return_value=words),
                      patch.object(ScreenDetector, "read_combat_dialog", return_value=words),
                      patch.object(AnchorVerifier, "is_skill_ready", return_value=not cooldown) as check):
                    self.assertEqual(self.ctrl.wait_for_combat_command_ready(
                        timeout=.3, initial=(confirm, words), self_skill_slot=slot), expected)
                    if slot:
                        check.assert_called_once_with(ready, 1, 3)
                self.assertEqual(self.ctrl.click.call_count, 2)

    @patch.object(AnchorVerifier, 'is_star_choice_dialog_open', lambda frame: False)
    def test_animation_with_target_like_pixels_does_not_click_a_servant(self):
        self.ctrl.screencap = MagicMock(side_effect=["animation", "ready"])
        self.ctrl.click = MagicMock()
        self.ctrl._safe_sleep = MagicMock()
        with patch.object(ScreenDetector, "read_combat_dialog", return_value=[]), \
             patch.object(AnchorVerifier, "is_skill_confirm_dialog_open", return_value=False), \
             patch.object(AnchorVerifier, "is_skill_target_dialog_open", side_effect=lambda f: f == "animation"), \
             patch.object(AnchorVerifier, "is_attack_button_ready", side_effect=lambda f: f == "ready"):
            self.assertTrue(self.ctrl.wait_for_combat_command_ready())
        self.ctrl.click.assert_not_called()

    def test_ready_attack_button_without_consumed_skill_is_not_success(self):
        self.ctrl.wait_for_combat_command_ready = MagicMock(return_value=True)
        self.ctrl.screencap = MagicMock(return_value=Image.new('RGB', (1920, 1080)))
        self.ctrl.click = MagicMock()
        with patch.object(AnchorVerifier, "is_skill_ready", return_value=True), \
             patch.object(AnchorVerifier, "is_attack_button_ready", return_value=False):
            self.assertFalse(self.ctrl.cast_servant_skill(2, 2, 1))

    def test_target_dialog_after_early_command_frame_finishes_same_skill(self):
        fresh, target, cooled = (Image.new('RGB',(1920,1080)) for _ in range(3))
        self.ctrl._skill_preflight = MagicMock(return_value=True)
        self.ctrl._take_combat_ready_frame = MagicMock(side_effect=[fresh,fresh,cooled])
        self.ctrl.screencap = MagicMock(side_effect=[fresh,target])
        self.ctrl.wait_for_combat_command_ready = MagicMock(return_value=True)
        self.ctrl.click = MagicMock()
        self.ctrl._safe_sleep = MagicMock()
        words=[(None,'请选择对象',.99)]
        with (patch.object(self.ctrl,'_read_skill_dialog',side_effect=lambda f: words if f is target else []),
              patch.object(AnchorVerifier,'is_skill_ready',side_effect=lambda f,*_: f is not cooled),
              patch.object(AnchorVerifier,'is_attack_button_ready',side_effect=lambda f: f is not target),
              patch.object(AnchorVerifier,'is_skill_target_dialog_open',side_effect=lambda f: f is target),
              patch.object(AnchorVerifier,'is_skill_confirm_dialog_open',return_value=False)):
            self.assertTrue(self.ctrl.cast_servant_skill(3,3,1))
        self.ctrl.click.assert_called_once_with(1328,870,delay_after=.62)
        self.ctrl.wait_for_combat_command_ready.assert_called_with(timeout=10,target_idx=1,initial=(target,words))

    def test_master_skill_propagates_wait_failure(self):
        self.ctrl.wait_for_combat_command_ready = MagicMock(side_effect=[True, False])
        self.ctrl.screencap = MagicMock()
        self.ctrl.click = MagicMock()
        with patch.object(AnchorVerifier, "is_master_skill_panel_open", return_value=True), \
             patch.object(AnchorVerifier, "is_master_skill_ready", return_value=True), \
             patch.object(self.ctrl, "_wait_for_master_response", return_value="animation"):
            self.assertFalse(self.ctrl.cast_master_skill(1, 1))

    def test_visible_skill_confirmation_prevents_retry_that_would_dismiss_it(self):
        self.ctrl.wait_for_combat_command_ready=MagicMock(return_value=True)
        self.ctrl.screencap=MagicMock(return_value='oberon_confirmation')
        self.ctrl.click=MagicMock()
        with patch.object(AnchorVerifier,'is_skill_ready',side_effect=[True,True,False]), \
             patch.object(AnchorVerifier,'is_attack_button_ready',return_value=True), \
             patch.object(AnchorVerifier,'is_skill_confirm_dialog_open',return_value=False), \
             patch.object(AnchorVerifier,'is_skill_target_dialog_open',return_value=False), \
             patch.object(ScreenDetector,'read_combat_dialog',return_value=[(None,'技能使用',.99)]):
            self.assertTrue(self.ctrl.cast_servant_skill(2,3,1))
        self.ctrl.click.assert_called_once_with(852,870,delay_after=.62)


if __name__ == "__main__":
    unittest.main()
