from pathlib import Path
import threading
import unittest
from unittest.mock import MagicMock, patch
from PIL import Image

from src.core.controller import FGOController
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.screen_detector import ScreenDetector
from src.strategy.smart_engine import SmartEngine


def panel_frame(name):
    image = Image.new('RGB', (1920, 1080))
    image.paste(Image.open(Path(__file__).parent / 'fixtures' / f'master_panel_{name}.png'), (1280, 390))
    return image


class TestSelectiveNP(unittest.TestCase):
    def test_only_requested_slots_are_cropped_and_mapped_in_request_order(self):
        ocr = MagicMock()
        ocr.text_recognizer.return_value = ([('150%', .99)] * 2 + [('20%', .99)] * 2, 0)
        with patch.object(ScreenDetector, 'get_ocr', return_value=ocr):
            result = ScreenDetector.read_servant_np_percentages(Image.new('RGB', (1920, 1080)), slots=(3, 1, 3))
        self.assertEqual(result, {3:150, 1:20})
        self.assertEqual(len(ocr.text_recognizer.call_args.args[0]), 4)

    def test_invalid_slots_fail_before_ocr(self):
        with patch.object(ScreenDetector, 'get_ocr') as ocr:
            for slot in (0, 4, True, '1'):
                with self.assertRaises(ValueError):
                    ScreenDetector.read_servant_np_percentages(None, slots=(slot,))
            self.assertEqual(ScreenDetector.read_servant_np_percentages(None, slots=()), {})
        ocr.assert_not_called()

    def test_unreadable_unused_support_does_not_repeat_capture(self):
        engine = object.__new__(SmartEngine)
        engine.ctrl, engine.log, engine.cancel_event = MagicMock(), MagicMock(), None
        with patch.object(AnchorVerifier, 'detect_ready_skills', return_value={}), \
             patch.object(ScreenDetector, 'read_servant_np_percentages', return_value={3:100}) as read:
            self.assertEqual(engine._get_current_np_and_ready_skills(required_slots=(3,))[0], {3:100})
        engine.ctrl.screencap.assert_called_once_with(force_fresh=True, require_capture=True)
        self.assertEqual(read.call_args.kwargs['slots'], (3,))


class TestMasterTransitions(unittest.TestCase):
    def setUp(self):
        self.ctrl = object.__new__(FGOController)
        self.ctrl.width, self.ctrl.height = 1920, 1080
        self.ctrl.cancel_event = threading.Event()
        self.ctrl.log = MagicMock()
        self.ctrl.click = MagicMock()
        self.ctrl._safe_sleep = MagicMock()
        self.ctrl.wait_for_combat_command_ready = MagicMock(return_value=True)

    def test_actual_panel_and_cooldown(self):
        self.assertFalse(AnchorVerifier.is_master_skill_panel_open(panel_frame('closed')))
        self.assertTrue(AnchorVerifier.is_master_skill_panel_open(panel_frame('open')))
        self.assertTrue(AnchorVerifier.is_master_skill_panel_open(panel_frame('used')))
        self.assertTrue(AnchorVerifier.is_master_skill_ready(panel_frame('open'), 3))
        self.assertFalse(AnchorVerifier.is_master_skill_ready(panel_frame('used'), 3))
        self.assertTrue(AnchorVerifier.is_master_skill_ready(panel_frame('used'), 1))
        self.assertTrue(AnchorVerifier.is_master_skill_panel_open(panel_frame('used_raw')))
        self.assertFalse(AnchorVerifier.is_master_skill_ready(panel_frame('used_raw'), 3))
        self.assertFalse(AnchorVerifier.is_master_skill_panel_open(Image.new('RGB', (1920,1080), 'white')))

    def test_actual_cn_order_change_title_and_button(self):
        self.ctrl.screencap = MagicMock(return_value=Image.open(Path(__file__).parent/'fixtures/order_change_cn.jpg'))
        self.assertTrue(self.ctrl._wait_for_order_change())
        self.ctrl.click.assert_not_called()

    def test_ultrawide_order_change_and_swap_coordinates(self):
        self.ctrl.width, self.ctrl.height = 2640, 1216
        wide = Image.new("RGB", (2640, 1216))
        with Image.open(Path(__file__).parent / "fixtures/order_change_cn.jpg") as dialog:
            wide.paste(dialog.resize((2162, 1216)), (239, 0))
        self.ctrl.screencap = MagicMock(return_value=wide)
        order = self.ctrl._wait_for_order_change()
        self.assertIsInstance(order, Image.Image)
        self.assertEqual(order.size, (1920, 1080))
        with patch.object(self.ctrl, '_take_combat_ready_frame', side_effect=[panel_frame('open'), panel_frame('used')]), \
             patch.object(self.ctrl, '_wait_for_order_change', return_value=order), \
             patch.object(self.ctrl, '_swap_name', side_effect=['奥伯龙', '齐格', '奥伯龙']), \
             patch.object(AnchorVerifier, 'is_attack_button_ready', return_value=True), \
             patch.object(AnchorVerifier, 'front_portrait'), patch.object(AnchorVerifier, 'portrait_changed', return_value=True):
            self.assertTrue(self.ctrl.cast_master_skill(3, swap=(2, 4)))
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list[-3:]],
                         [(592, 540), (1083, 540), (960, 950)])

    def test_order_change_fixture_names_and_empty_slot(self):
        with Image.open(Path(__file__).parent / "fixtures/order_change_cn.jpg") as dialog:
            names = [self.ctrl._swap_name(dialog, slot, in_dialog=True) for slot in range(1, 7)]
            self.assertEqual(names, ["哈贝特洛特", "阿尔托莉雅", "阿尔托莉雅", "奥伯龙", "梅柳齐娜", None])
            with patch.object(ScreenDetector, "run_ocr", return_value=[]) as detect:
                self.assertEqual(self.ctrl._swap_name(dialog, 4, in_dialog=True), "奥伯龙")
                self.assertEqual([c.args[0].size for c in detect.call_args_list], [(1920, 1080), (480, 90), (528, 138)])

    def test_planned_reserve_is_required_before_either_swap_card_is_tapped(self):
        with Image.open(Path(__file__).parent/'fixtures/order_change_cn.jpg') as dialog, patch.object(
                self.ctrl, '_wait_for_order_change', return_value=dialog), patch.object(
                self.ctrl, '_take_combat_ready_frame', return_value=panel_frame('open')):
            # 该图四号奥伯龙、五号梅柳齐娜。仅姓名不同也不能提交换人。
            self.assertFalse(self.ctrl.cast_master_skill(3,swap=(2,5),expected_swap_names=('阿尔托莉雅','奥伯龙')))
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list], [(1610,470)])
        self.assertIn('梅柳齐娜',self.ctrl.log.call_args.args[0])

    def test_oberon_swap_fixture_names_and_empty_slots(self):
        with Image.open(Path(__file__).parent / "fixtures/order_change_oberon_swap.png") as dialog:
            names = [self.ctrl._swap_name(dialog, slot, in_dialog=True) for slot in range(1, 7)]
        self.assertEqual(names, ["水妃摩根", "光之高扬斯卡娅", "光之高扬斯卡娅", "奥伯龙", None, None])

    def test_kama_swap_yu_name_on_dialog_and_after_entry(self):
        dialog = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent / 'fixtures/kama_swap_names.webp') as names:
            dialog.paste(names, (80, 775))
        self.assertEqual(self.ctrl._swap_name(dialog, 1, in_dialog=True), '迦摩')
        self.assertEqual(self.ctrl._swap_name(dialog, 4, in_dialog=True), '雏罂')
        with Image.open(Path(__file__).parent / 'fixtures/kama_yu_front_name.webp') as name:
            dialog.paste(name, (240, 1030))
        self.assertEqual(self.ctrl._swap_name(dialog, 1, in_dialog=False), '雏罂')
        # 模拟局部OCR仍读出「雏罂」，但同槽实际仅有一个字。不得采用低置信读数。
        dialog.paste('black', (1026, 786, 1230, 831))
        with patch.object(ScreenDetector, 'run_ocr', side_effect=[
                [], [([[1,0],[140,0],[140,84],[1,84]], '雏罂', .53)], []]):
            self.assertNotEqual(self.ctrl._swap_name(dialog, 4, in_dialog=True), '雏罂')

    def test_swap_name_accepts_matching_reads_with_trailing_crosses(self):
        box = [[0, 0], [60, 0], [60, 30], [0, 30]]
        reads = [[], [(box, "奥伯龙", .63)], [(box, "奥伯龙××", .63)]]
        with Image.open(Path(__file__).parent / "fixtures/order_change_oberon_swap.png") as dialog, patch.object(
                ScreenDetector, "run_ocr", side_effect=reads) as detect:
            self.assertEqual(self.ctrl._swap_name(dialog, 4, in_dialog=True), "奥伯龙")
            self.assertEqual(detect.call_count, 3)

    def test_split_name_with_noise_and_punctuation_variation(self):
        def box(left, text, score):
            return ([[left, 3], [left+60, 3], [left+60, 50], [left, 50]], text, score)

        reads = [[], [box(100, "斯卡蒂", .60), box(0, "斯卡哈·", .81), box(85, "20", .95), box(220, "技能", .42)],
                 [box(0, "斯卡哈. 斯卡蒂", .72)]]
        with Image.open(Path(__file__).parent / "fixtures/order_change_cn.jpg") as dialog, patch.object(
                ScreenDetector, "run_ocr", side_effect=reads):
            self.assertEqual(self.ctrl._swap_name(dialog, 2, in_dialog=True), "斯卡哈·斯卡蒂")

    def test_same_name_requires_different_portraits_before_submit(self):
        with Image.open(Path(__file__).parent / "fixtures/order_change_cn.jpg") as fixture:
            dialog = fixture.resize((1920, 1080))
        self.assertTrue(self.ctrl._swap_cards_distinct(dialog, 2, 3))
        for distinct in (True, False):
            source = 3 if distinct else 2
            left = 120 + (source - 1) * 300
            dialog.paste(dialog.crop((left, 360, left + 180, 620)), (1020, 360))
            self.ctrl.click.reset_mock()
            with patch.object(self.ctrl, "_wait_for_order_change", return_value=dialog), patch.object(
                    self.ctrl, "_swap_name", side_effect=lambda frame, slot, in_dialog:
                        "斯卡哈·斯卡蒂" if in_dialog else "斯卡哈. 斯卡蒂"), patch.object(
                    self.ctrl, "_take_combat_ready_frame", side_effect=[panel_frame("open"), panel_frame("used")]), patch.object(
                    AnchorVerifier, "is_attack_button_ready", return_value=True), patch.object(
                    AnchorVerifier, "front_portrait"), patch.object(AnchorVerifier, "portrait_changed", return_value=True):
                self.assertEqual(self.ctrl.cast_master_skill(3, swap=(2, 4)), distinct)
            self.assertEqual(self.ctrl.click.call_count, 4 if distinct else 1)

    def test_same_skin_skadi_checks_support_badge_on_the_exchanged_slot(self):
        name = "斯卡哈·斯卡蒂"
        with Image.open(Path(__file__).parent / "fixtures/cn_skadi_swap_front.webp") as strips:
            def hud(panel, index):
                frame = panel_frame(panel)
                y = index * 221
                frame.paste(strips.crop((0, y, 284, y + 177)), (1130, 578))
                frame.paste(strips.crop((0, y + 177, 224, y + 221)), (1197, 1036))
                return frame

            friend = hud("open", 0)
            own = hud("used", 1)
            self.assertIs(self.ctrl._front_support_badge(friend, 3), True)
            self.assertIs(self.ctrl._front_support_badge(own, 3), False)
            self.assertFalse(AnchorVerifier.portrait_changed(
                AnchorVerifier.front_portrait(friend, 3), AnchorVerifier.front_portrait(own, 3)))
            self.assertEqual(self.ctrl._swap_name(own, 3, in_dialog=False), "斯卡哈斯卡蒂")
            obscured = own.copy()
            obscured.paste("black", (1255, 582, 1401, 625))
            partial = friend.copy()
            partial.paste(own.crop((1310, 582, 1401, 625)), (1310, 582))
            for unreadable in (obscured, partial):
                self.assertIsNone(self.ctrl._front_support_badge(unreadable, 3))
            # 只有相邻二号位的标记变化时，三号同名换人不成立。
            neighbor = hud("used", 0)
            neighbor.paste(own.crop((1130, 578, 1414, 755)), (654, 578))
            self.assertIs(self.ctrl._front_support_badge(neighbor, 2), False)

            read_name = self.ctrl._swap_name
            def names(frame, slot, *, in_dialog):
                return name if in_dialog else read_name(frame, slot, in_dialog=False)

            for initial, final, success in [(friend, own, True), (hud("open", 1), hud("used", 0), True),
                                            (friend, neighbor, False), (friend, obscured, False),
                                            (friend, hud("open", 1), False)]:
                with self.subTest(success=success):
                    self.ctrl.click.reset_mock()
                    self.ctrl.screencap = MagicMock(return_value=final)
                    with patch.object(self.ctrl, "_skill_preflight", return_value=True), patch.object(
                            self.ctrl, "_take_combat_ready_frame", side_effect=[initial, final]), patch.object(
                            self.ctrl, "_wait_for_order_change", return_value=True), patch.object(
                            self.ctrl, "_swap_cards_distinct", return_value=True), patch.object(
                            self.ctrl, "_swap_name", side_effect=names), patch.object(
                            AnchorVerifier, "is_attack_button_ready", return_value=True):
                        self.assertEqual(self.ctrl.cast_master_skill(
                            3, swap=(3, 4), expected_swap_names=(name, name)), success)
                    self.assertEqual([c.args for c in self.ctrl.click.call_args_list],
                                     [(1610, 470), (810, 540), (1110, 540), (960, 950)])

    def test_ultrawide_frontline_name(self):
        with Image.open(Path(__file__).parent / "fixtures/order_change_cn.jpg") as fixture:
            stage = fixture.resize((1920, 1080))
        plate = stage.crop((990, 786, 1214, 830))
        stage.paste(plate, (243, 1036))
        wide = Image.new("RGB", (2640, 1216))
        wide.paste(stage.resize((2162, 1216)), (239, 0))
        self.assertEqual(self.ctrl._swap_name(wide, 1, in_dialog=False), "奥伯龙")

    def test_order_change_accepts_two_parts_of_same_title(self):
        self.ctrl.screencap = MagicMock(return_value=panel_frame('open'))
        ocr = [
            ([[990,223],[1370,223],[1370,269],[990,269]], '分别挑选1名想要交换的成员', .62),
            ([[580,223],[960,223],[960,269],[580,269]], '请从首发成员和候补成员中，', .62),
            ([[870,912],[1050,912],[1050,961],[870,961]], '进行更替', .62),
        ]
        with patch.object(ScreenDetector, 'run_ocr', return_value=ocr):
            self.assertTrue(self.ctrl._wait_for_order_change())
        self.ctrl.click.assert_not_called()

    def test_order_change_confirms_low_confidence_title_or_button_pair(self):
        swap = [
            (None, '首发成员和候补成员中想要交换的成员', .62),
            ([[870,912],[1050,912],[1050,961],[870,961]], '进行更替', .62),
        ]
        for labels in ([('技能使用', .66)], [('决定', .64), ('取消', .65)]):
            with self.subTest(labels=labels):
                self.ctrl.click.reset_mock()
                self.ctrl.screencap = MagicMock(side_effect=['confirm', 'swap'])
                confirm = [(None, text, score) for text, score in labels]
                with patch.object(ScreenDetector, 'run_ocr', side_effect=[confirm, swap]), \
                     patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=True):
                    self.assertEqual(self.ctrl._wait_for_order_change(), 'swap')
                self.ctrl.click.assert_called_once_with(1260, 615, delay_after=.12)

    def test_order_change_rejects_insufficient_confirmation_evidence(self):
        for labels, geometry in [
            ([('技能使用', .49)], True),
            ([('决定', .64), ('取消', .49)], True),
            ([('取消', .65)], True),
            ([('决定', .64)], True),
            ([('决定', .64), ('取消', .65)], False),
        ]:
            with self.subTest(labels=labels, geometry=geometry):
                self.ctrl.screencap = MagicMock(return_value='battle')
                ocr = [(None, text, score) for text, score in labels]
                with patch.object(ScreenDetector, 'run_ocr', return_value=ocr), \
                     patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=geometry), \
                     patch('src.core.controller.time.monotonic', side_effect=[0, 0, 5]):
                    self.assertFalse(self.ctrl._wait_for_order_change())
                self.ctrl.click.assert_not_called()

    def test_target_like_battle_pixels_without_title_are_not_popup(self):
        from src.strategy.screen_detector import GameScreen
        image = Image.open(Path(__file__).parent/'fixtures/combat_ready_traum.jpg')
        with patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=True):
            self.assertNotEqual(ScreenDetector.detect(image)[0], GameScreen.POPUP_DIALOG)

    def test_open_panel_is_not_toggled_closed_and_swap_requires_window(self):
        self.ctrl.screencap = MagicMock(return_value=panel_frame('open'))
        with patch.object(self.ctrl, '_wait_for_order_change', return_value=False):
            self.assertFalse(self.ctrl.cast_master_skill(3, swap=(2, 4)))
        self.ctrl.click.assert_called_once_with(1610, 470, delay_after=.12)

    def test_successful_swap_requires_consumed_skill(self):
        for final, name, changed, expected in [('used','奥伯龙',True,True), ('open','奥伯龙',True,False),
                                               ('used','齐格',True,False), ('used','奥伯龙',False,False)]:
            self.ctrl.click.reset_mock()
            self.ctrl.screencap = MagicMock(return_value=panel_frame(final))
            with patch.object(self.ctrl, '_take_combat_ready_frame', side_effect=[panel_frame('open'), panel_frame(final)]), \
                 patch.object(self.ctrl, '_wait_for_order_change', return_value=True), \
                 patch.object(self.ctrl, '_swap_name', side_effect=['奥伯龙','阿尔托莉雅',name,name,name]), \
                 patch.object(AnchorVerifier, 'is_attack_button_ready',return_value=True), \
                 patch.object(AnchorVerifier, 'front_portrait'), patch.object(AnchorVerifier,'portrait_changed',return_value=changed):
                self.assertEqual(self.ctrl.cast_master_skill(3, swap=(2, 4)), expected)
            self.assertEqual([c.args[:2] for c in self.ctrl.click.call_args_list],
                             [(1610,470), (510,540), (1110,540), (960,950)])

    def test_invalid_swap_never_clicks(self):
        for swap in ((2,3), (4,1), (1,7), (True,4), (1,)):
            self.assertFalse(self.ctrl.cast_master_skill(3, swap=swap))
        self.ctrl.click.assert_not_called()

    def test_cancelled_panel_wait_stops_without_capture(self):
        self.ctrl.cancel_event.set()
        self.ctrl.screencap = MagicMock()
        self.assertIsNone(self.ctrl._wait_for_master_panel())
        self.assertFalse(self.ctrl._wait_for_order_change())
        self.ctrl.screencap.assert_not_called()

    def test_order_change_error_never_selects_slots(self):
        self.ctrl.screencap = MagicMock(return_value=panel_frame('open'))
        with patch.object(ScreenDetector, 'run_ocr', return_value=[(None,'无法使用技能',.99)]):
            self.assertFalse(self.ctrl._wait_for_order_change())
        self.ctrl.click.assert_not_called()

    def test_order_change_confirmation_requires_its_own_window(self):
        self.ctrl.screencap = MagicMock(side_effect=['confirm','swap'])
        with patch.object(ScreenDetector, 'run_ocr', side_effect=[[([[800,300],[1100,300],[1100,350],[800,350]],'技能使用',.99)],[([[700,900],[1200,900],[1200,980],[700,980]],'进行更替',.99),([[500,210],[1400,210],[1400,270],[500,270]],'请从首发成员和候补成员中，分别挑选1名想要交换的成员',.99)]]), \
             patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=True):
            self.assertTrue(self.ctrl._wait_for_order_change())
        self.ctrl.click.assert_called_once_with(1260,615,delay_after=.12)

    @patch.object(AnchorVerifier, 'is_star_choice_dialog_open', lambda frame: False)
    def test_animation_deadline_gets_one_fresh_check_without_accepting_modal(self):
        for modal, expected in ((False, True), (True, False)):
            now = [0.0]
            self.ctrl.screencap = MagicMock(side_effect=['animation', 'ready'])
            self.ctrl._safe_sleep = lambda seconds: now.__setitem__(0, now[0]+seconds)
            with patch('src.core.controller.time.time', side_effect=lambda: now[0]), \
                 patch.object(ScreenDetector, 'read_combat_dialog', return_value=[]), \
                 patch.object(ScreenDetector, 'run_ocr', return_value=[]), \
                 patch.object(AnchorVerifier, 'is_attack_button_ready', side_effect=lambda f: f=='ready'), \
                 patch.object(AnchorVerifier, 'may_have_combat_modal', return_value=modal), \
                 patch.object(AnchorVerifier, 'is_skill_confirm_dialog_open', return_value=False), \
                 patch.object(AnchorVerifier, 'is_skill_target_dialog_open', return_value=False):
                result = FGOController.wait_for_combat_command_ready(self.ctrl, timeout=.1)
            self.assertEqual(result, expected)
            self.assertEqual(self.ctrl.screencap.call_count, 2)
        self.ctrl.click.assert_not_called()
