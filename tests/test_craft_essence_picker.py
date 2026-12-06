import threading
import unittest
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

from src.strategy.craft_essence_picker import CraftEssencePicker, EquipmentError, EquipmentTarget
from src.strategy.screen_detector import ScreenDetector
from src.strategy.smart_engine import SmartEngine
from tests import test_party_assembly_safety as party_tests
from tests import test_servant_picker as servant_tests


def word(text, x, y):
    return ([[x - 40, y - 15], [x + 40, y - 15], [x + 40, y + 15], [x - 40, y + 15]], text, .95)


def target(slot=1):
    return EquipmentTarget(slot, 9400480, '黑之圣杯', 100, True, 100,
                           'https://static.atlasacademy.io/CN/Faces/f_94004800.png')


class TestEquipmentRecognition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Image.open(Path(__file__).parent / 'fixtures/ce_picker_black_grail.png') as image:
            cls.img = image.copy()
        cls.ocr = ScreenDetector.run_ocr(cls.img)

    @classmethod
    def tearDownClass(cls):
        cls.img.close()

    def setUp(self):
        self.ctrl = MagicMock(cancel_event=None)
        self.picker = CraftEssencePicker(self.ctrl)

    def test_real_same_name_copies_have_different_levels_and_limit_breaks(self):
        cards = self.picker.cards(self.ocr)
        copies = [card for card in cards if self.picker.face_score(self.img, card, target()) >= .80]
        self.assertEqual({(c['level'], c['cap']) for c in copies}, {(100, 100), (20, 20)})
        accepted = [c for c in copies if self.picker.card_matches_stats(c, target())]
        self.assertEqual(len(accepted), 1)
        self.assertTrue(self.picker.removed_card(self.ocr, accepted[0]))
        self.assertTrue(self.picker.name_matches(self.ocr, target()))

    def test_same_level_different_max_level_distinguishes_mlb(self):
        for mlb, cap in ((True, 100), (False, 20)):
            t = EquipmentTarget(1, 9400480, '黑之圣杯', 20, mlb, 100, target().face_url)
            self.assertTrue(self.picker.card_matches_stats({'level':20, 'cap':cap}, t))
            self.assertFalse(self.picker.card_matches_stats({'level':20, 'cap':100 if cap == 20 else 20}, t))

    def test_servant_level_and_cost_are_never_ce_candidates(self):
        self.assertEqual(self.picker.cards([word('等级90/90', 270, 290), word('106/113', 500, 195)]), [])

    def test_other_ce_with_same_level_does_not_match_black_grail(self):
        for card in self.picker.cards(self.ocr):
            if 700 < card['point'][0] < 950:  # Lv100 Kaleidoscope.
                self.assertLess(self.picker.face_score(self.img, card, target()), .80)

    def test_selected_sion_level_is_rechecked_in_its_own_box(self):
        image = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/ce_sion_selected_and_neighbor.webp') as cards:
            image.paste(cards,(140,610))
        t = EquipmentTarget(1,9408260,'魔法少女希翁',40,True,100,
                            'https://static.atlasacademy.io/CN/Faces/f_94082600.png')
        first = [[224,688],[378,685],[378,715],[224,718]]
        second = [[500,687],[659,681],[660,714],[501,721]]
        original = [word('概念礼装选择',1650,48),word(t.name,566,316),
                    (first,'尊级40/100',.78),(second,'等级40/100',.88),word('卸除',268,900)]
        self.assertFalse(self.picker.equipped_target_visible(image,original,t))
        self.ctrl.wait_for_still.return_value = image
        with patch.object(ScreenDetector,'run_ocr',return_value=original):
            frame, rows = self.picker.frame()
        self.assertTrue(self.picker.equipped_target_visible(frame,rows,t))
        # 邻卡同为40/100，但头像不符；移动「卸除」到邻列不能证明已选目标。
        self.assertFalse(self.picker.equipped_target_visible(frame,rows[:-1]+[word('卸除',550,900)],t))
        self.assertFalse(self.picker.equipped_target_visible(frame,rows,replace(t,level=39)))
        self.assertFalse(self.picker.equipped_target_visible(frame,rows,replace(t,mlb=False)))
        bad = [*original[:2],(first,'尊级41/100',.78),*original[3:]]
        self.assertFalse(self.picker.equipped_target_visible(frame,self.picker.read_level_labels(frame,bad),t))

    def test_equipped_label_does_not_hide_kaleidoscope(self):
        t = replace(target(), ce_id=9400340, name='万华镜', face_url='https://static.atlasacademy.io/CN/Faces/f_94003400.png')
        card = next(card for card in self.picker.cards(self.ocr) if card['point'][0] == 835)
        self.assertGreater(self.picker.face_score(self.img, card, t), .95)

    def test_punctuated_level_rechecks_visible_black_grail_in_fourth_column(self):
        frame = Image.new('RGB',(1920,1080))
        path = Path(__file__).parent/'fixtures/ce_black_grail_level_punctuation.webp'
        with Image.open(path) as crop:
            frame.paste(crop,(700,552))
        third = ([[781,590],[940,590],[940,627],[781,627]],'等级71/100',.87)
        fourth = ([[1060,591],[1227,591],[1227,630],[1060,630]],'等级71/100.',.842)
        corrected = self.picker.read_level_labels(frame,[third,fourth])
        self.assertEqual(corrected[1][1],'等级71/100')
        t = replace(target(),level=71)
        matches = [card['point'][0] for card in self.picker.cards(corrected)
                   if self.picker.card_matches_stats(card,t) and self.picker.face_score(frame,card,t)>=.80]
        self.assertEqual(matches,[1120])
        for bad in ('等级71/80','等级71/100.'):
            with self.subTest(reading=bad), patch.object(ScreenDetector,'get_ocr') as ocr:
                ocr.return_value.text_recognizer.return_value=([(bad,.90)],None)
                self.assertEqual(self.picker.read_level_labels(frame,[fourth]),[fourth])

    def test_real_scrollbar_top_requires_three_stationary_full_row_checks(self):
        self.assertLessEqual(self.picker.scroll_position(self.img), .015)
        self.picker.frame = MagicMock(return_value=(self.img, self.ocr))
        self.picker.to_top(float('inf'))
        self.assertEqual(self.ctrl.swipe.call_count,3)

    def test_near_top_clipped_first_row_is_not_accepted(self):
        with Image.open(Path(__file__).parent/'fixtures/ce_near_top_clipped.png') as image:
            clipped=image.copy()
        self.addCleanup(clipped.close)
        clipped_ocr=ScreenDetector.run_ocr(clipped)
        self.assertLessEqual(self.picker.scroll_position(clipped),.015)
        self.assertFalse(any(540<=card['roi'][1]<=600 for card in self.picker.cards(clipped_ocr)))
        self.picker.frame=MagicMock(side_effect=[(clipped,clipped_ocr),(self.img,self.ocr)]+[(self.img,self.ocr)]*6)
        self.picker.to_top(float('inf'))
        self.assertEqual(self.ctrl.swipe.call_count,4)

    def test_single_card_touch_sparkle_does_not_prevent_top_detection(self):
        after=self.img.copy()
        self.addCleanup(after.close)
        ImageDraw.Draw(after).rectangle((500,630,540,650),fill='white')
        self.assertLess(self.picker.static_diff(self.img,after,self.ocr),.004)

    def test_name_must_be_in_selected_ce_header(self):
        self.assertFalse(self.picker.name_matches([word('黑之圣杯', 700, 900)], target()))
        self.assertFalse(self.picker.name_matches([word('圣杯', 700, 310)], target()))

    def test_fresh_slot_header_verifies_without_visible_inventory(self):
        t = replace(target(), level_bonuses=(0,2400))
        words = [row for row in self.ocr if row[0][0][1] < 520]
        self.picker.back_to_party = MagicMock()
        with patch.object(self.picker,'clear_filters') as filters:
            self.assertTrue(self.picker.find(t, verify_only=True, initial=(self.img,words)))
            filters.assert_not_called()
        self.assertFalse(self.picker.equipment_header_matches(words,replace(t,level_bonuses=(0,2300))))
        self.assertFalse(self.picker.equipment_header_matches(words,replace(t,mlb=False)))

    def test_level_inference_rejects_ambiguous_growth_and_split_mlb_label_is_checked(self):
        data={'lvMax':3,'hpGrowth':[500,569,569],'atkGrowth':[300,355,355],
              'skills':[{'num':1,'condLimitCount':0,'detail':'初始30%'},
                        {'num':1,'condLimitCount':4,'detail':'初始50%[最大解放]'}]}
        self.assertEqual(self.picker.equipment_info(data,2,True),(None,''))
        data['atkGrowth'][2]=360
        pair,effect=self.picker.equipment_info(data,2,True)
        self.assertEqual((pair,effect),((569,355),'初始50%'))
        t=replace(target(),name='绘画之夏',level_bonuses=pair,effect_text=effect)
        words=[word('概念礼装选择',1650,50),word('绘画之夏',500,315),word('(+569)',1490,347),
               word('(+355)',1750,347),word('初始50%[最大解',880,430)]
        self.assertTrue(self.picker.equipment_header_matches(words,t))
        self.assertFalse(self.picker.equipment_header_matches(words[:-1]+[word('初始30%',880,430)],t))

    def test_missing_equipped_marker_cannot_pass_verification(self):
        ocr = [row for row in self.ocr if row[1] != '卸除']
        self.picker.frame = MagicMock(return_value=(self.img, ocr))
        self.picker.clear_filters = MagicMock()
        self.picker.to_top = MagicMock()
        self.picker.static_diff = MagicMock(return_value=0)
        with self.assertRaises(EquipmentError):
            self.picker.find(target(), verify_only=True)
        self.ctrl.click.assert_not_called()

    def test_selected_ce_preview_confirms_clipped_remove_marker(self):
        t = replace(target(), ce_id=9400340, name='万华镜', level=13, mlb=False,
                    level_bonuses=(0,681), effect_text='自身以宝具值已达80%的状态开始战斗')
        picker = word('概念礼装选择',1650,50)
        row = word('等级13/80',1720,853)
        preview = [picker,word('等级13/80',1720,919),word(t.name,496,316),word('(+0)',1514,346),word('(+681)',1757,346),
                   word(t.effect_text,786,384),word('决定',1702,458)]
        self.picker.clear_filters = MagicMock()
        self.picker.to_top = MagicMock()
        self.picker.back_to_party = MagicMock()
        self.picker.face_score = MagicMock(return_value=.99)
        self.picker.frame = MagicMock(side_effect=[(self.img,[picker,row]),(self.img,preview)])
        self.picker.find(t,initial=(self.img,[picker,row]))
        self.ctrl.click.assert_any_call(1702,458,delay_after=.7)
        self.picker.back_to_party.assert_called_once()


class TestEquipmentNetwork(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures = Path(__file__).parent/'fixtures'
        frame = Image.new('RGB',(1920,1080))
        with Image.open(fixtures/'ce_disconnect_modal.webp') as box:
            frame.paste(box.crop((0,0,938,209)),(491,352))
            frame.paste(box.crop((0,209,938,365)),(491,767))
        cls.dialog = ScreenDetector.run_ocr(frame)
        frame = Image.new('RGB',(1920,1080))
        with Image.open(fixtures/'ce_save_reconnecting.webp') as spinner:
            frame.paste(spinner,(1272,956))
        cls.spinner = ScreenDetector.run_ocr(frame)

    def setUp(self):
        self.ctrl = MagicMock(cancel_event=None)
        self.image = Image.new('RGB',(1920,1080))
        self.ctrl.wait_for_still.return_value = self.ctrl.screencap.return_value = self.image
        self.picker = CraftEssencePicker(self.ctrl)
        self.party = [word('开始任务',1750,1000)]

    def test_save_reconnects_only_through_retry_and_reopens_the_original_slot(self):
        t = target()
        # 保存中原画面可见「决定」，只允许等到真正的重试窗。
        editor = [word('队伍编制',1710,51),word('决定',1750,1000)]
        opened = [word('概念礼装选择',1650,52)]
        frames = [self.party,opened,editor,self.spinner,self.dialog,[],self.party,
                  self.party,opened,self.party,self.party]
        def find(current, verify_only=False, initial=None):
            self.assertEqual(current,t)
            if not verify_only:
                self.picker.back_to_party()
            return True
        self.picker.find = MagicMock(side_effect=find)
        with patch.object(ScreenDetector,'run_ocr',side_effect=frames), \
             patch('src.strategy.craft_essence_picker.time.sleep'):
            self.picker.equip_and_verify([t])
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list],[(195,700),(1750,1000),(1258,846),(195,700)])
        self.assertTrue(self.picker.find.call_args.kwargs['verify_only'])

    def test_partial_or_maintenance_dialog_preserves_scene_and_persistent_retry_is_bounded(self):
        from itertools import count
        from src.strategy.craft_essence_picker import EquipmentConnectionError
        for rows, message, clicks in [
            ([row for row in self.dialog if row[1]!='退出'],'未完整确认',0),
            ([word('服务器维护中',960,420),word('预计开放时间',960,530)],'维护中',0),
            (self.dialog,'已重试连接两次',2),
        ]:
            ctrl = MagicMock(cancel_event=None)
            ctrl.wait_for_still.return_value = ctrl.screencap.return_value = self.image
            picker = CraftEssencePicker(ctrl)
            picker.targets = MagicMock(return_value=[target()])
            with self.subTest(message=message), patch.object(ScreenDetector,'run_ocr',return_value=rows), \
                 patch('src.strategy.craft_essence_picker.time.sleep'), \
                 patch('src.strategy.craft_essence_picker.time.monotonic',side_effect=count(0,5)), \
                 self.assertRaisesRegex(EquipmentConnectionError,message):
                picker.ensure(None,None)
            self.assertEqual([c.args for c in ctrl.click.call_args_list],[(1258,846)]*clicks)
            picker.targets.assert_called_once()


class TestEquipmentWorkflow(unittest.TestCase):
    def setUp(self):
        self.ctrl = MagicMock(cancel_event=None)
        self.logs = []
        self.picker = CraftEssencePicker(self.ctrl, self.logs.append)
        self.picker.targets = MagicMock(return_value=[target()])
        self.picker.equip_and_verify = MagicMock()

    def test_over_budget_only_removes_an_unplanned_reserve_ce(self):
        self.picker.required_ce_slots = {1, 6}
        modal = [word('关闭', 960, 840)]
        editor = [word('决定', 1750, 1010), word('12+12', 1780, 905), word('16+9', 1450, 905)]
        header = [word('概念礼装选择', 1600, 50), word('决定', 1700, 450)]
        self.picker.frame = MagicMock(side_effect=[(None, editor),
            (None, header + [word('卸除', 1580, 870)]), (None, header)])
        with patch('src.strategy.craft_essence_picker.stage_point', side_effect=lambda ctrl,x,y:(x,y)):
            self.picker.release_unused_ce(modal)
        self.assertEqual(self.ctrl.click.call_args_list[1].args, (self.picker.SLOT_X[5], 700))
        self.assertIn('释放 9 点', self.logs[-1])

    def test_over_budget_preserves_planned_and_empty_reserve_slots(self):
        self.picker.required_ce_slots = {5}
        self.picker.frame = MagicMock(return_value=(None, [
            word('决定', 1750, 1010), word('12+0', 1780, 905), word('16+9', 1450, 905)]))
        with patch('src.strategy.craft_essence_picker.stage_point', side_effect=lambda ctrl,x,y:(x,y)):
            with self.assertRaisesRegex(EquipmentError, '未找到可卸除'):
                self.picker.release_unused_ce([word('关闭', 960, 840)])
        self.ctrl.click.assert_called_once()

    def test_third_complete_attempt_may_succeed(self):
        self.picker.equip_and_verify.side_effect = [EquipmentError('wrong level'), EquipmentError('not equipped'), None]
        self.assertTrue(self.picker.ensure(None, None))
        self.assertEqual(self.picker.targets.call_count, 3)
        self.assertEqual(self.picker.equip_and_verify.call_count, 3)

    def test_three_failed_attempts_report_error_and_stop(self):
        self.picker.equip_and_verify.side_effect = EquipmentError('missing CE')
        self.assertFalse(self.picker.ensure(None, None))
        self.assertEqual(self.picker.equip_and_verify.call_count, 3)
        self.assertIn('中断任务', self.logs[-1])
        self.ctrl.click.assert_not_called()

    def test_success_does_not_spend_remaining_attempts(self):
        self.assertTrue(self.picker.ensure(None, None))
        self.picker.equip_and_verify.assert_called_once()

    def test_reused_phase_verifies_slot_and_only_reequips_on_mismatch(self):
        rec = MagicMock(laplace={'reused_from_phase':1})
        self.picker.open_slot = MagicMock(return_value=(None, []))
        self.picker.back_to_party = MagicMock()
        self.picker.verify_party_cost = MagicMock()
        self.picker.equipped_target_visible = MagicMock(side_effect=[True, False])
        self.assertTrue(self.picker.ensure(rec, None))
        self.picker.verify_party_cost.assert_called_once()
        self.picker.equip_and_verify.assert_not_called()
        self.assertTrue(self.picker.ensure(rec, None))
        self.picker.equip_and_verify.assert_called_once()

    def test_cancellation_does_not_retry(self):
        self.ctrl.cancel_event = threading.Event()
        self.ctrl.cancel_event.set()
        self.assertFalse(self.picker.ensure(None, None))
        self.picker.equip_and_verify.assert_not_called()

    def test_complete_retry_restarts_equipping_all_slots_after_failed_final_audit(self):
        picker = CraftEssencePicker(self.ctrl)
        picker.targets = MagicMock(return_value=[target(1), target(2)])
        picker.open_slot = MagicMock()
        picker.back_to_party = MagicMock()
        picker.frame = MagicMock(return_value=(None, [word('开始任务', 1750, 1000)]))
        calls = []
        failed = False
        def find(t, verify_only=False, initial=None):
            nonlocal failed
            calls.append((t.slot, verify_only))
            if verify_only and not failed:
                failed = True
                raise EquipmentError('later slot displaced earlier equipment')
        picker.find = MagicMock(side_effect=find)
        self.assertTrue(picker.ensure(None, None))
        self.assertEqual(calls, [(1,False),(2,False),(1,True), (1,False),(2,False),(1,True),(2,True)])

    def test_recovery_on_unknown_screen_never_clicks(self):
        self.picker.frame = MagicMock(return_value=(None, [word('加载中', 960, 900)]))
        with self.assertRaises(EquipmentError):
            self.picker.back_to_party()
        self.ctrl.click.assert_not_called()

    def test_recovery_from_party_does_not_click_start(self):
        self.picker.frame = MagicMock(return_value=(None, [word('开始任务', 1750, 1000)]))
        self.picker.back_to_party()
        self.ctrl.click.assert_not_called()

    def test_engine_discards_strategy_after_equipment_failure(self):
        engine = SmartEngine(self.ctrl)
        engine.active_strategy = object()
        with patch.object(CraftEssencePicker, 'ensure', return_value=False):
            self.assertFalse(engine._ensure_craft_essences())
        self.assertIsNone(engine.active_strategy)
        self.ctrl.click.assert_not_called()

    def test_target_account_changes_are_not_accepted(self):
        picker = CraftEssencePicker(self.ctrl)
        owned = SimpleNamespace(lv=20, is_mlb=False)
        rec = SimpleNamespace(laplace={'passed':True}, battle_mode='loop',
                              slot1_ce_detail={'ce_id':9400480, 'lv':100, 'is_mlb':True, 'is_owned':True})
        parser = SimpleNamespace(craft_essences={9400480:owned})
        with self.assertRaisesRegex(EquipmentError, '已变化'):
            picker.targets(rec, parser)
        self.ctrl.click.assert_not_called()


class TestEquipmentTransfer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Image.open(Path(__file__).parent / 'fixtures/ce_transfer_prompt.png') as image:
            cls.img = image.copy()
        cls.ocr = ScreenDetector.run_ocr(cls.img)

    @classmethod
    def tearDownClass(cls):
        cls.img.close()

    def setUp(self):
        self.ctrl = MagicMock(cancel_event=None)
        self.picker = CraftEssencePicker(self.ctrl)

    def test_real_popup_buttons_require_both_glyphs(self):
        self.assertTrue(self.picker.transfer_prompt(self.ocr))
        positions = self.picker.transfer_buttons(self.img)
        self.assertTrue(630 <= positions[False][0] <= 690)
        self.assertTrue(1220 <= positions[True][0] <= 1300)
        with Image.new('RGB', (1920,1080),'white') as blank:
            with self.assertRaises(EquipmentError):
                self.picker.transfer_buttons(blank)

    def test_transfer_only_to_named_target_servant(self):
        self.picker.accept_transfer(self.img,self.ocr,replace(target(),servant_id=1101500))
        self.assertEqual(self.ctrl.click.call_args.args,(1262,844))
        self.ctrl.click.reset_mock()
        with self.assertRaises(EquipmentError):
            self.picker.accept_transfer(self.img,self.ocr,replace(target(),servant_id=501200))
        self.ctrl.click.assert_not_called()

    def test_transfer_accepts_ascension_name_for_target_id(self):
        ocr = [word('装备概念礼装的变更', 960, 200),
               word('变更后装备的从者', 960, 510),
               word('迦梨', 960, 610)]
        with patch.object(ScreenDetector.get_ocr(), 'text_recognizer', return_value=([('迦梨', .9)], 0)):
            self.picker.accept_transfer(self.img, ocr, replace(target(), servant_id=204800))
        self.ctrl.click.assert_called_once_with(1262, 844, delay_after=.6)

    def test_transfer_recognizes_spaced_name_as_one_line(self):
        ocr = [word('变更后装备的从者', 960, 510), word('基督山', 1056, 609), word('岩窟王', 865, 610)]
        with patch.object(ScreenDetector.get_ocr(), 'text_recognizer',
                          return_value=([('岩窟王 基督山', .84)], 0)) as recognizer:
            self.picker.accept_transfer(self.img, ocr, replace(target(), servant_id=1101700))
        self.assertEqual(recognizer.call_args.args[0][0].shape, (62, 460, 3))
        self.ctrl.click.assert_called_once_with(1262, 844, delay_after=.6)
        self.ctrl.click.reset_mock()
        with patch.object(ScreenDetector.get_ocr(), 'text_recognizer', return_value=([('基督山', .84)], 0)):
            with self.assertRaisesRegex(EquipmentError, '1101700'):
                self.picker.accept_transfer(self.img, ocr, replace(target(), servant_id=1101700))
        self.ctrl.click.assert_not_called()

    def test_transfer_rejects_ascension_name_in_source_only(self):
        ocr = [word('装备概念礼装的变更', 960, 200),
               word('迦梨', 960, 415),
               word('变更后装备的从者', 960, 510),
               word('奥伯龙', 960, 610)]
        with self.assertRaisesRegex(EquipmentError, '204800'):
            self.picker.accept_transfer(self.img, ocr, replace(target(), servant_id=204800))
        self.ctrl.click.assert_not_called()

    def test_retry_recovery_declines_pending_transfer(self):
        self.picker.frame = MagicMock(side_effect=[(self.img,self.ocr),
            (None,[word('开始任务',1750,1000)])])
        self.picker.back_to_party()
        self.ctrl.click.assert_called_once_with(660,844,delay_after=.7)


class TestEquipmentEntryGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        party_tests.TestPartyAssemblySafety.setUpClass()

    def setUp(self):
        self.fixture = party_tests.TestPartyAssemblySafety()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.ctrl = self.fixture.ctrl

    def engine(self):
        engine = self.fixture.engine()
        engine.party_assembler.assemble_party_on_confirm_screen.return_value = True
        guard = patch.object(CraftEssencePicker, 'ensure', return_value=False)
        guard.start()
        self.addCleanup(guard.stop)
        return engine

    # Reuse both real daily/weekly control paths with servant assembly succeeding.
    def test_daily_does_not_start_battle_after_failed_assembly(self):
        party_tests.TestPartyAssemblySafety.test_daily_does_not_start_battle_after_failed_assembly(self)

    def test_weekly_does_not_start_battle_after_failed_assembly(self):
        party_tests.TestPartyAssemblySafety.test_weekly_does_not_start_battle_after_failed_assembly(self)


class TestEquipmentRarityFilter(unittest.TestCase):
    def setUp(self):
        class EquipmentUI(servant_tests.FilterUI):
            def frame(self, **kwargs):
                img = super().frame(**kwargs)
                if self.stage == 'picker':
                    img.info['ocr'] = [word('概念礼装选择',1720,50),word('筛选',1460,195)]
                return img
        self.ui = EquipmentUI()
        self.ui.ctrl.screencap.side_effect = self.ui.frame
        self.picker = CraftEssencePicker(self.ui.ctrl)
        patcher = patch.object(ScreenDetector,'run_ocr',side_effect=lambda image:image.info['ocr'])
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_target_rarity_clears_old_conditions_and_selects_only_five_star(self):
        self.picker.clear_filters(replace(target(),rarity=5))
        self.assertEqual(self.ui.stage,'picker')
        self.assertFalse(self.ui.hidden_effect)
        self.assertTrue(self.ui.selected['★5'])
        self.assertFalse(any(self.ui.selected[f'★{n}'] for n in range(1,5)))

    def test_unknown_rarity_does_not_hide_target(self):
        self.picker.clear_filters(target())
        self.assertEqual(self.ui.stage,'picker')
        self.assertFalse(self.ui.hidden_effect)
        self.assertFalse(any(self.ui.selected.values()))

    def test_unconfirmed_filter_state_cannot_continue(self):
        self.ui.toggle_enabled = False
        with self.assertRaises(EquipmentError):
            self.picker.clear_filters(replace(target(),rarity=5))


if __name__ == '__main__':
    unittest.main()
