"""
Unit Tests for MAA/FGA Stability, Anchor Verification, and Closed-Loop Actions
"""

import sys
import time
import unittest
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

root_dir = Path(__file__).resolve().parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

import numpy as np
from PIL import Image, ImageDraw
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.screen_detector import ScreenDetector, GameScreen


class TestAnchorAndStability(unittest.TestCase):
    """测试 MAA 画面消抖与 FGA 颜色锚点系统"""

    def test_star_choice_blocks_attack_with_either_star_balance(self):
        with Image.open(Path(__file__).parent / "fixtures/star_choice_modal.png") as img:
            enabled = img.copy()
            enabled.paste(img.crop((820, 610, 1100, 665)), (1300, 610))
            for frame in (img, enabled, img.resize((1280, 720)).convert("RGBA")):
                self.assertTrue(AnchorVerifier.is_star_choice_dialog_open(frame))
                self.assertFalse(AnchorVerifier.is_attack_button_ready(frame))
                self.assertTrue(AnchorVerifier.may_have_combat_modal(frame))
                self.assertFalse(AnchorVerifier.is_skill_confirm_dialog_open(frame))
                self.assertFalse(AnchorVerifier.is_skill_target_dialog_open(frame))

    def test_target_over_star_choice(self):
        with Image.open(Path(__file__).parent / "fixtures/star_choice_then_target.png") as frame:
            self.assertTrue(AnchorVerifier.is_skill_target_dialog_open(frame))
            self.assertFalse(AnchorVerifier.is_star_choice_dialog_open(frame))
            self.assertFalse(AnchorVerifier.is_attack_button_ready(frame))
            words = ScreenDetector.read_combat_dialog(frame)
            self.assertTrue(any("请选择对象" in text for _, text, _ in words))

            transition = frame.copy()
            transition.paste("black", (1635, 190, 1675, 235))
            self.assertFalse(AnchorVerifier.is_skill_target_dialog_open(transition))
            self.assertFalse(AnchorVerifier.is_star_choice_dialog_open(transition))

    def test_other_fixture_images_do_not_match_star_choice(self):
        for path in (Path(__file__).parent / "fixtures").iterdir():
            if path.name != "star_choice_modal.png" and path.suffix in {".png", ".jpg", ".webp"}:
                with self.subTest(image=path.name), Image.open(path) as img:
                    self.assertFalse(AnchorVerifier.is_star_choice_dialog_open(img))

    def test_disabled_master_still_allows_command_cards(self):
        image = Image.new("RGB", (1920, 1080), (30, 30, 30))
        draw = ImageDraw.Draw(image)
        draw.line([(1644, 138), (1768, 14), (1892, 138)], fill="white", width=4)
        draw.rectangle((1650, 815, 1800, 915), fill=(18, 160, 250))
        self.assertFalse(AnchorVerifier.is_attack_button_ready(image))
        draw.rectangle((1745, 282, 1840, 348), fill=(16, 54, 112))
        self.assertTrue(AnchorVerifier.is_attack_button_ready(image))
        draw.rectangle((1640, 0, 1896, 188), fill=(30, 30, 30))
        self.assertFalse(AnchorVerifier.is_attack_button_ready(image))

    def test_ares_commands_require_menu_and_portrait(self):
        with Image.open(Path(__file__).parent / 'fixtures/ares_commands.webp') as image:
            self.assertTrue(AnchorVerifier.is_attack_button_ready(image))
            for region in ((1745, 282, 1840, 348), (1745, 435, 1840, 510), (43, 605, 443, 835)):
                with self.subTest(region=region):
                    frame = image.copy()
                    frame.paste('black', region)
                    self.assertFalse(AnchorVerifier.is_attack_button_ready(frame))

    def test_sealed_skills_are_unavailable_with_different_underlying_icons(self):
        frame = Image.new('RGB', (1920, 1080))
        for status in ('sealed', 'incapacitated'):
            with Image.open(Path(__file__).parent / f'fixtures/ganesha_{status}_skills.png') as image:
                frame.paste(image, (65, 818))
            for skill in (1, 2, 3):
                self.assertFalse(AnchorVerifier.is_skill_ready(frame, 1, skill))

    def test_card_color_uses_badges_under_different_portraits(self):
        fixtures = Path(__file__).parent / 'fixtures'
        with Image.open(fixtures / 'ganesha_card_labels.webp') as strip:
            frame = Image.new('RGB', (1920, 1080))
            frame.paste(strip.resize((1920, 290)), (0, 650))
            self.assertEqual(AnchorVerifier.detect_command_card_colors(frame),
                             ['Quick', 'Arts', 'Arts', 'Buster', 'Arts'])
            frame.paste('black', (0, 650, 384, 940))
            with self.assertRaisesRegex(ValueError, '第1张'):
                AnchorVerifier.detect_command_card_colors(frame)
        with Image.open(fixtures / 'command_cards_percival.png') as frame:
            self.assertEqual(AnchorVerifier.detect_command_card_colors(frame),
                             ['Arts', 'Arts', 'Buster', 'Arts', 'Quick'])

    def test_frame_stability_detection(self):
        """测试连续相同帧判定为绝对静止，动态帧判定为动画过渡"""
        # 两张相同帧
        img1 = Image.new("RGB", (1920, 1080), (128, 128, 128))
        img2 = Image.new("RGB", (1920, 1080), (128, 128, 128))

        is_stable, diff = AnchorVerifier.is_frame_stable(img1, img2, threshold=0.012)
        self.assertTrue(is_stable)
        self.assertEqual(diff, 0.0)

        # 两张剧烈变动帧 (模拟转场/淡入淡出动画)
        img3 = Image.new("RGB", (1920, 1080), (240, 240, 240))
        is_stable_moving, diff_moving = AnchorVerifier.is_frame_stable(img1, img3, threshold=0.012)
        self.assertFalse(is_stable_moving)
        self.assertGreater(diff_moving, 0.3)

    def test_card_select_back_button_anchor(self):
        """测试 FGA 标准选卡界面右下角蓝色 Back 按钮 HSV 颜色检测"""
        # 1. 构造一个包含右下角蓝色 Back 按钮特征的画面
        img_blue = Image.new("RGB", (1920, 1080), (30, 30, 30))
        # 在 [930:1050, 1580:1890] 区域填入 FGA 典型的蓝色按键 RGB (35, 110, 225)
        arr = np.array(img_blue)
        arr[950:1030, 1620:1850] = [35, 110, 225]
        img_with_back = Image.fromarray(arr)

        has_back = AnchorVerifier.is_card_select_back_button_present(img_with_back)
        self.assertFalse(has_back, "单独的蓝色区域不能证明选卡托盘已展开")

        # 2. 构造一个无蓝色按键的常规战斗画面
        img_no_blue = Image.new("RGB", (1920, 1080), (40, 40, 40))
        has_back_neg = AnchorVerifier.is_card_select_back_button_present(img_no_blue)
        self.assertFalse(has_back_neg, "无蓝色按键时应返回 False！")

    def test_start_quest_gold_button_anchor(self):
        """测试出击编队右下角金色开始任务按钮 HSV 检测"""
        img_gold = Image.new("RGB", (1920, 1080), (30, 30, 30))
        # 在 [940:1060, 1550:1890] 区域填入金色 RGB (225, 175, 40)
        arr = np.array(img_gold)
        arr[960:1040, 1600:1850] = [225, 175, 40]
        img_with_start = Image.fromarray(arr)

        has_start = AnchorVerifier.is_start_quest_button_present(img_with_start)
        self.assertTrue(has_start, "应当正确检测到右下角金色出击按钮锚点！")

    def test_wave_extraction(self):
        """测试从 OCR 文本中提取当前战斗 Wave 轮数"""
        samples = [
            ([[[50, 30], [200, 30], [200, 70], [50, 70]], "BATTLE 1/3", 0.99], 1),
            ([[[60, 35], [220, 35], [220, 75], [60, 75]], "BATTLE 2/3", 0.98], 2),
            ([[[50, 30], [200, 30], [200, 70], [50, 70]], "BATTLE3/3", 0.99], 3),
            ([[[80, 40], [150, 40], [150, 80], [80, 80]], "Wave 2/3", 0.97], 2),
            ([[[70, 30], [130, 30], [130, 70], [70, 70]], "3/3", 0.95], 3),
        ]
        for dummy_box, expected_wave in samples:
            wave = AnchorVerifier.extract_battle_wave([dummy_box])
            self.assertEqual(wave, expected_wave, f"应当提取到 Wave {expected_wave}，实际: {wave}")

    def test_turn_hud_recovers_number_missing_from_full_frame_ocr(self):
        frame = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent / 'fixtures/battle_turn_hud.png') as crop:
            frame.paste(crop, (1290, 120))
        self.assertEqual(ScreenDetector.read_battle_turn(frame), 1)

    def test_card_select_precedence_over_combat(self):
        """测试选卡界面具有最高优先级，绝不因顶部残存 BATTLE 1/3 文本而误判为常规战斗"""
        # 模拟选卡界面：顶部有 BATTLE 1/3，右下角有蓝色 Back 按钮与指令卡
        with Image.open(Path(__file__).parent / "fixtures/command_cards_percival.png") as image:
            test_img = image.copy()

        # 模拟 OCR 结果同时包含 BATTLE 1/3 与 Back
        dummy_ocr = [
            ([[50, 30], [200, 30], [200, 70], [50, 70]], "BATTLE 1/3", 0.99),
            ([[1650, 960], [1800, 960], [1800, 1020], [1650, 1020]], "Back", 0.98),
            ([[300, 700], [500, 700], [500, 800], [300, 800]], "Buster", 0.95),
            ([[700, 700], [900, 700], [900, 800], [700, 800]], "Arts", 0.95),
        ]

        import unittest.mock as mock
        with mock.patch.object(ScreenDetector, "run_ocr", return_value=dummy_ocr):
            screen, conf, details = ScreenDetector.detect(test_img)
            self.assertEqual(screen, GameScreen.BATTLE_CARD_SELECT)
            self.assertEqual(details.get("wave"), 1)
            print(f"√ 选卡界面优先级测试通过: 正确识别为 {screen.value}，Wave 轮数: {details.get('wave')}")

    def test_controller_wait_for_still(self):
        """测试控制器 wait_for_still 消抖在画面稳定时提前退出"""
        from unittest.mock import MagicMock, patch
        from src.core.controller import FGOController

        # 构造 mock 控制器
        with patch.object(FGOController, "__init__", lambda self: None):
            ctrl = FGOController()
            ctrl.cancel_event = None
            ctrl.log_cb = lambda msg: None
            ctrl._safe_sleep = lambda s: None

            stable_img = Image.new("RGB", (1920, 1080), (100, 100, 100))
            ctrl.screencap = MagicMock(return_value=stable_img)

            t0 = time.time()
            result_img = ctrl.wait_for_still(timeout=1.0, min_still_duration=0.1, check_interval=0.02)
            self.assertEqual(result_img, stable_img)
            print("√ 控制器 wait_for_still 消抖测试通过: 画面静止时快速返回！")

    def test_controller_click_and_verify(self):
        """测试控制器 click_and_verify 闭环动作在条件满足时成功，否则重试"""
        from unittest.mock import MagicMock, patch
        from src.core.controller import FGOController

        with patch.object(FGOController, "__init__", lambda self: None):
            ctrl = FGOController()
            ctrl.cancel_event = None
            ctrl.click = MagicMock()
            ctrl._safe_sleep = lambda s: None

            # 模拟第 2 次尝试时校验成功
            call_count = 0
            def mock_verify():
                nonlocal call_count
                call_count += 1
                return call_count >= 2

            success = ctrl.click_and_verify(960, 540, verify_fn=mock_verify, timeout=1.0, interval=0.1, max_retries=2)
            self.assertTrue(success)
            self.assertGreaterEqual(ctrl.click.call_count, 1)
            print("√ 控制器 click_and_verify 闭环动作测试通过！")


if __name__ == "__main__":
    unittest.main()
